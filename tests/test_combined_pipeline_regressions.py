"""Check combined-search integrity and failure behavior through its entry points."""

import csv
import hashlib
import json
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import islice
from pathlib import Path
from subprocess import CompletedProcess
from threading import Barrier

import pytest
from rdkit import Chem

from core import combined_graph_worker, combined_search_app
from core.combined_budget import BudgetExhausted, CpuBudget, SearchCancelled, SearchStalled
from core.combined_search import APP_ROOT, BOX_SIZE, THREAD_LIMITS, load_candidates, run_search, trial_seeds
from core.combined_search_app import AppInputs, parse_fixed_score, run_from_app

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication

from tabs.combined_search_dialog import CombinedSearchDialog


CO_TERM = b"CoordiPose site index=1 metal=Co center=0,0,0 receptor_donors=3 term=radial\n"
D2_VERSION = "CoordiPose 0.1.0-d2 (AutoDock Vina v1.2.7)"
FIXED_ENERGY = b"Scoring function : coordipose-radial\nEstimated Free Energy of Binding : -7 (kcal/mol)\n"


def atom(serial, symbol, x=0.0):
    return (
        f"ATOM  {serial:5d} {symbol:>4s} UNL     1    "
        f"{x:8.3f}{0.0:8.3f}{0.0:8.3f}  1.00  0.00     0.000 {symbol}\n"
    ).encode("ascii")


def model(index=1, x=0.0):
    return (
        f"MODEL {index:8d}\n".encode("ascii")
        + b"REMARK SMILES O\nREMARK SMILES IDX 1 1\nREMARK INDEX MAP 1 1\nROOT\n"
        + atom(1, "O", x)
        + b"ENDROOT\nTORSDOF 0\nENDMDL\n"
    )


@pytest.fixture
def inputs(tmp_path):
    receptor = tmp_path / "receptor.pdbqt"
    ligand = tmp_path / "ligand.pdbqt"
    sdf = tmp_path / "ligand.sdf"
    native = tmp_path / "test D2.exe"
    receptor.write_bytes(atom(1, "Co"))
    ligand.write_bytes(b"".join(model().splitlines(keepends=True)[1:-1]))
    sdf.write_text(Chem.MolToMolBlock(Chem.MolFromSmiles("O")) + "$$$$\n", encoding="ascii")
    native.write_bytes(b"External process fixture")
    return AppInputs(receptor, ligand, sdf, native, tmp_path / "saída 🧪", 9.0, 71)


