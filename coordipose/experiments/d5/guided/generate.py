"""Generate deterministic starting PDBQTs from one independent ligand conformer."""

from pathlib import Path

import numpy as np
from coordipose.experiments.d4.native.chemistry import donor_classes
from coordipose.experiments.d4.native.rank import atoms, load_graph, pose_offsets, site
from scipy.spatial import cKDTree

from .geometry import anchors, directions, mono_transform, pair_transform


def _ligand(path, graph, serials):
    block = Path(path).read_bytes()
    if any(
        line.startswith((b"MODEL", b"ENDMDL", b"REMARK VINA RESULT:"))
        for line in block.splitlines()
    ):
        raise ValueError("Provide one independently prepared starting ligand")
    if not any(line.startswith(b"TORSDOF ") for line in block.splitlines()):
        raise ValueError("Missing torsion tree")
    symbols = [a.GetSymbol() for a in graph.GetAtoms()]
    if (
        len(serials) != len(symbols)
        or len(set(serials)) != len(serials)
        or any(
            isinstance(i, bool) or not isinstance(i, (int, np.integer)) or i <= 0 for i in serials
        )
    ):
        raise ValueError("Expected one unique positive serial per graph atom")
    mapped = pose_offsets(block, serials, symbols, np.zeros(3))
    records = list(atoms(block))
    xyz = np.array([p for _, _, p in records])
    heavy = np.array([s != "H" for _, s, _ in records])
    return block, xyz, heavy, mapped, symbols


def _render(block, xyz):
    coords = iter(xyz)
    output = []
    for line in block.splitlines():
        if line.startswith((b"ATOM  ", b"HETATM")):
            fields = "".join(f"{v:8.3f}" for v in next(coords)).encode("ascii")
            if len(fields) != 24:
                raise ValueError("Coordinate exceeds PDBQT field width")
            line = line[:30] + fields + line[54:]
        output.append(line)
    return b"\n".join(output) + b"\n"


def _nearby(receptor, origin):
    points = [
        p
        for _, s, p in atoms(Path(receptor).read_bytes())
        if s != "H" and 0.12 < np.linalg.norm(p - origin) <= 24
    ]
    return cKDTree(np.asarray(points).reshape(-1, 3))


def _choices(singles, pairs, axes, rng, count):
    # Interleave mono/bidentate trials irrespective of the number of possible pairs.
    pools = [
        [(anchor, axis) for anchor in group for axis in axes] for group in (singles, pairs) if group
    ]
    for trial in range(max(96, count * 6)):
        pool_index = trial % len(pools)
        pool = pools[pool_index]
        offset = (trial // len(pools)) % len(pool)
        if offset == 0:
            rng.shuffle(pool)
        yield pool[offset], rng.uniform(-np.pi, np.pi), rng.uniform(-np.pi / 2, np.pi / 2)


def _select(candidates, heavy, count):
    singles = sorted((c for c in candidates if c[2] == 1), key=lambda c: (c[0], c[1]))
    pairs = sorted((c for c in candidates if c[2] == 2), key=lambda c: (c[0], c[1]))
    # Retain both coordination hypotheses when multiple donors can chelate.
    ordered = (
        pool[i]
        for i in range(max(len(singles), len(pairs)))
        for pool in (singles, pairs)
        if i < len(pool)
    )
    chosen = []
    for _, _, _, coords in ordered:
        if all(
            np.mean(np.sum((coords[heavy] - previous[heavy]) ** 2, axis=1)) >= 0.35**2
            for previous in chosen
        ):
            chosen.append(coords)
        if len(chosen) == count:
            break
    return chosen


def generate_starts(
    receptor_path, ligand_path, ligand_graph_path, element, center, serials, seed, count=12
):
    """Return up to count rigid starts (bytes). Empty list means no eligible placement."""
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 64:
        raise ValueError("Requested start count must be an integer in 1..64")
    if isinstance(seed, bool) or not isinstance(seed, (np.integer, int)) or seed < 0:
        raise ValueError("Seed must be a nonnegative integer")
    graph = load_graph(ligand_graph_path)
    block, xyz, heavy, mapped, symbols = _ligand(ligand_path, graph, serials)
    origin, vectors = site(receptor_path, element, center)
    axes = directions(element, vectors)
    singles, pairs = anchors(graph, donor_classes(graph), mapped)
    if not singles or not len(axes):
        return []
    nearby = _nearby(receptor_path, origin)
    rng = np.random.default_rng(seed)
    candidates = []
    for trial, ((anchor, axis), roll, tilt) in enumerate(
        _choices(singles, pairs, axes, rng, count)
    ):
        if len(anchor) == 1:
            pivot, rotation, offset = mono_transform(anchor[0], graph, mapped, symbols, axis, roll)
        else:
            pivot, rotation, offset = pair_transform(anchor, mapped, symbols, axis, roll, tilt)
        coords = (xyz - pivot) @ rotation + origin + offset
        if np.abs(coords - center).max() >= 11.999:
            continue
        distances, _ = nearby.query(coords[heavy])
        clash = np.maximum(2.8 - distances, 0.0) ** 2
        metal_clash = np.maximum(1.72 - np.linalg.norm(coords[heavy] - origin, axis=1), 0.0) ** 2
        candidates.append(
            (round(float(clash.sum() + 2 * metal_clash.sum()), 7), trial, len(anchor), coords)
        )
    return [_render(block, y) for y in _select(candidates, heavy, count)]
