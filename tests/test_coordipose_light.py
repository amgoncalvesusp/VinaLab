"""Regression tests for CoordiPose selection and native CLI dispatch."""

import os
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from core import docking_engine, native_tools
from core.docking_engine import DockingWorker
from tabs.docking_tab import ScoringFunctionSelector

APP = QApplication.instance() or QApplication([])


def make_worker(tmp_path):
    ligand = tmp_path / "lig.pdbqt"
    ligand.write_text("ROOT\nENDROOT\nTORSDOF 0\n")
    return DockingWorker(tmp_path / "rec.pdbqt", None, None, [ligand], tmp_path,
                         {"scoring_functions": ["coordipose"]})


@pytest.mark.parametrize("token", ["Co", "CO"])
def test_cobalt_stays_element_through_staging_and_export(tmp_path, token):
    from core.complex_export import read_export_atoms
    from core.file_utils import sanitize_pdbqt_for_vina
    from tabs.results_view import pdbqt_text_to_view_pdb

    path = tmp_path / "cobalt.pdbqt"
    path.write_text(f"HETATM    1 CO    CO A   1       4.000   2.000   1.000  1.00  0.00     2.000 {token}\n")
    staged = sanitize_pdbqt_for_vina(path, tmp_path, "receptor").path.read_text()
    assert staged.split()[-1] == "Co"
    assert read_export_atoms(pdbqt_text_to_view_pdb(staged, False), "pdb")[0].element == "CO"


@pytest.mark.parametrize("key", ["coordipose", "coordipose-radial"])
def test_explicit_selection_survives_missing_engine(tmp_path, key):
    with patch("tabs.docking_tab.EnvironmentManager", return_value=Mock(user_dir=tmp_path)), \
         patch("tabs.docking_tab.find_coordipose_executable", return_value=None):
        selector = ScoringFunctionSelector()
        selector.set_selected_keys([key])
        selector.retranslate_ui("en")
        assert selector.selected_keys() == [key]
        assert "experimental" in selector.checkboxes[key].text().lower()
        assert "unavailable" in selector.description_labels[key].text().lower()


@pytest.mark.skipif(not sys.platform.startswith(("linux", "win")), reason="Windows/Linux native build")
def test_correct_runtime_discovery(tmp_path, monkeypatch):
    root = tmp_path / "app"
    monkeypatch.setattr(native_tools.sys, "_MEIPASS", str(root), raising=False)
    folder, name = ("windows", "coordipose.exe") if os.name == "nt" else ("linux", "coordipose")
    binary = root / "tools" / "coordipose" / folder / name
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"test")
    binary.chmod(0o755)
    assert native_tools.find_coordipose_executable() == binary


def test_linux_uses_active_openbabel_ahead_of_windows_checkout(tmp_path, monkeypatch):
    project_file = tmp_path / "project/core/native_tools.py"
    win = tmp_path / "project/.venv/Lib/site-packages/openbabel"
    active = tmp_path / "linux-env/site-packages/openbabel"
    for folder, extension in ((win, "formats_common.obf"), (active, "pdbformat.so")):
        folder.mkdir(parents=True)
        (folder / extension).touch()
    monkeypatch.setattr(native_tools, "__file__", str(project_file))
    monkeypatch.setattr(native_tools.sys, "platform", "linux")
    monkeypatch.setattr(native_tools.importlib.util, "find_spec", lambda _: Mock(origin=str(active / "__init__.py")))
    roots = native_tools._openbabel_roots()
    assert win not in roots
    assert active in roots


def test_stock_vina_cannot_be_used_for_coordipose(tmp_path, monkeypatch):
    worker = make_worker(tmp_path)
    monkeypatch.setattr(docking_engine, "Vina", Mock())
    with patch("core.docking_engine.find_coordipose_executable", return_value=None):
        assert worker._selected_scoring_functions() == ["coordipose"]
        with pytest.raises(RuntimeError, match="CoordiPose"):
            worker._run_ligand_with_scoring(worker.ligand_paths[0], "coordipose", Path("vina"))
    docking_engine.Vina.assert_not_called()


