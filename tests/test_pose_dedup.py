import math
from dataclasses import replace

import pytest
from rdkit import Chem

from core.pose_dedup import PoseCandidate, cluster_poses


def candidate(identifier, smiles, coords, order=None, source="vina"):
    if order is None:
        order = range(len(coords))
    mol = Chem.MolFromSmiles(smiles)
    mapping = " ".join(f"{index + 1} {serial}" for serial, index in enumerate(order, 1))
    lines = [f"REMARK SMILES {smiles}", f"REMARK SMILES IDX {mapping}", "ROOT"]
    for serial, index in enumerate(order, 1):
        x, y, z = coords[index]
        symbol = mol.GetAtomWithIdx(index).GetSymbol()
        lines.append(
            f"ATOM  {serial:5d} {symbol:>4s} UNL     1    "
            f"{x:8.3f}{y:8.3f}{z:8.3f}  1.00  0.00     0.000 {symbol}"
        )
    lines.extend(("ENDROOT", "TORSDOF 0"))
    return PoseCandidate(identifier, "\n".join(lines) + "\n", source)


def test_complete_linkage_keeps_distant_ends_apart_and_returns_real_medoid():
    poses = [candidate(str(i), "O", [(x, 0, 0)]) for i, x in enumerate((0, 0.2, 0.49, 0.99))]
    result = cluster_poses(poses, (0.25, 0.5, 1.0))
    assert [len(result[threshold]) for threshold in (0.25, 0.5, 1.0)] == [3, 2, 1]
    largest = max(result[0.5], key=lambda cluster: len(cluster.members))
    assert {pose.pose_id for pose in largest.members} == {"0", "1", "2"}
    assert largest.representative is poses[1]
    assert math.isclose(largest.diameter, 0.49)
    assert cluster_poses(reversed(poses), (0.25, 0.5, 1.0)) == result


def test_boundary_counts_without_alignment_or_translation():
    left = candidate("left", "CCO", [(0, 0, 0), (1, 0, 0), (1, 1, 0)])
    edge = candidate("edge", "CCO", [(0, 0, 0.5), (1, 0, 0.5), (1, 1, 0.5)])
    outside = candidate("outside", "CCO", [(0, 0, 0.501), (1, 0, 0.501), (1, 1, 0.501)])
    rotated = candidate("rotated", "CCO", [(0, 0, 0), (0, -1, 0), (1, -1, 0)])
    assert len(cluster_poses([left, edge])[0.5]) == 1
    assert len(cluster_poses([left, outside])[0.5]) == 2
    assert len(cluster_poses([left, rotated])[0.5]) == 2


@pytest.mark.parametrize("smiles", ["CC(=O)[O-]", "C[N+](=O)[O-]"])
def test_symmetry_for_equivalent_terminal_oxygens_with_reordered_pdbqt(smiles):
    coordinates = [(0, 0, 0), (1, 0, 0), (1, 1.5, 0), (1, -1.5, 0)]
    first = candidate("one", smiles, coordinates)
    second = candidate("two", smiles, coordinates[:2] + coordinates[-1:1:-1], [3, 2, 1, 0])
    cluster = cluster_poses([first, second])[0.5][0]
    assert len(cluster.members) == 2
    assert cluster.diameter == 0.0


@pytest.mark.parametrize("smiles", ["CC(=O)O", "CC(=[18O])[O-]", "OCC=O"])
def test_same_element_is_not_sufficient_for_exchange(smiles):
    mol = Chem.MolFromSmiles(smiles)
    first_oxygen, second_oxygen = [a.GetIdx() for a in mol.GetAtoms() if a.GetSymbol() == "O"]
    coords = [(2 * i, 0, 0) for i in range(4)]
    reversed_oxygen = coords.copy()
    reversed_oxygen[first_oxygen], reversed_oxygen[second_oxygen] = (
        coords[second_oxygen], coords[first_oxygen]
    )
    same = candidate("a", smiles, coords)
    swapped = candidate("b", smiles, reversed_oxygen)
    assert len(cluster_poses([same, swapped])[0.5]) == 2


@pytest.mark.parametrize("smiles_a,smiles_b", [
    ("CC(=O)O", "CC(=O)[O-]"), ("CCCO", "CCOC"),
    ("C[C@H](O)F", "C[C@@H](O)F"), ("CC", "[13CH3]C"),
])
def test_same_geometry_cannot_merge_distinct_chemical_states(smiles_a, smiles_b):
    coords = [(0, 0, 0)] * Chem.MolFromSmiles(smiles_a).GetNumAtoms()
    first = candidate("p1", smiles_a, coords)
    second = candidate("p2", smiles_b, coords)
    assert len(cluster_poses([first, second])[0.5]) == 2


def test_medoid_tie_ignores_source_pose_id_and_scoring_remarks():
    first = candidate("a", "CCO", [(0, 0, 0), (1, 0, 0), (1, 1, 0)])
    second = candidate("b", "CCO", [(0, 0, 0.4), (1, 0, 0.4), (1, 1, 0.4)], source="guided")
    result = cluster_poses([first, second])[0.5][0].representative
    changed = [replace(pose, pose_id=other.pose_id, source=other.source,
                       pdbqt=f"REMARK VINA RESULT: {-100 * i}\n" + pose.pdbqt)
               for i, (pose, other) in enumerate(zip((first, second), (second, first)))]
    representative = cluster_poses(changed)[0.5][0].representative
    assert representative.pdbqt.endswith(result.pdbqt)


def test_tie_for_same_heavy_geometry_uses_polar_hydrogen_before_source_id():
    first = candidate("a", "O", [(0, 0, 0)])
    h_atom = "ATOM      2    H UNL     1       0.000   0.000   1.000  1.00  0.00     0.000 HD\n"
    first = replace(first, pdbqt=first.pdbqt.replace("ENDROOT", h_atom + "ENDROOT"))
    second = replace(first, pose_id="b", source="guided",
                     pdbqt=first.pdbqt.replace("   1.000", "  -1.000"))
    chosen = cluster_poses([first, second])[0.5][0].representative.pdbqt
    changed = [replace(first, pose_id="b", source="guided"), replace(second, pose_id="a", source="vina")]
    assert cluster_poses(changed)[0.5][0].representative.pdbqt == chosen


def test_refuses_missing_or_invalid_atom_correspondence():
    valid = candidate("one", "CO", [(0, 0, 0), (1, 0, 0)])
    bad = valid.pdbqt.replace("REMARK SMILES IDX 1 1 2 2", "REMARK SMILES IDX 1 2 2 1")
    missing = "\n".join(line for line in valid.pdbqt.splitlines() if "SMILES IDX" not in line)
    for pose in (bad, missing, valid.pdbqt + valid.pdbqt):
        with pytest.raises(ValueError, match="one"):
            cluster_poses([replace(valid, pdbqt=pose)])
    with pytest.raises(ValueError, match="one"):
        cluster_poses([valid, valid])