@pytest.fixture
def dialog(inputs, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(combined_search_app, "coordipose_version", lambda _native: D2_VERSION)
    widget = CombinedSearchDialog(None, "en", inputs.receptor, inputs.ligand_pdbqt, inputs.output_parent)
    widget.native.setText(str(inputs.native))
    widget.seed.setValue(inputs.seed)
    widget.cpu.setValue(inputs.cpu_seconds)
    widget.show()
    yield widget
    if widget.worker and widget.worker.isRunning():
        widget.worker.requestInterruption()
        assert widget.worker.wait(5000)
    widget.close()
    app.processEvents()


def finish_dialog(dialog):
    assert dialog.worker is not None, dialog.status.text()
    loop = QEventLoop()
    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(loop.quit)
    poll = QTimer()
    poll.timeout.connect(lambda: loop.quit() if dialog.worker is None else None)
    poll.start(5)
    watchdog.start(10000)
    loop.exec()
    poll.stop()
    watchdog.stop()
    assert dialog.worker is None, dialog.status.text()


def checkpoint(folder, seed, payload, *, cpu=0.01, modes=1, digest=None):
    cell = folder / str(seed)
    cell.mkdir()
    (cell / "pose.pdbqt").write_bytes(payload)
    (cell / "result.json").write_text(json.dumps({
        "process_cpu_seconds": cpu, "modes": modes,
        "output_sha256": hashlib.sha256(payload).hexdigest() if digest is None else digest,
    }), encoding="ascii")
    return cell


def interrupt(args, status=BudgetExhausted):
    error = status("fixture interrupted")
    error.result = CompletedProcess(args, 1, b"fixture stdout\n", b"fixture stderr\n")
    raise error


def execute(inputs, output, **overrides):
    parameters = dict(
        arm="graph", seed=inputs.seed, cpu_seconds=inputs.cpu_seconds,
        center=(0.0, 0.0, 0.0), size=BOX_SIZE, native=inputs.native,
    )
    return run_search(inputs.receptor.parent, output, **{**parameters, **overrides})


@pytest.mark.parametrize("payload", [
    pytest.param(model().replace(b"REMARK SMILES O\n", b"MODEL 2\nREMARK SMILES O\n"), id="nested-model"),
    pytest.param(model().replace(b"MODEL        1", b"MODEL\n1"), id="split-header"),
    pytest.param(model().replace(b"ENDMDL\n", b"ENDMDL trailing\n"), id="bad-footer"),
    pytest.param(model().removesuffix(b"ENDMDL\n"), id="missing-footer"),
    pytest.param(model().replace(atom(1, "O"), b""), id="no-atoms"),
    pytest.param(model() + model(index=3), id="nonsequential"),
])
def test_read_candidates_rejects_broken_model_records(tmp_path, payload):
    path = tmp_path / "poses.pdbqt"
    path.write_bytes(payload)
    with pytest.raises(ValueError, match=r"poses\.pdbqt"):
        load_candidates(path, "graph", 11)


def test_read_candidates_preserves_all_contiguous_models(tmp_path):
    path = tmp_path / "poses.pdbqt"
    first, second = model(), model(index=2, x=2.0).rstrip(b"\n")
    path.write_bytes(first + second)

    poses = load_candidates(path, "d2", 11)

    assert [pose.pose_id for pose in poses] == ["d2-11-1", "d2-11-2"]
    assert [pose.pdbqt.encode("utf-8") for pose in poses] == [first, second]


@pytest.mark.parametrize("failure, version, unit, label", [
    (False, D2_VERSION, "kcal/mol", "Estimated Free Energy of Binding"),
    (True, D2_VERSION.replace("0.1.0-d2", "0.1.1-d2"), "model units", "CoordiPose score"),
], ids=["complete-legacy-d2", "partial-ranking-current-d2"])
def test_dialog_exports_replayed_candidates_and_independent_ranking(inputs, dialog, monkeypatch, failure, version, unit, label):
    _, next_seed = islice(trial_seeds(inputs.seed), 2)
    attempts = []
    started = []

    def run(_budget, args, *, cwd, env):
        if "--out" in args:
            output = Path(args[args.index("--out") + 1])
            attempts.append(output.name)
            if output.stem == str(inputs.seed):
                output.write_bytes(model() + model(2, 2.0) + model(3, 4.0))
                return CompletedProcess(args, 0, CO_TERM, b"")
            output.write_bytes(b"incomplete pose\n")
            interrupt(args)
        if "core.combined_graph_worker" in args:
            output = Path(args[-2])
            assert all(env[variable] == "1" for variable in THREAD_LIMITS)
            (output / "context.json").write_text('{"status": "ok"}', encoding="ascii")
            checkpoint(output, inputs.seed, model())
            orphan = output / str(next_seed)
            orphan.mkdir()
            (orphan / "pose.pdbqt").write_bytes(model(x=6.0))
            interrupt(args)
        assert "--score_only" in args
        assert args[args.index("--size_x") + 1] == "40.0"
        assert args[args.index("--seed") + 1] == "701"
        scoring_input = Path(args[args.index("--ligand") + 1])
        started.append(scoring_input.stem)
        assert b"MODEL" not in scoring_input.read_bytes()
        if failure and scoring_input.stem.endswith("-2"):
            return CompletedProcess(args, 23, b"", b"fixed-score engine error\n")
        fixed_log = f"{version}\nScoring function : coordipose-radial\n{label} : -7 ({unit})\n"
        return CompletedProcess(args, 0, CO_TERM + fixed_log.encode("ascii"), b"")

    monkeypatch.setattr(combined_search_app, "coordipose_version", lambda _native: version)
    monkeypatch.setattr(CpuBudget, "run", run)
    dialog.start_button.click()
    finish_dialog(dialog)

    directory = dialog.result_directory
    assert directory is not None, dialog.status.text()
    report = json.loads((directory / "run.json").read_bytes())
    assert report["status"] == ("partial" if failure else "complete")
    assert report["ranking"]["complete"] is not failure
    assert report["ranking"]["native_score_label"] == label
    assert report["ranking"]["unit"] == unit
    assert unit in dialog.table.horizontalHeaderItem(3).text()
    assert report["generation"]["candidate_count"] == 4
    assert report["source_arms_with_poses"] == ["d2", "graph"]
    assert report["generation"]["within_cpu_budget"]
    assert [stage["quota"] for stage in report["generation"]["stages"]] == [4.0, 4.0]
    assert all(stage["cutoff"] for stage in report["generation"]["stages"])
    assert report["inputs"]["ligand.sdf"]["sha256"] == hashlib.sha256(inputs.ligand_sdf.read_bytes()).hexdigest()
    assert (directory / "inputs" / "ligand.sdf").read_bytes() == inputs.ligand_sdf.read_bytes()
    assert attempts == [f"{seed}.pdbqt" for seed in (inputs.seed, next_seed)]
    assert not (directory / "generation" / "d2" / f"{next_seed}.pdbqt").exists()
    assert (directory / "generation" / "d2" / f"{next_seed}.log").read_bytes().endswith(b"fixture stderr\n")
    assert not (directory / "run.tmp").exists()

    rows = report["poses"]
    assert len(rows) == dialog.table.rowCount() == len(started) == 3
    assert {member["source"] for row in rows if len(row["members"]) == 2 for member in row["members"]} == {"d2", "graph"}
    ranked = [row for row in rows if row["status"] == "scored"]
    assert [row["rank"] for row in ranked] == list(range(1, len(ranked) + 1))
    assert [row["scoring_input_sha256"] for row in ranked] == sorted(row["scoring_input_sha256"] for row in ranked)
    assert all(row["score"] == -7 for row in ranked)
    assert dialog.open_button.isEnabled() and dialog.start_button.isEnabled()
    assert ("Partial result." in dialog.status.text()) is failure
    assert "Executable differs from the comparison." in dialog.status.text()
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))
    dialog.open_button.click()
    assert [Path(path) for path in opened] == [directory]
    with (directory / "poses.csv").open(encoding="utf-8", newline="") as handle:
        assert [row["pose_id"] for row in csv.DictReader(handle)] == [row["pose_id"] for row in rows]
    for index, row in enumerate(rows):
        assert dialog.table.item(index, 1).text() == row["pose_id"]
        pose = (directory / row["path"]).read_bytes()
        assert pose in {model(), model(2, 2.0), model(3, 4.0)}
        assert hashlib.sha256(pose).hexdigest() == row["exported_sha256"]
    if failure:
        unscored = rows[-1]
        assert unscored["status"] == "unscored" and "rank" not in unscored
        assert "D2 exited with code 23" in dialog.table.item(len(rows) - 1, 0).toolTip()
        assert (directory / "fixed_d2" / f"{unscored['pose_id']}.log").read_bytes() == b"fixed-score engine error\n"


