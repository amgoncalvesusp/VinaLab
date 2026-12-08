from hashlib import sha256
import json
from pathlib import Path
import sys

import pytest

from core import protein_protonation as preparation
from core.protein_protonation import ProtonationCancelled, ProtonationError, prepare_protein_at_ph
from protonation_helper import PDB_MARKER
from protonation_helper.model import _protected, _terminus_keys, _transfer
from protonation_helper.records import explicit_connections, parse_input, parse_atom


def atom(serial, name, alt=" ", res="ALA", chain="A", seq=1, x=0, occupancy=1, element="C", record="ATOM"):
    return (f"{record:6}{serial:5d} {name:4s}{alt}{res:3s} {chain}{seq:4d}    "
            f"{x:8.3f}{0:8.3f}{0:8.3f}{occupancy:6.2f}{20:6.2f}          {element:>2s}")


def test_altloc_picks_whole_residue_and_keeps_shared_atoms():
    rows = [atom(1, " CA "), atom(2, " CB ", "A", occupancy=.6),
            atom(3, " CG ", "A", occupancy=.3), atom(4, " CB ", "B", occupancy=.4),
            atom(5, " CG ", "B", occupancy=.7)]
    selection = parse_input("\n".join(rows))
    assert [item.serial for item in selection.atoms] == [1, 4, 5]
    assert {item.line[16] for item in selection.atoms} == {" "}
    assert selection.altlocs[0]["selected"] == "B"


def test_parse_keeps_first_model_and_hetero_filter_by_chain_and_residue():
    first_model = [atom(1, " CA "), atom(2, "ZN  ", res=" ZN", seq=2, element="ZN", record="HETATM"),
                   atom(3, " O  ", res="HOH", seq=3, element="O", record="HETATM"),
                   atom(4, " CA ", chain="B")]
    text = "\n".join(["MODEL        1", *first_model, "ENDMDL", "MODEL        2", atom(5, " CA "), "ENDMDL"])
    selection = parse_input(text, chain="A", strip_hetero=True, keep_residues={"ZN"})
    assert [item.serial for item in selection.atoms] == [1, 2]
    assert selection.model_count == 2
    assert selection.removed_hetero == selection.removed_chain == 1


def test_bad_coordinates_fail():
    row = atom(1, " CA ")
    with pytest.raises(ValueError, match="finite"):
        parse_atom(row[:30] + "     nan" + row[38:])


def test_metal_backbone_donor_keeps_original_hydrogen():
    backbone = atom(1, " N  ", element="N")
    hydrogen = atom(2, " H  ", x=-1., element="H")
    metal = atom(3, "ZN  ", res=" ZN", seq=2, x=2.4, element="ZN", record="HETATM")
    selection = parse_input("\n".join((backbone, hydrogen, metal)))
    _, contacts, reasons, sites = _protected(selection)
    original = selection.atoms[:2]
    predicted = parse_atom(backbone), parse_atom(atom(4, " H  ", x=1., element="H"))
    projected = _transfer(original[0].residue, original, predicted, reasons, sites, set())
    assert contacts[0]["protein"]["atom"] == "N"
    assert projected.previous == original[1:]
    assert projected.predicted == ()


def test_link_for_discarded_alternate_is_excluded():
    donor = atom(1, " N  ", "A", element="N")
    alternative = atom(2, " N  ", "B", occupancy=.4, element="N")
    metal = atom(3, "ZN  ", res=" ZN", seq=2, x=4., element="ZN", record="HETATM")
    link = f"LINK        {alternative[12:27]}{'':15}{metal[12:27]}"
    selection = parse_input("\n".join((donor, alternative, metal, link)))
    assert list(explicit_connections(selection)) == []


@pytest.mark.parametrize("ph", [-0.01, 14.01, float("nan"), float("inf")])
def test_invalid_ph_changes_no_files(tmp_path: Path, ph):
    source, target = tmp_path / "input.pdb", tmp_path / "target.pdb"
    source.write_bytes(b"source")
    target.write_bytes(b"existing target")
    with pytest.raises(ProtonationError, match="0.*14"):
        prepare_protein_at_ph(source, target, ph=ph)
    assert source.read_bytes() == b"source"
    assert target.read_bytes() == b"existing target"


