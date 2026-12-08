"""Deduplicate ligand geometries already expressed in the same receptor frame."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256

import numpy as np
from rdkit import Chem
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import squareform

from core.rmsd import _heavy_element_from_line


PRIMARY_THRESHOLD = 0.50
_DISTANCE_TOLERANCE = 1e-12
_MAX_AUTOMORPHISMS = 100_000
_TERMINAL_OXYGEN_PAIR = Chem.MolFromSmarts(
    "[$([C;+0]),$([N;+1])](=[O;H0;+0;D1])-[O;H0;-1;D1]"
)
_SCORING_RECORDS = ("ATOM  ", "HETATM", "ROOT", "ENDROOT", "BRANCH", "ENDBRANCH", "TORSDOF",
                    "REMARK SMILES ", "REMARK H PARENT", "REMARK INDEX MAP")


@dataclass(frozen=True)
class PoseCandidate:
    pose_id: str
    pdbqt: str
    source: str


@dataclass(frozen=True)
class PoseCluster:
    cluster_id: str
    representative: PoseCandidate
    members: tuple[PoseCandidate, ...]
    diameter: float


@dataclass(frozen=True)
class _Pose:
    candidate: PoseCandidate
    xyz: np.ndarray
    permutations: np.ndarray
    geometry_key: bytes
    scoring_key: bytes


def _pdbqt_atoms(text: str) -> dict[int, tuple[str, tuple[float, ...]]]:
    atoms = {}
    for line in text.splitlines():
        if line.startswith(("ATOM  ", "HETATM")) and (element := _heavy_element_from_line(line)):
            serial = int(line[6:11])
            xyz = tuple(float(line[start:start + 8]) for start in (30, 38, 46))
            if serial in atoms or not np.isfinite(xyz).all():
                raise ValueError("Duplicate serial or non-finite heavy atom coordinates")
            atoms[serial] = element, xyz
    return atoms


def _smiles_coordinates(text: str) -> tuple[Chem.Mol, np.ndarray]:
    remarks = [line.split(maxsplit=2)[2] for line in text.splitlines()
               if line.startswith("REMARK SMILES ")]
    smiles = [value for value in remarks if not (value == "IDX" or value.startswith("IDX "))]
    indexes = [int(token) for value in remarks if value.startswith("IDX ")
               for token in value[4:].split()]
    if len(smiles) != 1 or not indexes or len(indexes) % 2:
        raise ValueError("Need one Meeko SMILES and complete SMILES IDX records per PDBQT model")
    mol = Chem.MolFromSmiles(smiles[0])
    if mol is None:
        raise ValueError("Invalid ligand SMILES")
    heavy = Chem.RemoveAllHs(mol)
    if heavy.GetNumAtoms() != mol.GetNumAtoms():
        raise ValueError("Explicit hydrogen vertices in Meeko SMILES are unsupported")
    atoms = _pdbqt_atoms(text)
    mapping = dict(zip(indexes[::2], indexes[1::2]))
    if (len(mapping) * 2 != len(indexes)
            or set(mapping) != set(range(1, mol.GetNumAtoms() + 1))
            or set(mapping.values()) != atoms.keys() or not atoms):
        raise ValueError("SMILES IDX does not bijectively map all heavy atoms")
    ordered = [atoms[mapping[atom.GetIdx() + 1]] for atom in mol.GetAtoms()]
    if any(atom.GetSymbol().upper() != record[0] for atom, record in zip(mol.GetAtoms(), ordered)):
        raise ValueError("SMILES IDX does not match PDBQT atom elements")
    return mol, np.array([xyz for _, xyz in ordered])


def _symmetry_maps(mol: Chem.Mol) -> tuple[np.ndarray, np.ndarray]:
    query = Chem.RWMol(mol)
    for center, double, single in mol.GetSubstructMatches(_TERMINAL_OXYGEN_PAIR):
        query.GetAtomWithIdx(single).SetFormalCharge(0)
        query.GetBondBetweenAtoms(center, double).SetBondType(Chem.BondType.SINGLE)
    return _self_matches(mol), _self_matches(query)


def _self_matches(graph: Chem.Mol) -> np.ndarray:
    matches = graph.GetSubstructMatches(
        graph, uniquify=False, useChirality=True, maxMatches=_MAX_AUTOMORPHISMS + 1,
    )
    if len(matches) > _MAX_AUTOMORPHISMS:
        raise ValueError("Ligand graph has too many symmetry mappings for exact deduplication")
    return np.asarray(matches)


def _to_canonical_pose(candidate: PoseCandidate, graphs: dict) -> tuple[str, _Pose]:
    try:
        mol, xyz = _smiles_coordinates(candidate.pdbqt)
        smiles = Chem.MolToSmiles(mol, isomericSmiles=True)
        if smiles not in graphs:
            canonical = Chem.MolFromSmiles(smiles)
            graphs[smiles] = (canonical, *_symmetry_maps(canonical))
        canonical, strict_maps, symmetry_maps = graphs[smiles]
        order = mol.GetSubstructMatch(canonical, useChirality=True)
        if len(order) != len(xyz):
            raise ValueError("Unable to reproduce canonical ligand atom order")
        ordered = xyz[list(order)]
        # PDBQT coordinates have three decimal places. Compare integer coordinates
        # across strict automorphisms for an order-invariant tie breaker.
        quantized = np.rint(ordered * 1000).astype("<i8")
        geometry = min(coords.tobytes() for coords in quantized[strict_maps])
        key = sha256(smiles.encode() + b"\0" + geometry).digest()
        structure = "\n".join(line.rstrip() for line in candidate.pdbqt.splitlines()
                              if line.startswith(_SCORING_RECORDS))
        scoring_key = sha256(structure.encode()).digest()
        return smiles, _Pose(candidate, ordered, ordered[symmetry_maps], key, scoring_key)
    except (ValueError, RuntimeError) as error:
        raise ValueError(f"Pose {candidate.pose_id}: {error}") from error


def _pose_order(pose: _Pose) -> tuple[bytes, bytes, str]:
    return pose.geometry_key, pose.scoring_key, pose.candidate.pose_id


def _distance_matrix(poses: list[_Pose]) -> np.ndarray:
    distances = np.zeros((len(poses), len(poses)))
    for i, probe in enumerate(poses):
        for j, other in enumerate(poses[:i]):
            displacement = np.square(probe.xyz - other.permutations).sum(axis=2)
            rmsd = float(np.sqrt(displacement.mean(axis=1).min()))
            distances[i, j] = distances[j, i] = rmsd
    return distances


def _groups(poses: list[_Pose], thresholds: tuple[float, ...]):
    poses.sort(key=_pose_order)
    distances = _distance_matrix(poses)
    tree = linkage(squareform(distances), method="complete") if len(poses) > 1 else None
    for threshold in thresholds:
        if tree is None:
            labels = [1]
        else:
            labels = fcluster(tree, threshold + _DISTANCE_TOLERANCE, criterion="distance")
        clusters = {}
        for index, label in enumerate(labels):
            clusters.setdefault(label, []).append(index)
        for indices in clusters.values():
            within = distances[np.ix_(indices, indices)]
            sums = within.sum(axis=0).round(12)
            medoid = poses[indices[int(np.argmin(sums))]]
            members = tuple(poses[i].candidate for i in indices)
            yield threshold, _pose_order(medoid), medoid.candidate, members, float(within.max())


def cluster_poses(
    candidates: Iterable[PoseCandidate], thresholds: tuple[float, ...] = (PRIMARY_THRESHOLD,),
) -> dict[float, tuple[PoseCluster, ...]]:
    """Cluster valid single-model Meeko PDBQT poses by in-place heavy-atom RMSD.

    Inputs must share a receptor frame. SMILES and SMILES IDX establish graph
    identity and atom correspondence. Carboxylate and nitro oxygen pairs may
    exchange during comparison if their isotopes match. Complete linkage bounds
    every within-cluster distance and returns a medoid from the input list.
    """
    thresholds = tuple(thresholds)
    if not thresholds or any(not np.isfinite(value) or value <= 0 for value in thresholds):
        raise ValueError("Use finite, positive pose deduplication thresholds")
    if len(set(thresholds)) != len(thresholds):
        raise ValueError("Pose deduplication thresholds must be unique")
    graphs, by_graph, ids = {}, {}, set()
    for candidate in candidates:
        if not candidate.pose_id or candidate.pose_id in ids:
            raise ValueError(f"Missing or duplicate pose ID: {candidate.pose_id!r}")
        ids.add(candidate.pose_id)
        graph, pose = _to_canonical_pose(candidate, graphs)
        by_graph.setdefault(graph, []).append(pose)
    results = {threshold: [] for threshold in thresholds}
    for poses in by_graph.values():
        for threshold, key, representative, members, diameter in _groups(poses, thresholds):
            results[threshold].append((key, representative, members, diameter))
    return {
        threshold: tuple(PoseCluster(f"C{index:04d}", representative, members, diameter)
                         for index, (_, representative, members, diameter)
                         in enumerate(sorted(rows), 1))
        for threshold, rows in results.items()
    }