@pytest.mark.parametrize("overrides, message", [
    ({"arm": "absent"}, "Unknown search arm"),
    ({"seed": True}, "Seed must be an integer"),
    ({"seed": 0}, "Seed must be an integer"),
    ({"size": ()}, "box widths"),
    ({"size": (12, -1, 12)}, "box widths"),
    ({"center": (0, 0)}, "must be centered"),
    ({"center": (float("inf"), 0, 0)}, "must be centered"),
    ({"center": (0, 1, 0)}, "must be centered"),
    ({"native": None, "arm": "d2"}, "D2 executable is required"),
    ({"thresholds": ()}, "Thresholds must include"),
])
def test_invalid_search_inputs_leave_no_generation_folder(inputs, tmp_path, overrides, message):
    output = tmp_path / "generation"
    with pytest.raises(ValueError, match=message):
        execute(inputs, output, **overrides)
    assert not output.exists()


@pytest.mark.parametrize("receptor, message", [
    (atom(1, "O"), "found 0"),
    (atom(1, "Co") + atom(2, "Co"), "found 2"),
    (atom(1, "Co", float("nan")), "non-finite"),
])
def test_invalid_cobalt_receptors_stop_before_generation(inputs, tmp_path, receptor, message):
    inputs.receptor.write_bytes(receptor)
    output = tmp_path / "generation"
    with pytest.raises(ValueError, match=message):
        execute(inputs, output)
    assert not output.exists()


