"""Check fixed-column PDBQT protonation preservation and fail-closed behavior."""

from pathlib import Path

import pytest

from core.protonation_pdbqt import write_protonation_preserving_pdbqt


def _pdb_atom(serial, name, residue, seq, xyz, element, *, record="ATOM", charge=""):
    x, y, z = xyz
    return (f"{record:6}{serial:5d} {name:4s} {residue:3s} A{seq:4d}    "
            f"{x:8.3f}{y:8.3f}{z:8.3f}{1:6.2f}{10:6.2f}{'':10}{element:>2s}{charge:>2s}")


def _write_fixture(path: Path, include_unknown_group: bool = False) -> None:
    # Fully hydrogenated glycine with N-terminal ammonium and carboxylate.
    atoms = [
        (" N", "N", (-0.825, 1.120, 0.000)), (" CA", "C", (0., 0., 0.)),
        (" C", "C", (1.512, 0., 0.)), (" O", "O", (2.134, 1.055, 0.)),
        (" OXT", "O", (2.171, -1.075, 0.)), (" H1", "H", (-1.808, .823, 0.)),
        (" H2", "H", (-.614, 1.676, .835)), (" H3", "H", (-.614, 1.676, -.835)),
        (" HA2", "H", (-.403, -.511, -.883)), (" HA3", "H", (-.403, -.511, .883)),
    ]
    rows = [_pdb_atom(i, name, "GLY", 1, xyz, element)
            for i, (name, element, xyz) in enumerate(atoms, 1)]
    rows.append(_pdb_atom(11, " O", "LIG" if include_unknown_group else "HOH", 2,
                          (5., 5., 5.), "O", record="HETATM"))
    path.write_text("\n".join([*rows, "END", ""]), encoding="ascii")


def test_writer_preserves_real_polar_hydrogens_and_water(tmp_path):
    pytest.importorskip("openbabel")
    source, out = tmp_path / "glycine.pdb", tmp_path / "glycine.pdbqt"
    _write_fixture(source)
    report = write_protonation_preserving_pdbqt(source, out, report={})
    rows = [row for row in out.read_text().splitlines() if row.startswith(("ATOM", "HETATM"))]
    by_name = {(row[17:20], row[12:16].strip()): row for row in rows}
    assert len(rows) == 9
    assert {name for (_, name), row in by_name.items() if row[77:].strip() == "HD"} == {"H1", "H2", "H3"}
    assert by_name[("GLY", "N")][77:].strip() == "N"
    assert by_name[("GLY", "OXT")][77:].strip() == "OA"
    assert by_name[("HOH", "O")].startswith("HETATM")
    assert report["total_formal_charge"] == 0
    assert report["total_pdbqt_charge"] == pytest.approx(0, abs=0.005)


def test_writer_rejects_unparameterized_hetero_and_leaves_existing_output(tmp_path):
    source, out = tmp_path / "glycine.pdb", tmp_path / "glycine.pdbqt"
    _write_fixture(source, include_unknown_group=True)
    out.write_bytes(b"existing target")
    with pytest.raises(ValueError, match="LIG"):
        write_protonation_preserving_pdbqt(source, out, report={})
    assert out.read_bytes() == b"existing target"


def test_protonated_carboxyl_and_neutral_amino_types_reach_pdbqt(tmp_path):
    pytest.importorskip("openbabel")
    source, out = tmp_path / "glycine.pdb", tmp_path / "glycine.pdbqt"
    _write_fixture(source)
    rows = [row for row in source.read_text().splitlines() if row[12:16].strip() != "H3"]
    rows.insert(-1, _pdb_atom(12, " HXT", "GLY", 1, (3.17, -1.08, 0.), "H"))
    source.write_text("\n".join(rows) + "\n", encoding="ascii")
    metadata = write_protonation_preserving_pdbqt(source, out, report={})
    types = {row[12:16].strip(): row[77:].strip() for row in out.read_text().splitlines()
             if row.startswith("ATOM")}
    assert types["N"] == "NA"
    assert types["OXT"] == "O"
    assert types["HXT"] == "HD"
    assert metadata["total_formal_charge"] == 0


def test_zinc_requires_an_explicit_ionic_charge(tmp_path):
    source, out = tmp_path / "glycine.pdb", tmp_path / "glycine.pdbqt"
    _write_fixture(source)
    rows = source.read_text().splitlines()
    rows.insert(-1, _pdb_atom(12, "ZN", " ZN", 3, (0., 5., 0.), "ZN", record="HETATM"))
    source.write_text("\n".join(rows) + "\n", encoding="ascii")
    with pytest.raises(ValueError, match="explicit PDB formal charge"):
        write_protonation_preserving_pdbqt(source, out, report={})
    assert not out.exists()


@pytest.mark.parametrize("last_insertion_code", [" ", ""])
def test_writer_rejects_a_declared_disulfide_with_missing_atoms(tmp_path, last_insertion_code):
    pytest.importorskip("openbabel")
    source, out = tmp_path / "glycine.pdb", tmp_path / "glycine.pdbqt"
    _write_fixture(source)
    text = source.read_text()
    connection = f"SSBOND {1:3d} CYS A {1:4d}    CYS A {2:4d}{last_insertion_code}"
    source.write_text(connection + "\n" + text, encoding="ascii")
    with pytest.raises(ValueError, match="connection has a missing endpoint"):
        write_protonation_preserving_pdbqt(source, out, report={})
    assert not out.exists()