def test_source_and_destination_cannot_alias(tmp_path):
    source = tmp_path / "same.pdb"
    source.write_bytes(b"source")
    with pytest.raises(ProtonationError, match="different"):
        prepare_protein_at_ph(source, source, ph=7)
    assert source.read_bytes() == b"source"


def test_terminus_keys_forward_propkas_to_pdb2pqr_terminus_patches():
    estimates = [
        {"group_label": "N+    1 A", "res_name": "MET"},
        {"group_label": "C-   76 A", "res_name": "GLY"},
        {"group_label": "GLU  24 A", "res_name": "GLU"},
    ]
    assert [row["res_name"] for row in _terminus_keys(estimates)] == ["N+", "C-", "GLU"]
    assert estimates[0]["res_name"] == "MET"


def test_prepared_pdb_guard_recognizes_copy_with_unknown_extension(tmp_path):
    edited = tmp_path / "prepared_again.txt"
    edited.write_text(f"HEADER test\n{PDB_MARKER} PH 7\n", encoding="ascii")
    assert preparation.is_ph_prepared_pdb(edited)
    ordinary_pdbqt = tmp_path / "ordinary.pdbqt"
    ordinary_pdbqt.write_text("REMARK ordinary receptor\n", encoding="ascii")
    ordinary_pdbqt.with_suffix(".protonation.json").write_text("{}", encoding="ascii")
    assert not preparation.is_ph_prepared_pdb(ordinary_pdbqt)


def test_cancel_preserves_previous_pdb_and_report(tmp_path, monkeypatch):
    monkeypatch.setattr(preparation, "_helper_command", lambda: (
        sys.executable, "-c", "import time; time.sleep(5)",
    ))
    source, target = tmp_path / "input.pdb", tmp_path / "output.pdb"
    report = target.with_suffix(".protonation.json")
    source.write_bytes(b"source")
    target.write_bytes(b"prior output")
    report.write_bytes(b"prior report")
    checks = iter([False, False, True])
    with pytest.raises(ProtonationCancelled):
        prepare_protein_at_ph(source, target, ph=7, cancel=lambda: next(checks))
    assert target.read_bytes() == b"prior output"
    assert report.read_bytes() == b"prior report"
    assert sorted(item.name for item in tmp_path.iterdir()) == ["input.pdb", "output.pdb", "output.protonation.json"]


def test_timeout_preserves_previous_pdb_and_report(tmp_path, monkeypatch):
    monkeypatch.setattr(preparation, "_helper_command", lambda: (sys.executable, "-c", "import time; time.sleep(5)"))
    monkeypatch.setattr(preparation, "TIMEOUT", 0.01)
    source, target = tmp_path / "source.pdb", tmp_path / "output.pdb"
    report = target.with_suffix(".protonation.json")
    source.write_bytes(b"source")
    target.write_bytes(b"previous")
    report.write_text("{}")
    with pytest.raises(ProtonationError, match="exceeded"):
        prepare_protein_at_ph(source, target, ph=7.0)
    assert target.read_bytes() == b"previous"
    assert report.read_text() == "{}"


def test_invalid_helper_output_does_not_overwrite_existing_pair(tmp_path, monkeypatch):
    def write_mismatched_receipt(arguments, log, cancel):
        paths = {flag: Path(value) for flag, value in zip(arguments[::2], arguments[1::2])}
        paths["--output"].write_text(f"{PDB_MARKER} PH 7\n", encoding="ascii")
        paths["--report"].write_text(json.dumps({
            "protocol": 1, "ph": 7.0, "output_sha256": "wrong",
            "input_sha256": sha256(paths["--input"].read_bytes()).hexdigest(), "hydrogen_states": [{}],
        }), encoding="utf-8")

    monkeypatch.setattr(preparation, "_invoke", write_mismatched_receipt)
    source, target = tmp_path / "input.pdb", tmp_path / "output.pdb"
    report = target.with_suffix(".protonation.json")
    source.write_bytes(b"source")
    target.write_bytes(b"prior output")
    report.write_bytes(b"prior report")
    with pytest.raises(ProtonationError, match="failed verification"):
        prepare_protein_at_ph(source, target, ph=7)
    assert target.read_bytes() == b"prior output"
    assert report.read_bytes() == b"prior report"