def test_missing_prepared_input_and_prior_cancellation_prevent_generation(inputs, tmp_path):
    output = tmp_path / "generation"
    with pytest.raises(SearchCancelled, match="before generating poses"):
        execute(inputs, output, cancelled=lambda: True)
    assert not output.exists()

    inputs.ligand_sdf.unlink()
    with pytest.raises(ValueError, match="Missing prepared search input.*ligand.sdf"):
        execute(inputs, output)
    assert not output.exists()


@pytest.mark.parametrize("exit_code, term, payload, status, reason", [
    (3, CO_TERM, model(), "failed", "D2 exit 3"),
    (0, b"unidentified term", model(), "failed", "Co term unreported"),
    (0, CO_TERM, None, "failed", "D2 exit 0"),
    (0, CO_TERM, b"", "empty", ""),
    (0, CO_TERM, None, "stalled", "fixture interrupted"),
], ids=["nonzero-exit", "missing-term", "missing-pose-file", "empty-pose-file", "stalled-process"])
def test_native_trials_keep_exit_logs_and_explicit_stage_outcomes(
    inputs, tmp_path, monkeypatch, exit_code, term, payload, status, reason,
):
    def run(_budget, args, **_kwargs):
        output = Path(args[args.index("--out") + 1])
        if output.stem != str(inputs.seed):
            interrupt(args)
        if status == "stalled":
            output.write_bytes(model())
            interrupt(args, SearchStalled)
        if payload is not None:
            output.write_bytes(payload)
        return CompletedProcess(args, exit_code, term, b"native diagnostics\n")

    monkeypatch.setattr(CpuBudget, "run", run)
    output = tmp_path / "generation"
    result = execute(inputs, output, arm="d2")

    assert not result.candidates and not result.clusters
    stage, = result.stages
    assert reason in stage.error
    assert bool(stage.error) is bool(reason)
    assert stage.trials[0].status == status
    assert stage.trials[0].pose_count == 0
    assert stage.cutoff is (status == "empty")
    diagnostics = b"fixture stderr\n" if status == "stalled" else b"native diagnostics\n"
    assert (output / "d2" / f"{inputs.seed}.log").read_bytes().endswith(diagnostics)
    if status == "stalled":
        assert not (output / "d2" / f"{inputs.seed}.pdbqt").exists()


def test_native_unexpected_mode_count_is_rejected(inputs, tmp_path, monkeypatch):
    def run(_budget, args, **_kwargs):
        output = Path(args[args.index("--out") + 1])
        output.write_bytes(b"".join(model(index) for index in range(1, 11)))
        return CompletedProcess(args, 0, CO_TERM, b"")

    monkeypatch.setattr(CpuBudget, "run", run)
    with pytest.raises(ValueError, match="more than nine modes"):
        execute(inputs, tmp_path / "generation", arm="d2")


@pytest.mark.parametrize("options, message", [
    ({"digest": "0" * 64}, "pose digest mismatch"),
    ({"modes": 2}, "pose count mismatch"),
])
def test_graph_rejects_tampered_checkpoint(inputs, tmp_path, monkeypatch, options, message):
    def run(_budget, args, **_kwargs):
        checkpoint(Path(args[-2]), inputs.seed, model(), **options)
        interrupt(args)

    monkeypatch.setattr(CpuBudget, "run", run)
    with pytest.raises(ValueError, match=message):
        execute(inputs, tmp_path / "generation")


def test_graph_does_not_admit_overquota_checkpoint(inputs, tmp_path, monkeypatch):
    def run(budget, args, **_kwargs):
        folder = Path(args[-2])
        first_seed, next_seed = islice(trial_seeds(inputs.seed), 2)
        checkpoint(folder, first_seed, b"", modes=0)
        checkpoint(folder, next_seed, model(), cpu=budget.seconds + 1)
        interrupt(args)

    monkeypatch.setattr(CpuBudget, "run", run)
    result = execute(inputs, tmp_path / "generation")

    assert not result.candidates
    assert not result.clusters
    stage, = result.stages
    assert stage.cutoff
    assert [(trial.status, trial.pose_count) for trial in stage.trials] == [("empty", 0), ("cutoff", 0)]


