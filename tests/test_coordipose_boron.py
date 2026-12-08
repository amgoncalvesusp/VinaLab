"""Boron preparation must retain source chemistry across both preparation engines."""

from unittest.mock import patch

import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from core.converter import FileConverter


def ligand(tmp_path, smiles):
    mol = Chem.AddHs(Chem.MolFromSmiles(smiles))
    assert AllChem.EmbedMolecule(mol, randomSeed=9321) == 0
    path = tmp_path / "ligand.sdf"
    Chem.MolToMolFile(mol, str(path))
    return path


@pytest.mark.parametrize("backend", ["meeko", "openbabel", "fallback"])
def test_neutral_arylboronic_acid_keeps_boron_graph(tmp_path, backend):
    from core.converter_boron import validated_boron_graph

    source = ligand(tmp_path, "OB(O)c1ccc(Cl)cc1")
    dest = source.with_suffix(".pdbqt")
    if backend == "fallback":
        with patch("meeko.MoleculePreparation.prepare", side_effect=ValueError("test fallback")):
            result = FileConverter.convert_ligand(source, dest, "sdf")
    else:
        result = FileConverter.convert_ligand(source, dest, "sdf", backend)
    assert result.success, result.errors
    mol = validated_boron_graph(dest)
    charges = [float(line[70:76]) for line in dest.read_text().splitlines() if line.startswith(("ATOM", "HETATM"))]
    assert max(map(abs, charges)) > 0.1
    boron = next(atom for atom in mol.GetAtoms() if atom.GetSymbol() == "B")
    assert boron.GetFormalCharge() == 0
    assert sorted(atom.GetSymbol() for atom in boron.GetNeighbors()) == ["C", "O", "O"]
    assert boron.GetAtomMapNum() > 0
    assert sum(line.startswith("REMARK COORDIPOSE BORON") for line in dest.read_text().splitlines()) == 1


@pytest.mark.parametrize("smiles", ["F[B-](F)(F)c1ccccc1", "B(O)(O)O", "CCB(O)O"])
def test_rejects_out_of_domain_chemistry_without_overwriting(tmp_path, smiles):
    source = ligand(tmp_path, smiles)
    target = tmp_path / "protected.pdbqt"
    target.write_text("original")
    result = FileConverter.convert_ligand(source, target, "sdf")
    assert not result.success
    assert "CoordiPose" in result.errors + result.log
    assert target.read_text() == "original"


def test_carbon_control_unchanged(tmp_path):
    from core.converter_boron import validated_boron_graph

    source = ligand(tmp_path, "OC(O)c1ccc(Cl)cc1")
    result = FileConverter.convert_ligand(source, source.with_suffix(".pdbqt"), "sdf")
    assert result.success, result.errors
    assert validated_boron_graph(result.output_path) is None


def test_stock_legacy_comment_encoding(tmp_path):
    from core.converter_boron import validated_boron_graph

    path = tmp_path / "legacy.pdbqt"
    path.write_bytes("REMARK Ligação\n".encode("latin-1"))
    assert validated_boron_graph(path) is None


@pytest.mark.parametrize("backend", ["meeko", "openbabel"])
def test_mol2_boron_graph(tmp_path, backend):
    from openbabel import pybel
    from core.converter_boron import validated_boron_graph

    source = ligand(tmp_path, "OB(O)c1ccc(Cl)cc1")
    mol2 = source.with_suffix(".mol2")
    mol2.write_text(pybel.readstring("sdf", source.read_text()).write("mol2"))
    result = FileConverter.convert_ligand(mol2, source.with_suffix(".pdbqt"), "mol2", backend)
    assert result.success, result.errors
    assert sum(a.GetAtomicNum() == 5 for a in validated_boron_graph(result.output_path).GetAtoms()) == 1


@pytest.mark.parametrize("smiles,charge", [("[NH3+]Cc1ccc(B(O)O)cc1", 1), ("OC(=O)c1ccc(B(O)O)cc1", 0)])
def test_fallback_preserves_input_protonation_and_total_charge(tmp_path, smiles, charge):
    from core.converter_boron import validated_boron_graph

    source = ligand(tmp_path, smiles)
    result = FileConverter.convert_ligand(source, source.with_suffix(".pdbqt"), "sdf", "openbabel")
    assert result.success, result.errors
    lines = result.output_path.read_text().splitlines()
    assert sum(float(line[70:76]) for line in lines if line.startswith(("ATOM","HETATM"))) == pytest.approx(charge, abs=0.013)
    assert Chem.GetFormalCharge(validated_boron_graph(result.output_path)) == charge


