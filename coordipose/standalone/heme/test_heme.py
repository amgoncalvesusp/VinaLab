from pathlib import Path

import pytest

from .score import energies_from_cache, make_site, parse_models, score_rows, torsion_scale
from .build import build
from .score import main


HERE = Path(__file__).resolve().parent


def test_distinct_ligand_normalizations():
    for n in (1, 3, 5):
        expected = 1 / (1 + 0.05846 * n)
        assert torsion_scale([[round(-7 * expected, 3), -7, 0, 0, 0, 0, 0, 0]]) == expected
    with pytest.raises(ValueError, match="normalization"):
        torsion_scale([[12, -7, 0, 0, 0, 0, 0, 0]])


def test_site_and_unoccupied_face_from_prepared_receptor():
    rec = (HERE / "example/receptor.pdbqt").read_text()
    poses = parse_models((HERE / "example/poses.pdbqt").read_text())
    site = make_site(rec, "A:300")
    assert len(site.blocked_faces) == 1
    rows = score_rows(poses, site, [[-4, -4, 0, 0, 0, 0, 0, 0]] * 2)
    assert rows[0]["axial"] == pytest.approx(-2.0)
    assert rows[0]["adjusted"] < rows[1]["adjusted"]
    with pytest.raises(ValueError):
        make_site(rec, "B:300")


def test_reject_noncongruent_models():
    original = (HERE / "example/poses.pdbqt").read_text()
    before, after = original.split("MODEL 2")
    with pytest.raises(ValueError):
        parse_models(before + "MODEL 2" + after.replace(" NA", " OA"))
    with pytest.raises(ValueError):
        parse_models(original.replace("ENDMDL", "", 1))


def test_cache_rejects_new_coordinates_and_nonzero_unbound():
    cache = {
        "schema": "coordipose-fixed-v1",
        "engine": "vina-1.2.7-score(0.0)",
        "receptor_sha256": "a",
        "poses_sha256": "b",
        "center": [0, 0, 0],
        "size": [12] * 3,
        "energies": [[-4, -4, 0, 0, 0, 0, 0, 0]],
    }
    assert energies_from_cache(cache, "a", "b", [0.0, 0.0, 0.0], [12.0] * 3, 1) == cache["energies"]
    with pytest.raises(ValueError):
        energies_from_cache(cache, "a", "c", [0] * 3, [12] * 3, 1)
    with pytest.raises(ValueError):
        energies_from_cache(
            {**cache, "energies": [[-4, -4, 0, 0, 0, 0, 0, 1]]}, "a", "b", [0] * 3, [12] * 3, 1
        )


def test_example_cli_and_archive(tmp_path):
    import csv
    import zipfile

    inp = HERE / "example"
    dest = tmp_path / "rank.csv"
    opts = [
        "--site",
        "A:300",
        "--receptor",
        str(inp / "receptor.pdbqt"),
        "--poses",
        str(inp / "poses.pdbqt"),
        "--center",
        "0",
        "0",
        "0",
        "--size",
        "12",
        "12",
        "12",
        "--use-cache",
        str(inp / "native_energies.json"),
        "--output",
        str(dest),
    ]
    main(opts)
    with dest.open() as handle:
        rows = list(csv.DictReader(handle))
    assert [r["model"] for r in rows] == ["1", "2"]
    assert float(rows[0]["adjusted"]) == pytest.approx(-1.1300770125)
    with pytest.raises(ValueError, match="distinct"):
        main(opts)
    bundle = build(HERE.parents[2], tmp_path, "1.2.0")
    with zipfile.ZipFile(bundle) as archive:
        names = archive.namelist()
        assert all(name.startswith("CoordiPose-heme-1.2.0/") for name in names)
        assert not any("metadata.json" in name or "results/" in name for name in names)
        assert archive.testzip() is None