def test_graph_reports_budget_too_small_to_start_without_a_worker_log(inputs, tmp_path):
    output = tmp_path / "generation"
    result = execute(inputs, output, cpu_seconds=1.001)

    stage, = result.stages
    trial, = stage.trials
    assert stage.cutoff and not stage.error and not stage.invocations
    assert trial.status == "cutoff" and not result.candidates
    assert not (output / "graph" / "worker.log").exists()


def test_process_start_failure_does_not_create_an_invocation_receipt(tmp_path):
    budget = CpuBudget(1)
    with pytest.raises(FileNotFoundError):
        budget.run([tmp_path / "missing-executable.exe"])
    assert not budget.invocations


@pytest.mark.parametrize("state, status, reason", [
    (None, 13, "Graph worker exit 13"),
    ({"status": "inapplicable", "stage": "ligand_graph", "reason": "No eligible pairs"}, 0, "inapplicable (ligand_graph): No eligible pairs"),
    (None, None, "fixture interrupted"),
])
def test_graph_failure_receipts_report_process_or_input_failure(inputs, tmp_path, monkeypatch, state, status, reason):
    def run(_budget, args, **_kwargs):
        output = Path(args[-2])
        if state is not None:
            (output / "context.json").write_text(json.dumps(state), encoding="ascii")
        if status is None:
            interrupt(args, SearchStalled)
        return CompletedProcess(args, status, b"fixture stdout\n", b"fixture stderr\n")

    monkeypatch.setattr(CpuBudget, "run", run)
    output = tmp_path / "generation"
    result = execute(inputs, output)

    stage, = result.stages
    assert stage.error.startswith(reason)
    assert not stage.cutoff and not stage.trials
    assert (output / "graph" / "worker.log").read_bytes() == b"fixture stdout\nfixture stderr\n"


@pytest.mark.parametrize("log, message", [
    (CO_TERM + FIXED_ENERGY.replace(b"coordipose-radial", b"vinardo"), "did not report"),
    (CO_TERM + FIXED_ENERGY.replace(b"-7", b"NaN"), "Expected one finite"),
    (CO_TERM + FIXED_ENERGY + FIXED_ENERGY, "Expected one finite"),
], ids=["wrong-scoring-function", "nonfinite", "duplicate"])
def test_fixed_score_rejects_ambiguous_wrong_or_nonfinite_energy(log, message):
    with pytest.raises(ValueError, match=message):
        parse_fixed_score(D2_VERSION.encode("ascii") + b"\n" + log, (0.0, 0.0, 0.0))


@pytest.mark.parametrize("invalid, message", [
    ("incorrect-suffix", "existing .sdf"),
    ("missing-mapping", "Meeko SMILES"),
    ("multiple-sdf-records", "SDF with one ligand"),
])
def test_app_records_invalid_prepared_inputs_before_starting_engines(inputs, monkeypatch, invalid, message):
    monkeypatch.setattr(combined_search_app, "coordipose_version", lambda _native: D2_VERSION)
    phases = []
    if invalid == "incorrect-suffix":
        inputs = replace(inputs, ligand_sdf=inputs.ligand_pdbqt)
    elif invalid == "missing-mapping":
        inputs.ligand_pdbqt.write_bytes(atom(1, "O"))
    else:
        inputs.ligand_sdf.write_bytes(inputs.ligand_sdf.read_bytes() * 2)

    with pytest.raises(ValueError, match=message):
        run_from_app(inputs, lambda: False, phases.append)

    directory, = inputs.output_parent.iterdir()
    report = json.loads((directory / "run.json").read_bytes())
    assert report["status"] == "failed" and message in report["reason"]
    assert not phases
    assert not (directory / "generation").exists()
    assert not (directory / "poses.csv").exists()


def test_app_rejects_an_unrecognized_native_version_before_sharing_inputs(inputs, monkeypatch):
    monkeypatch.setattr(combined_search_app, "coordipose_version", lambda _native: "CoordiPose 9.9.9-d2")
    phases = []
    with pytest.raises(ValueError, match="Unsupported CoordiPose scoring-output version"):
        run_from_app(inputs, lambda: False, phases.append)
    assert not phases
    assert not inputs.output_parent.exists()