def test_writer_rejects_unresolved_metal_site_before_publishing(tmp_path):
    source, out = tmp_path / "glycine.pdb", tmp_path / "glycine.pdbqt"
    _write_fixture(source)
    report = {"preserved_residues": [{"chain": "A", "seq": 1, "icode": " ", "name": "GLY",
                                     "reasons": ["metal_first_shell"]}]}
    with pytest.raises(ValueError, match="metal_first_shell"):
        write_protonation_preserving_pdbqt(source, out, report=report)
    assert not out.exists()


@pytest.mark.parametrize("carboxyl_charge", ["1-", ""])
def test_explicit_zinc_contact_requires_a_verifiable_carboxyl_state(tmp_path, carboxyl_charge):
    pytest.importorskip("openbabel")
    source, out = tmp_path / "site.pdb", tmp_path / "site.pdbqt"
    _write_fixture(source)
    rows = [row.replace("GLY", "ASP") for row in source.read_text().splitlines()[:8]]
    rows.extend([
        _pdb_atom(12, " CB", "ASP", 1, (0., -1.51, 0.), "C"),
        _pdb_atom(13, " CG", "ASP", 1, (0., -2.98, 0.), "C"),
        _pdb_atom(14, " OD1", "ASP", 1, (-1.03, -3.68, 0.), "O", charge=carboxyl_charge),
        _pdb_atom(15, " OD2", "ASP", 1, (1.03, -3.68, 0.), "O"),
        _pdb_atom(16, "ZN", " ZN", 2, (1.03, -5.68, 0.), "ZN", record="HETATM", charge="2+"),
        "CONECT   15   16", "END", "",
    ])
    source.write_text("\n".join(rows), encoding="ascii")
    provenance = {"preserved_residues": [{"chain": "A", "seq": 1, "icode": " ", "name": "ASP",
                                           "reasons": ["metal_first_shell", "linked_nonprotein"]}]}
    if not carboxyl_charge:
        with pytest.raises(ValueError, match="Missing hydroxyl H or declared carboxylate charge"):
            write_protonation_preserving_pdbqt(source, out, report=provenance)
        assert not out.exists()
        return
    report = write_protonation_preserving_pdbqt(source, out, report=provenance)
    zinc = next(row for row in out.read_text().splitlines() if row.startswith("HETATM"))
    assert zinc[30:54] == rows[-4][30:54]
    assert zinc[77:].strip() == "Zn"
    assert float(zinc[70:76]) == 2
    assert report["total_formal_charge"] == 1
    assert report["validated_metal_contact_residues"] == 1


def test_metal_contacts_also_validate_terminal_carboxylates(tmp_path):
    pytest.importorskip("openbabel")
    source, out = tmp_path / "site.pdb", tmp_path / "site.pdbqt"
    _write_fixture(source)
    rows = source.read_text().splitlines()
    rows.insert(-1, _pdb_atom(12, "ZN", " ZN", 3, (3.895, -2.100, 0.), "ZN", record="HETATM", charge="2+"))
    source.write_text("\n".join(rows) + "\n", encoding="ascii")
    with pytest.raises(ValueError, match="Missing hydroxyl H or declared carboxylate charge"):
        write_protonation_preserving_pdbqt(source, out, report={})
    assert not out.exists()

    rows[4] = rows[4][:78].ljust(78) + "1-"
    source.write_text("\n".join(rows) + "\n", encoding="ascii")
    report = write_protonation_preserving_pdbqt(source, out, report={})
    assert report["total_formal_charge"] == 2
    assert report["validated_metal_contact_residues"] == 1


def test_real_peptide_preserves_acid_and_histidine_states_at_two_ph_values(tmp_path):
    from core.converter import FileConverter
    from core.protein_protonation import ProtonationError, _helper_command, prepare_protein_at_ph

    Chem = pytest.importorskip("rdkit.Chem")
    AllChem = pytest.importorskip("rdkit.Chem.AllChem")
    pytest.importorskip("openbabel")
    try:
        _helper_command()
    except ProtonationError as exc:
        pytest.skip(str(exc))
    source = tmp_path / "peptide.pdb"
    peptide = Chem.AddHs(Chem.MolFromSequence("AHDA"))
    assert AllChem.EmbedMolecule(peptide, randomSeed=42) == 0
    Chem.MolToPDBFile(Chem.RemoveHs(peptide), str(source))

    for ph, histidine_types, acid_types in ((2, {"N"}, {"O", "OA"}), (8, {"N", "NA"}, {"OA"})):
        prepared = prepare_protein_at_ph(source, tmp_path / f"peptide-{ph}.pdb", ph=ph)
        outcome = FileConverter.auto_convert(prepared.output_path, "receptor")
        assert outcome.success, outcome.errors
        rows = outcome.output_path.read_text().splitlines()
        assert {row[77:].strip() for row in rows if row[17:20] == "HIS" and row[12:16].strip() in {"ND1", "NE2"}} == histidine_types
        assert {row[77:].strip() for row in rows if row[17:20] == "ASP" and row[12:16].strip() in {"OD1", "OD2"}} == acid_types
