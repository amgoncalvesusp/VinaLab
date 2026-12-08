"""Failure and fallback paths for native CoordiPose discovery and provenance."""
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from core import native_tools


def stub_version_probe(monkeypatch, rc=0, stdout="", stderr=""):
    def run(command, **kwargs):
        assert command[-1] == "--version"
        if rc and kwargs.get("check"):
            raise subprocess.CalledProcessError(rc, command, output=stdout, stderr=stderr)
        return subprocess.CompletedProcess(command, rc, stdout, stderr)

    monkeypatch.setattr(native_tools.subprocess, "run", run)
    monkeypatch.setattr(native_tools, "native_tool_env", lambda _path: {})


def test_identity_can_be_read_from_stderr(monkeypatch):
    identity = "CoordiPose 0.1.0-d2 (AutoDock Vina v1.2.7)"
    stub_version_probe(monkeypatch, stdout="Tool launcher", stderr=identity)
    assert native_tools.coordipose_version(Path("scoring tool")) == identity


@pytest.mark.parametrize("banner", [
    "AutoDock Vina v1.2.7",
    "Using Vina because CoordiPose is unavailable",
    "CoordiPose unavailable",
])
def test_no_scientific_attribution_from_diagnostic_text(monkeypatch, banner):
    stub_version_probe(monkeypatch, stdout=banner)
    with pytest.raises(RuntimeError, match="CoordiPose"):
        native_tools.coordipose_version(Path("test scorer"))


def test_version_probe_exposes_native_error(monkeypatch):
    stub_version_probe(monkeypatch, rc=1, stderr="model metadata unreadable")
    with pytest.raises(RuntimeError, match="model metadata unreadable"):
        native_tools.coordipose_version(Path("test scorer"))


def test_version_probe_timeout_identifies_failed_engine(monkeypatch):
    hung = Mock(side_effect=subprocess.TimeoutExpired(["scorer", "--version"], 10))
    monkeypatch.setattr(native_tools.subprocess, "run", hung)
    monkeypatch.setattr(native_tools, "native_tool_env", lambda _path: {})
    with pytest.raises(RuntimeError, match="CoordiPose.*timed out"):
        native_tools.coordipose_version(Path("test scorer"))


@pytest.mark.parametrize(("platform", "expected_name"), [
    ("win32", "coordipose.exe"), ("linux", "coordipose"),
])
def test_missing_bundle_discovers_only_dedicated_path_binary(tmp_path, monkeypatch, platform, expected_name):
    monkeypatch.setattr(native_tools, "__file__", str(tmp_path / "app" / "core" / "native_tools.py"))
    monkeypatch.setattr(native_tools.sys, "_MEIPASS", str(tmp_path / "extract"), raising=False)
    monkeypatch.setattr(native_tools.sys, "platform", platform)
    path_binary = tmp_path / "custom tools" / expected_name
    which = Mock(return_value=str(path_binary))
    monkeypatch.setattr(native_tools.shutil, "which", which)
    assert native_tools.find_coordipose_executable() == path_binary.resolve()
    which.assert_called_once_with(expected_name)
    which.return_value = None
    assert native_tools.find_coordipose_executable() is None


def test_unsupported_platform_ignores_path_binary(monkeypatch):
    monkeypatch.setattr(native_tools.sys, "platform", "darwin")
    which = Mock(return_value="coordipose")
    monkeypatch.setattr(native_tools.shutil, "which", which)
    assert native_tools.find_coordipose_executable() is None
    which.assert_not_called()


def test_bad_native_identity_is_logged_without_mislabeling_other_pose(tmp_path, monkeypatch):
    from core import docking_engine

    ligand = tmp_path / "ligand.pdbqt"
    ligand.write_text("ROOT\nENDROOT\nTORSDOF 0\n")
    worker = docking_engine.DockingWorker(
        tmp_path / "receptor.pdbqt", None, None, [ligand], tmp_path,
        {"scoring_functions": ["coordipose", "vinardo"]},
    )
    emitted = []
    worker.result_signal.connect(emitted.extend)
    monkeypatch.setattr(worker, "_prepare_pdbqt_inputs", lambda: None)
    monkeypatch.setattr(worker, "_validate_ligand_inside_grid", lambda path: None)
    monkeypatch.setattr(worker, "_vina_cli_path", lambda: None)
    monkeypatch.setattr(docking_engine, "Vina", object())
    monkeypatch.setattr(docking_engine, "find_coordipose_executable", lambda: tmp_path / "bad engine")
    monkeypatch.setattr(worker, "_dock_single_ligand", lambda path: [{"affinity": -5.0}])
    stub_version_probe(monkeypatch, rc=1, stderr="model metadata unreadable")
    worker.run()
    assert worker.run_status == "failed" and (worker.completed_jobs, worker.failed_jobs) == (2, 1)
    assert [row["scoring_key"] for row in emitted] == ["vinardo"]
    assert "scoring_version" not in emitted[0]
    assert "model metadata unreadable" in worker.log_path.read_text(encoding="utf-8")