def test_export_pose_and_complex_uses_mapped_boron_aromatic_graph(tmp_path):
    from core.converter_boron import export_mapped_boron
    from core.complex_export import build_complex_mol2, read_export_atoms, validate_export_atoms
    from tabs.results_view import build_complex_pdb

    source = ligand(tmp_path, "OB(O)c1ccc(Cl)cc1")
    result = FileConverter.convert_ligand(source, source.with_suffix(".pdbqt"), "sdf")
    assert result.success, result.errors
    pose = result.output_path.read_text()
    mol2 = export_mapped_boron(pose, "mol2")
    pdb = export_mapped_boron(pose, "pdb")
    for text, fmt in [(pdb, "pdb"), (mol2, "mol2")]:
        validate_export_atoms(read_export_atoms(pose, "pdbqt"), text, fmt)
    assert sum(" C.ar " in line for line in mol2.splitlines()) == 6
    assert sum(line.endswith(" ar") for line in mol2.split("@<TRIPOS>BOND")[1].splitlines()) == 6
    complex_mol2 = build_complex_mol2(mol2, mol2)
    assert sum(line.split()[5] == "C.ar" for line in complex_mol2.split("@<TRIPOS>ATOM")[1].split("@<TRIPOS>")[0].strip().splitlines()) == 12
    receptor = "ATOM      1  CA  ALA A   1      40.000  40.000  40.000  1.00  0.00     0.000 C\n"
    complex_pdb = build_complex_pdb(receptor, pose)
    assert len(read_export_atoms(complex_pdb, "pdb")) == len(read_export_atoms(pose, "pdbqt")) + 1
    assert sum("CONECT" in line for line in complex_pdb.splitlines()) >= 3


def test_unmarked_boron_and_tampered_element_fail(tmp_path):
    from core.converter_boron import MARKER, validated_boron_graph

    source = ligand(tmp_path, "OB(O)c1ccccc1")
    result = FileConverter.convert_ligand(source, source.with_suffix(".pdbqt"), "sdf")
    assert result.success, result.errors
    marked = result.output_path.read_text().splitlines()
    result.output_path.write_text("\n".join(line for line in marked if not line.startswith(MARKER)))
    with pytest.raises(ValueError, match="grafo químico"):
        validated_boron_graph(result.output_path)
    result.output_path.write_text("\n".join(line[:77] + "C" if line.startswith("ATOM") and line[77:].strip() == "B" else line for line in marked))
    with pytest.raises(ValueError, match="elementos"):
        validated_boron_graph(result.output_path)


def test_boron_pdb_requires_typed_source(tmp_path):
    source = ligand(tmp_path, "OB(O)c1ccccc1")
    pdb = source.with_suffix(".pdb")
    Chem.MolToPDBFile(Chem.MolFromMolFile(str(source)), str(pdb))
    result = FileConverter.convert_ligand(pdb, pdb.with_suffix(".pdbqt"), "pdb")
    assert not result.success
    assert "SDF" in result.log + result.errors


def test_duplicate_polar_hydrogen_and_heavy_atom_serial_fails(tmp_path):
    from core.converter_boron import validated_boron_graph

    source = ligand(tmp_path, "OB(O)c1ccccc1")
    out = source.with_suffix(".pdbqt")
    assert FileConverter.convert_ligand(source, out, "sdf").success
    lines = out.read_text().splitlines()
    boron = next(l[6:11] for l in lines if l.startswith("ATOM") and l[77:].strip() == "B")
    hydrogen = next(i for i, l in enumerate(lines) if l.startswith("ATOM") and l[77:].strip() == "HD")
    lines[hydrogen] = lines[hydrogen][:6] + boron + lines[hydrogen][11:]
    out.write_text("\n".join(lines))
    with pytest.raises(ValueError, match="repetido"):
        validated_boron_graph(out)


def test_deleted_oh_hydrogen_fails_source_state_check(tmp_path):
    from core.converter_boron import validated_boron_graph

    source = ligand(tmp_path, "OB(O)c1ccccc1")
    out = source.with_suffix(".pdbqt")
    assert FileConverter.convert_ligand(source, out, "sdf").success
    lines = out.read_text().splitlines()
    hydrogen = next(i for i, l in enumerate(lines) if l.startswith("ATOM") and l[77:].strip() == "HD")
    del lines[hydrogen]
    out.write_text("\n".join(lines))
    with pytest.raises(ValueError, match="protonação"):
        validated_boron_graph(out)


def test_fallback_maps_source_atom_substitution_is_rejected(tmp_path):
    from core.converter_boron import attach_source_boron_graph, MARKER

    source = ligand(tmp_path, "OB(O)c1ccccc1")
    prepared = source.with_suffix(".pdbqt")
    assert FileConverter.convert_ligand(source, prepared, "sdf", "openbabel").success
    lines = prepared.read_text().splitlines()
    prepared.write_text("\n".join(line.replace(" B ", " C ")[:-1] + "C" if line.startswith("ATOM") and line[77:].strip() == "B" else line
                                  for line in lines if not line.startswith(MARKER)))
    with pytest.raises(ValueError, match="correspondência"):
        attach_source_boron_graph(source, prepared)
