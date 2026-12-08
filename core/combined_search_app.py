"""Prepare a source-checkout run and export its fixed-score results."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import platform
import re
import shutil
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from importlib.metadata import version as package_version
from pathlib import Path
from tempfile import mkdtemp

from core.combined_budget import BudgetExhausted, CpuBudget, SearchCancelled
from core.combined_search import APP_ROOT, BOX_SIZE, CASE_INPUTS, cobalt_center, native_term, run_search
from core.native_tools import coordipose_version, find_coordipose_executable, native_tool_env

RANKING_CPU_SECONDS = 120.0
RANKING_BOX_ANGSTROM = 40.0
RANKING_SEED = 701
BENCHMARK_D2_SHA256 = "fbf30e6905c21d72e519af7c2d05b50c66732fe49279785d185aae5dea9925d3"
_FIXED_SCORE_SCHEMAS = {
    "0.1.0-d2": ("Estimated Free Energy of Binding", "kcal/mol"),
    "0.1.1-d2": ("CoordiPose score", "model units"),
}


@dataclass(frozen=True)
class AppInputs:
    receptor: Path
    ligand_pdbqt: Path
    ligand_sdf: Path
    native: Path
    output_parent: Path
    cpu_seconds: float
    seed: int


def supported_source_checkout() -> bool:
    process_accounting = sys.platform == "win32" or (sys.platform == "linux" and Path("/proc/self").is_dir())
    return (process_accounting and not getattr(sys, "frozen", False)
            and (APP_ROOT / "core/combined_graph_worker.py").is_file()
            and (APP_ROOT / "coordipose/experiments/co100/validation/initial_guided/design.json").is_file())


def default_d2_executable() -> Path | None:
    if sys.platform.startswith("win"):
        frozen = APP_ROOT / "coordipose/build_dev_d2/coordipose.exe"
        if frozen.is_file():
            return frozen
    return find_coordipose_executable()


def _fixed_score_schema(native_output: str) -> tuple[str, str]:
    version = re.search(r"^CoordiPose[ \t]+(\d+\.\d+\.\d+\S*)", native_output, re.MULTILINE)
    if not version or version[1] not in _FIXED_SCORE_SCHEMAS:
        reported = version[1] if version else "unreported"
        raise ValueError(f"Unsupported CoordiPose scoring-output version: {reported}.")
    return _FIXED_SCORE_SCHEMAS[version[1]]


def parse_fixed_score(log: bytes, center: tuple[float, float, float]) -> tuple[float, str]:
    if b"outside the grid box" in log.lower():
        raise ValueError("A ligand atom is outside the fixed-score grid.")
    if not re.search(rb"^Scoring function\s*:\s*coordipose-radial\s*$", log, re.MULTILINE):
        raise ValueError("The fixed-score run did not report CoordiPose radial.")
    term = native_term(log, center)
    if term not in {"radial", "vinardo"}:
        raise ValueError(f"Unrecognized fixed-score site term: {term}.")
    label, unit = _fixed_score_schema(log.decode("utf-8", errors="replace"))
    pattern = rb"^[ \t]*" + re.escape(label.encode()) + rb"[ \t]*:[ \t]*(\S+)[ \t]+\(" + re.escape(unit.encode()) + rb"\)"
    values = re.findall(pattern, log, re.MULTILINE)
    if len(values) != 1 or not math.isfinite(float(values[0])):
        raise ValueError(f"Expected one finite '{label}' in {unit}.")
    return float(values[0]), term


def _scoring_input_sha256(pdbqt: bytes) -> str:
    """Use the same score-independent PDBQT identity as the comparison."""
    ignored = (b"MODEL", b"ENDMDL", b"REMARK CO100 FIELD:", b"REMARK VINA RESULT:",
               b"REMARK INTER:", b"REMARK INTRA:", b"REMARK UNBOUND:")
    return hashlib.sha256(b"\n".join(line for line in pdbqt.splitlines() if not line.startswith(ignored))).hexdigest()


def _write_pose_records(clusters, folder):
    folder.mkdir()
    rows = []
    for cluster in clusters:
        pose = cluster.representative
        filename = f"{pose.pose_id}.pdbqt"
        payload = pose.pdbqt.encode("utf-8")
        (folder / filename).write_bytes(payload)
        rows.append(dict(
            pose_id=pose.pose_id, source=pose.source, cluster_id=cluster.cluster_id,
            members=[dict(pose_id=item.pose_id, source=item.source) for item in cluster.members],
            diameter_A=cluster.diameter, path=f"poses/{filename}",
            exported_sha256=hashlib.sha256(payload).hexdigest(),
            scoring_input_sha256=_scoring_input_sha256(payload),
        ))
    return rows


def _score_pose(budget, native, receptor, pose, center, log_path):
    ligand = log_path.with_suffix(".pdbqt")
    content = pose.read_bytes()
    ligand.write_bytes(b"".join(line for line in content.splitlines(keepends=True)
                                if not line.startswith((b"MODEL", b"ENDMDL"))))
    command = [str(native), "--receptor", str(receptor), "--ligand", str(ligand),
               "--scoring", "coordipose-radial", "--score_only", "--cpu", "1", "--seed", str(RANKING_SEED)]
    for axis, value in zip("xyz", center, strict=True):
        command += [f"--center_{axis}", str(value), f"--size_{axis}", str(RANKING_BOX_ANGSTROM)]
    try:
        result = budget.run(command, cwd=native.parent, env=native_tool_env(native))
    except BudgetExhausted as exc:
        result = getattr(exc, "result", None)
        if result is not None:
            log_path.write_bytes(result.stdout + result.stderr)
        raise
    log = result.stdout + result.stderr
    log_path.write_bytes(log)
    if result.returncode:
        raise ValueError(f"D2 exited with code {result.returncode}. See {log_path.name}.")
    return parse_fixed_score(log, center)


def _confirm_running(cancelled):
    if cancelled():
        raise SearchCancelled("Combined search cancelled.")


def _rank_poses(rows, directory, native, receptor, center, cancelled, *, unit):
    _confirm_running(cancelled)
    logs = directory / "fixed_d2"
    logs.mkdir()
    budget = CpuBudget(RANKING_CPU_SECONDS, cancelled)
    scored, unavailable = [], []
    for index, row in enumerate(rows):
        log = logs / f"{row['pose_id']}.log"
        try:
            score, term = _score_pose(budget, native, receptor, directory / row["path"], center, log)
        except SearchCancelled:
            raise
        except BudgetExhausted as exc:
            unavailable.extend({**remaining, "status": "unscored", "reason": str(exc)} for remaining in rows[index:])
            break
        except (OSError, ValueError) as exc:
            unavailable.append({**row, "status": "unscored", "reason": str(exc)})
        else:
            scored.append({**row, "status": "scored", "score": score, "score_unit": unit, "native_term": term})
    _confirm_running(cancelled)
    scored.sort(key=lambda row: (row["score"], row["scoring_input_sha256"], row["pose_id"]))
    ranked = [{**row, "rank": rank} for rank, row in enumerate(scored, 1)] + unavailable
    return ranked, dict(
        method="CoordiPose D2 fixed coordinates", unit=unit, direction="ascending",
        tie_break=["scoring_input_sha256", "pose_id"],
        grid_A=RANKING_BOX_ANGSTROM, seed=RANKING_SEED, cpu_limit_seconds=RANKING_CPU_SECONDS,
        cpu_seconds=budget.cpu_seconds, wall_seconds=budget.wall_seconds, complete=not unavailable,
        invocations=[asdict(invocation) for invocation in budget.invocations],
    )


def _stage_inputs(inputs, directory):
    directory.mkdir()
    provided = (inputs.receptor, inputs.ligand_pdbqt, inputs.ligand_sdf)
    records = {}
    for path, name in zip(provided, CASE_INPUTS, strict=True):
        if path.suffix.casefold() != Path(name).suffix or not path.is_file():
            raise ValueError(f"Select an existing {Path(name).suffix} file for {name}.")
        snapshot = directory / name
        shutil.copyfile(path, snapshot)
        records[name] = {"source": str(path.resolve()), "sha256": hashlib.sha256(snapshot.read_bytes()).hexdigest()}
    ligand = (directory / "ligand.pdbqt").read_bytes()
    if not all(re.search(rb"^" + token, ligand, re.MULTILINE) for token in
               (b"REMARK SMILES ", b"REMARK SMILES IDX ", b"REMARK INDEX MAP ")):
        raise ValueError("Ligand PDBQT must include Meeko SMILES, SMILES IDX and INDEX MAP records.")
    if (directory / "ligand.sdf").read_bytes().count(b"$$$$") > 1:
        raise ValueError("Select an SDF with one ligand record.")
    return records


def _save_report(directory, report):
    interim = directory / "run.tmp"
    interim.write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    interim.replace(directory / "run.json")


def _write_csv(directory, rows):
    fields = ("rank", "pose_id", "source", "cluster_id", "score", "score_unit", "native_term", "status", "reason",
              "diameter_A", "path", "exported_sha256", "scoring_input_sha256")
    with (directory / "poses.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _runtime_provenance():
    modules = ("combined_search.py", "combined_graph_worker.py", "combined_budget.py",
               "combined_process.py", "pose_dedup.py", "combined_search_app.py")
    return dict(
        platform=platform.platform(), python=platform.python_version(),
        packages={name: package_version(name) for name in ("numpy", "scipy", "rdkit")},
        source_sha256={name: hashlib.sha256((APP_ROOT / "core" / name).read_bytes()).hexdigest()
                       for name in modules},
    )


def run_from_app(inputs: AppInputs, cancelled: Callable[[], bool], progress: Callable[[str], None]):
    """Share generation with the benchmark and retain independently ranked, exact poses."""
    if not supported_source_checkout():
        raise RuntimeError("Combined search requires the VinaLab source checkout and its Python environment.")
    _confirm_running(cancelled)
    native = inputs.native.resolve()
    if not native.is_file():
        raise ValueError("Select an existing CoordiPose D2 executable.")
    io_start = time.thread_time()
    version = coordipose_version(native)
    score_label, score_unit = _fixed_score_schema(version)
    binary_hash = hashlib.sha256(native.read_bytes()).hexdigest()
    inputs.output_parent.mkdir(parents=True, exist_ok=True)
    directory = Path(mkdtemp(prefix="coordipose_combined_", dir=inputs.output_parent.resolve()))
    try:
        case = directory / "inputs"
        provenance = _stage_inputs(inputs, case)
        runtime = _runtime_provenance()
        receptor = case / "receptor.pdbqt"
        center = cobalt_center(receptor)
        staging_cpu = time.thread_time() - io_start
        progress("search")
        search = run_search(case, directory / "generation", arm="combined", seed=inputs.seed,
                            cpu_seconds=inputs.cpu_seconds, center=center, size=BOX_SIZE,
                            native=native, cancelled=cancelled)
        _confirm_running(cancelled)
        export_start = time.thread_time()
        records = _write_pose_records(search.clusters, directory / "poses")
        representative_cpu = time.thread_time() - export_start
        progress("ranking")
        ranked, ranking = _rank_poses(records, directory, native, receptor, center, cancelled, unit=score_unit)
        generation = dict(cpu_limit_seconds=search.budget_seconds, cpu_seconds=search.cpu_seconds,
                          wall_seconds=search.wall_seconds, postprocess_cpu_seconds=search.postprocess_cpu_seconds,
                          within_cpu_budget=search.within_cpu_budget, candidate_count=len(search.candidates),
                          cluster_counts={str(key): len(value) for key, value in search.clusters_by_threshold.items()},
                          stages=[asdict(stage) for stage in search.stages])
        sources = sorted({pose.source for pose in search.candidates})
        report = dict(
            status=("complete" if len(sources) == 2 and search.within_cpu_budget and ranking["complete"]
                    and all(not stage.error for stage in search.stages) else "partial"),
            arm="combined", seed=inputs.seed, inputs=provenance, center_A=center, d2_grid_A=BOX_SIZE,
            executable=dict(path=str(native), version=version, sha256=binary_hash,
                            same_binary_as_benchmark=binary_hash == BENCHMARK_D2_SHA256),
            runtime=runtime,
            application_io=dict(staging_thread_cpu_seconds=staging_cpu,
                                representatives_thread_cpu_seconds=representative_cpu),
            generation=generation, source_arms_with_poses=sources,
            ranking={**ranking, "native_score_label": score_label}, poses=ranked,
        )
        _write_csv(directory, ranked)
        _confirm_running(cancelled)
        _save_report(directory, report)
    except SearchCancelled:
        _save_report(directory, dict(status="cancelled"))
        raise
    except Exception as exc:
        _save_report(directory, dict(status="failed", reason=str(exc)))
        raise
    return directory, report