def test_packaged_app_fails_before_starting_source_checkout_search(inputs, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    with pytest.raises(RuntimeError, match="requires the VinaLab source checkout"):
        run_from_app(inputs, lambda: False, lambda _: None)
    assert not inputs.output_parent.exists()


def test_app_rejects_missing_native_binary_before_staging_inputs(inputs):
    inputs.native.unlink()
    with pytest.raises(ValueError, match="Select an existing CoordiPose D2 executable"):
        run_from_app(inputs, lambda: False, lambda _: None)
    assert not inputs.output_parent.exists()


def test_parallel_app_runs_keep_distinct_receipts_when_one_graph_worker_fails(inputs, monkeypatch):
    monkeypatch.setattr(combined_search_app, "coordipose_version", lambda _native: D2_VERSION)
    start_together = Barrier(2, timeout=5)
    seeds = (inputs.seed, inputs.seed + 1)

    def run(_budget, args, **_kwargs):
        if "--out" in args:
            output = Path(args[args.index("--out") + 1])
            if int(output.stem) not in seeds:
                interrupt(args)
            start_together.wait()
            output.write_bytes(model())
            return CompletedProcess(args, 0, CO_TERM, b"")
        if "core.combined_graph_worker" in args:
            folder = Path(args[-2])
            seed = int(args[-1])
            checkpoint(folder, seed, model(x=2.0))
            if seed == inputs.seed:
                return CompletedProcess(args, 11, b"", b"crashed after writing checkpoint")
            interrupt(args)
        return CompletedProcess(args, 0, D2_VERSION.encode("ascii") + b"\n" + CO_TERM + FIXED_ENERGY, b"")

    monkeypatch.setattr(CpuBudget, "run", run)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(run_from_app, replace(inputs, seed=seed), lambda: False, lambda _: None)
                   for seed in seeds]
        results = [run.result() for run in pending]

    directories = {directory for directory, _report in results}
    assert len(directories) == 2
    assert directories == set(inputs.output_parent.iterdir())
    for (directory, report), seed in zip(results, seeds, strict=True):
        saved = json.loads((directory / "run.json").read_bytes())
        assert saved["status"] == report["status"] == ("partial" if seed == inputs.seed else "complete")
        assert saved["seed"] == seed
        assert saved["ranking"]["complete"]
        assert saved["source_arms_with_poses"] == ["d2", "graph"]
        assert (directory / "poses.csv").is_file() and not (directory / "run.tmp").exists()
        assert {item["rank"] for item in saved["poses"]} == {1, 2}
        graph = saved["generation"]["stages"][1]
        assert ("Graph worker exit 11" in graph["error"]) is (seed == inputs.seed)


def test_dialog_recovers_after_missing_path_then_invalid_input(inputs, dialog):
    dialog.ligand_sdf.clear()
    dialog.start_button.click()
    assert dialog.worker is None
    assert "Select input files" in dialog.status.text()
    assert not inputs.output_parent.exists()

    dialog.ligand_sdf.setText(str(inputs.ligand_sdf.with_name("missing.sdf")))
    dialog.start_button.click()
    finish_dialog(dialog)

    assert dialog.start_button.isEnabled() and not dialog.open_button.isEnabled()
    assert "Run failed" in dialog.status.text() and "existing .sdf" in dialog.status.text()
    assert dialog.result_directory is None and dialog.table.rowCount() == 0
    directory, = inputs.output_parent.iterdir()
    assert json.loads((directory / "run.json").read_bytes())["status"] == "failed"


def test_closing_dialog_during_search_cancels_worker_and_retains_receipt(inputs, dialog, tmp_path, monkeypatch):
    real_run = CpuBudget.run
    ready = tmp_path / "child-started"
    committed = tmp_path / "child-completed"
    child = (
        "import sys, time\nfrom pathlib import Path\n"
        "Path(sys.argv[1]).touch()\ntime.sleep(4)\nPath(sys.argv[2]).touch()\n"
    )

    def wait_for_interruption(budget, _args, **kwargs):
        return real_run(budget, [sys.executable, "-c", child, str(ready), str(committed)], **kwargs)

    def close_when_running():
        if ready.exists():
            timer.stop()
            dialog.reject()

    monkeypatch.setattr(CpuBudget, "run", wait_for_interruption)
    timer = QTimer(dialog)
    timer.timeout.connect(close_when_running)
    timer.start(10)
    dialog.start_button.click()
    finish_dialog(dialog)

    assert dialog.status.text() == "Search cancelled."
    assert ready.exists() and not committed.exists()
    assert dialog.isVisible()
    assert dialog.start_button.isEnabled() and not dialog.cancel_button.isEnabled()
    assert dialog.result_directory is None and not dialog.open_button.isEnabled()
    directory, = inputs.output_parent.iterdir()
    assert json.loads((directory / "run.json").read_bytes()) == {"status": "cancelled"}
    assert not (directory / "poses.csv").exists()
    dialog.reject()
    assert not dialog.isVisible()