def test_coordipose_rows_use_dedicated_cli_and_version(tmp_path):
    worker = make_worker(tmp_path)
    native = tmp_path / "coordipose"
    with patch("core.docking_engine.find_coordipose_executable", return_value=native), \
         patch("core.docking_engine.coordipose_version", return_value="CoordiPose test"), \
         patch.object(worker, "_dock_single_ligand_cli", return_value=[{"affinity": -3}]) as dock:
        rows = worker._run_ligand_with_scoring(worker.ligand_paths[0], "coordipose", Path("vina"))
    dock.assert_called_once_with(worker.ligand_paths[0], native)
    assert rows[0]["scoring_key"] == "coordipose"
    assert rows[0]["scoring_version"] == "CoordiPose test"


def test_coordipose_rejects_flexible_receptor(tmp_path):
    worker = make_worker(tmp_path)
    worker.flexible_receptor_path = tmp_path / "flex.pdbqt"
    with pytest.raises(ValueError, match="rigid"):
        worker._run_ligand_with_scoring(worker.ligand_paths[0], "coordipose", None)


@pytest.mark.parametrize("key", ["vina", "vinardo", "coordipose"])
def test_boron_requires_documented_chemistry_and_compatible_engine(tmp_path, key):
    worker = make_worker(tmp_path)
    worker.ligand_paths[0].write_text(
        "ATOM      1  B   UNL     1       0.000   0.000   0.000  1.00  0.00     0.000 B \n"
    )
    with pytest.raises(ValueError, match="CoordiPose"):
        worker._run_ligand_with_scoring(worker.ligand_paths[0], key, Path("vina"))


def test_report_distinguishes_pose_scores_from_affinity():
    from tabs.report_tab import ReportTab

    report = ReportTab()
    report.set_results([
        {"ligand_name": "a", "affinity": -2, "scoring_key": "coordipose", "scoring_function": "CoordiPose"},
        {"ligand_name": "a", "affinity": -6, "scoring_key": "vina", "scoring_function": "Vina"},
    ])
    assert "CoordiPose" in report.best_label.text()
    assert "Vina" in report.best_label.text()
    assert "afinidade" not in report.form_labels["best_affinity"].text().lower()


def test_independent_searches_do_not_share_pose_rank_or_top_ten():
    from tabs.report_tab import ReportTab
    from tabs.results_tab import ResultsTab

    rows = [
        {"ligand_name": "a", "mode": mode, "affinity": -100 + mode, "scoring_key": "vina", "scoring_function": "Vina"}
        for mode in range(1, 12)
    ] + [{"ligand_name": "a", "mode": 1, "affinity": 0.0,
          "scoring_key": "coordipose", "scoring_function": "CoordiPose"}]
    report = ReportTab()
    report.set_results(rows)
    table = report._dynamic_results_table()
    assert len(table._cellvalues) == 12  # header + top 10 Vina + one CoordiPose
    assert ResultsTab._build_consensus_rows(Mock(results=rows), ["Vina", "CoordiPose"]) == []


def test_site_export_distinguishes_legacy_results_from_other_methods():
    from tabs.results_tab import ResultsTab

    pose = {"ligand_name": "a", "mode": 1, "affinity": -3, "rmsd_lb": 0, "rmsd_ub": 0}
    rows = [dict(pose, scoring_key="coordipose"), dict(pose, scoring_key="vina")]
    tab = Mock()
    tab._scoring_headers.return_value = []
    export = ResultsTab._dataframe(tab, rows)
    assert list(export["Receptor Zn/Co site terms"]) == ["Not reported", ""]
    assert "Receptor Zn/Co site terms" not in ResultsTab._dataframe(tab, [rows[1]])
