"""Exercise the actual experimental Docking action and both native generators."""

import hashlib
import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from core.combined_search import APP_ROOT, load_candidates
from core.environment_manager import EnvironmentManager
from tabs.combined_search_dialog import CombinedSearchDialog
from tabs.docking_tab import DockingTab
from tabs.setup_tab import SetupTab


def test_combined_action_searches_real_files_ranks_and_exports(tmp_path, monkeypatch):
    root = APP_ROOT / "coordipose"
    case = root / "experiments/co_transfer/cases_b/8phm_oxa"
    native = root / "build_dev_d2/coordipose.exe"
    if os.name != "nt" or not native.is_file() or not (case / "ligand.sdf").is_file():
        pytest.skip("Requires the frozen Windows CoordiPose D2 and prepared 8PHM case")
    monkeypatch.setattr(EnvironmentManager, "_user_data_dir", lambda self: tmp_path / "prefs")
    app = QApplication.instance() or QApplication([])
    setup = SetupTab()
    setup.set_receptor_file(str(case / "receptor.pdbqt"))
    setup.set_ligand_file(str(case / "ligand.pdbqt"))
    tab = DockingTab(setup, None, None)
    tab.output_edit.setText(str(tmp_path))
    tab.show()
    capture = {}

    def open_and_run():
        dialog = app.activeModalWidget()
        if not isinstance(dialog, CombinedSearchDialog):
            capture["error"] = "Docking button failed to launch the experimental dialog."
            if dialog is not None:
                dialog.reject()
            return
        capture["native"] = dialog.native.text()
        capture["sdf"] = dialog.ligand_sdf.text()
        dialog.cpu.setValue(6.0)
        dialog.start_button.click()
        if not dialog.worker:
            capture["error"] = dialog.status.text()
            dialog.reject()
            return

        def collect():
            capture["directory"] = dialog.result_directory
            capture["status"] = dialog.status.text()
            capture["rows"] = dialog.table.rowCount()
            dialog.reject()

        dialog.worker.finished.connect(collect)
        watchdog.timeout.connect(dialog._cancel)
        watchdog.start(90000)

    watchdog = QTimer()
    watchdog.setSingleShot(True)
    QTimer.singleShot(0, open_and_run)
    tab.combined_search_button.click()
    watchdog.stop()
    tab.close()
    setup.close()

    assert "error" not in capture, capture.get("error")
    assert Path(capture["native"]) == native
    assert Path(capture["sdf"]) == case / "ligand.sdf"
    directory = capture.get("directory")
    assert directory is not None, capture.get("status")
    report = json.loads((directory / "run.json").read_bytes())
    assert report["status"] == "complete", capture["status"]
    assert report["source_arms_with_poses"] == ["d2", "graph"]
    assert report["executable"]["version"].startswith("CoordiPose 0.1.0-d2 ")
    assert report["executable"]["sha256"] == hashlib.sha256(native.read_bytes()).hexdigest()
    assert report["executable"]["same_binary_as_benchmark"]
    search_driver = APP_ROOT / "core/combined_search.py"
    assert report["runtime"]["source_sha256"][search_driver.name] == hashlib.sha256(search_driver.read_bytes()).hexdigest()
    assert report["d2_grid_A"] == [24.0] * 3
    gen = report["generation"]
    assert gen["within_cpu_budget"] and gen["cpu_seconds"] <= 6.0
    d2, graph = gen["stages"]
    assert d2["quota"] == graph["quota"] == 2.5
    args = d2["invocations"][0]["argv"]
    for flag, value in (("--scoring", "coordipose-radial"), ("--cpu", "1"), ("--seed", "22037"),
                        ("--exhaustiveness", "1"), ("--num_modes", "9"), ("--energy_range", "8")):
        assert args[args.index(flag) + 1] == value
    assert graph["invocations"][0]["argv"][1:3] == ["-m", "core.combined_graph_worker"]

    rows = report["poses"]
    assert 1 <= len(rows) == capture["rows"] < gen["candidate_count"]
    assert [row["rank"] for row in rows] == list(range(1, len(rows) + 1))
    assert [row["score"] for row in rows] == sorted(row["score"] for row in rows)
    assert report["ranking"]["tie_break"] == ["scoring_input_sha256", "pose_id"]
    assert report["ranking"]["complete"]
    assert report["ranking"]["unit"] == "kcal/mol"
    assert (directory / "poses.csv").is_file()
    for row in rows:
        payload = (directory / row["path"]).read_bytes()
        source, seed, mode = row["pose_id"].split("-")
        original = directory / "generation" / source / (f"{seed}.pdbqt" if source == "d2" else f"{seed}/pose.pdbqt")
        candidates = load_candidates(original, source, int(seed))
        assert payload == candidates[int(mode) - 1].pdbqt.encode("utf-8")
        assert hashlib.sha256(payload).hexdigest() == row["exported_sha256"]