@pytest.fixture
def graph_thread_limits(monkeypatch):
    for variable in THREAD_LIMITS:
        monkeypatch.setenv(variable, "2")


@pytest.mark.parametrize("bad_sdf", [False, True], ids=["inapplicable-chemistry", "invalid-sdf"])
def test_worker_publishes_context_for_ligand_without_poses(inputs, tmp_path, graph_thread_limits, bad_sdf):
    output = tmp_path / "graph"
    output.mkdir()
    if bad_sdf:
        inputs.ligand_sdf.write_bytes(b"not an SDF\n")

    status = combined_graph_worker.main(inputs.receptor.parent, output, inputs.seed)

    report = json.loads((output / "context.json").read_bytes())
    expected = (1, "failed", "inputs") if bad_sdf else (0, "inapplicable", "ligand_graph")
    assert (status, report["status"], report["stage"]) == expected
    assert report["reason"]
    assert set(path.name for path in output.iterdir()) == {"context.json"}


@pytest.mark.parametrize("original, replacement, reason", [
    (b"REMARK SMILES O=C([O-])C(=O)[O-]", b"REMARK SMILES O=C(O)C(=O)O", "chemistry disagrees"),
    (b"REMARK SMILES O=C([O-])C(=O)[O-]", b"REMARK SMILES C", "matching Meeko SMILES"),
    (b"REMARK SMILES IDX 2 1 1 2 3 3 4 4 5 5 6 6", b"REMARK SMILES IDX 2 1 1 2 3 3 4 4 5 5", "complete INDEX MAP"),
], ids=["different-chemistry", "unmapped-smiles", "truncated-smiles-map"])
def test_worker_detects_disagreement_between_prepared_inputs(tmp_path, graph_thread_limits, original, replacement, reason):
    real_case = APP_ROOT / "coordipose/experiments/co_transfer/cases_b/8phm_oxa"
    for name in ("receptor.pdbqt", "ligand.pdbqt", "ligand.sdf"):
        shutil.copyfile(real_case / name, tmp_path / name)
    ligand = tmp_path / "ligand.pdbqt"
    payload = ligand.read_bytes()
    assert original in payload.splitlines()
    ligand.write_bytes(payload.replace(original, replacement, 1))
    output = tmp_path / "graph"
    output.mkdir()

    assert combined_graph_worker.main(tmp_path, output, 22037) == 1

    report = json.loads((output / "context.json").read_bytes())
    assert report["status"] == "failed" and report["stage"] == "inputs"
    assert reason in report["reason"]


def test_real_worker_publishes_one_complete_trial(tmp_path, monkeypatch, graph_thread_limits):
    case = APP_ROOT / "coordipose/experiments/co_transfer/cases_b/8phm_oxa"
    seed = 22037
    monkeypatch.setattr(combined_graph_worker, "trial_seeds", lambda first: iter([first]))

    assert combined_graph_worker.main(case, tmp_path, seed) == 0

    assert json.loads((tmp_path / "context.json").read_bytes())["status"] == "ok"
    cell = tmp_path / str(seed)
    receipt = json.loads((cell / "result.json").read_bytes())
    pose_path = cell / "pose.pdbqt"
    assert receipt["output_sha256"] == hashlib.sha256(pose_path.read_bytes()).hexdigest()
    assert len(load_candidates(pose_path, "graph", seed)) == receipt["modes"] > 0
    assert receipt["process_cpu_seconds"] >= receipt["cpu_seconds"] > 0
    assert not list(tmp_path.rglob("*.tmp"))
