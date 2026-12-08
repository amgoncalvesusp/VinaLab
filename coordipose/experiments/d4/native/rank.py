"""Rank archived D2 poses against one selected rigid Co or Zn center."""

import argparse
import json
from pathlib import Path

import numpy as np
from rdkit import Chem

from coordipose.experiments.d3.rerank.fixed import split_models
from .chemistry import competing_pairs, donor_classes
from .geometry import co_adjustment, shell, vacancies


ATOM_TYPES = {
    "A": "C",
    "NA": "N",
    "NS": "N",
    "OA": "O",
    "OS": "O",
    "SA": "S",
    "HD": "H",
    "HS": "H",
    "Co": "Co",
    "CO": "Co",
    "Zn": "Zn",
    "ZN": "Zn",
    "CL": "Cl",
    "BR": "Br",
}


def atoms(block):
    for line in block.splitlines():
        if line.startswith((b"ATOM  ", b"HETATM")):
            symbol = line.split()[-1].decode("ascii")
            coord = np.array([float(line[i : i + 8]) for i in (30, 38, 46)])
            if not np.isfinite(coord).all():
                raise ValueError("Nonfinite PDBQT coordinate")
            yield int(line[6:11]), ATOM_TYPES.get(symbol, symbol), coord


def site(receptor_path, element, center):
    center = np.asarray(center, dtype=float)
    if center.shape != (3,) or not np.isfinite(center).all() or element not in ("Co", "Zn"):
        raise ValueError("Provide Co or Zn and three finite coordinates in angstroms")
    receptor = list(atoms(Path(receptor_path).read_bytes()))
    metals = [
        xyz for _, sym, xyz in receptor if sym == element and np.linalg.norm(xyz - center) <= 0.12
    ]
    if len(metals) != 1:
        raise ValueError("Expected one selected metal within 0.12 A in the rigid receptor")
    (origin,) = metals
    cutoffs = (2.70, 2.85) if element == "Co" else (2.55, 2.75)
    contact_vectors = [
        xyz - origin
        for _, sym, xyz in receptor
        if sym in ("N", "O", "S")
        and 1.5 <= np.linalg.norm(xyz - origin) <= cutoffs[int(sym == "S")]
    ]
    return origin, np.array(contact_vectors).reshape(-1, 3)


def load_graph(path):
    # Discard the conformer before any feature extraction. Atom order is retained.
    with Path(path).open("rb") as stream:
        supplier = Chem.ForwardSDMolSupplier(stream, removeHs=True)
        graph = next(supplier, None)
        if graph is None or next(supplier, False) is not False or not graph.GetNumAtoms():
            raise ValueError("Expected exactly one valid ligand graph in SDF format")
    graph.RemoveAllConformers()
    return graph


def pose_offsets(block, serials, symbols, origin):
    records = list(atoms(block))
    by_id = {serial: (symbol, xyz) for serial, symbol, xyz in records}
    if len(by_id) != len(records):
        raise ValueError("Duplicate atom serial in pose")
    heavy = {serial for serial, (symbol, _) in by_id.items() if symbol != "H"}
    if set(serials) != heavy or any(by_id[k][0] != s for k, s in zip(serials, symbols)):
        raise ValueError("Pose atom elements or heavy-atom serials disagree with SDF mapping")
    return np.array([by_id[s][1] - origin for s in serials])


def rank_poses(receptor_path, ligand_graph_path, poses_path, element, center, serials):
    """Return a sorted score ledger. Serials map each SDF heavy atom to its PDBQT ID."""
    origin, vectors = site(receptor_path, element, center)
    graph = load_graph(ligand_graph_path)
    symbols = [a.GetSymbol() for a in graph.GetAtoms()]
    serials = tuple(serials)
    if (
        len(serials) != len(symbols)
        or len(set(serials)) != len(serials)
        or any(
            isinstance(s, bool) or not isinstance(s, (int, np.integer)) or s < 1 for s in serials
        )
    ):
        raise ValueError("Expected a distinct positive PDBQT serial for every SDF heavy atom")
    classes = donor_classes(graph)
    donors = list(classes)
    empty = vacancies(vectors) if element == "Co" else np.empty((0, 3))
    pairs = competing_pairs(graph, classes) if element == "Zn" and len(vectors) in (3, 4) else ()
    regime = "co_vacancies" if len(empty) else "zn_competition" if pairs else "base"
    records = []
    for rank, (block, base) in enumerate(split_models(Path(poses_path).read_bytes()), 1):
        offsets = pose_offsets(block, serials, symbols, origin)
        delta = 0.0
        if len(empty):
            delta = co_adjustment(empty, offsets[donors], [symbols[i] for i in donors])
        elif pairs:
            weights = {i: shell(np.linalg.norm(offsets[i]), symbols[i]) for i in donors}
            delta = 2.2 * max(weights[i] * weights[j] for i, j in pairs)
        delta = round(delta, 12)
        records.append(
            dict(
                original_rank=rank,
                base_score=base,
                correction=delta,
                score=base + delta,
                regime=regime,
            )
        )
    return [dict(row, rank=i) for i, row in enumerate(sorted(records, key=lambda r: r["score"]), 1)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("receptor", "ligand", "poses", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--element", required=True, choices=("Co", "Zn"))
    parser.add_argument("--center", required=True, type=float, nargs=3)
    parser.add_argument("--serials", required=True, type=int, nargs="+")
    args = parser.parse_args(argv)
    if args.out.resolve() in {p.resolve() for p in (args.receptor, args.ligand, args.poses)}:
        parser.error("Output must be a separate file")
    try:
        ledger = rank_poses(
            args.receptor, args.ligand, args.poses, args.element, args.center, args.serials
        )
        args.out.write_text(json.dumps(ledger, indent=2, allow_nan=False) + "\n", encoding="utf8")
    except IndexError:
        # The shared legacy reader indexes the fourth affinity field directly.
        if any(
            line.startswith(b"REMARK VINA RESULT:") and len(line.split()) < 4
            for line in args.poses.read_bytes().splitlines()
        ):
            parser.exit(2, "D4: Missing affinity in REMARK VINA RESULT\n")
        raise
    except (OSError, ValueError) as exc:
        parser.exit(2, f"D4: {exc}\n")


if __name__ == "__main__":
    main()
