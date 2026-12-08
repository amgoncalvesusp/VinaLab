"""Shared, reference-free search for the Co(II) O,O benchmark and prototype."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from core.combined_budget import (
    BudgetExhausted, CpuBudget, ProcessReceipt, SearchCancelled, SearchStalled, run_d2,
)
from core.native_tools import native_tool_env

if TYPE_CHECKING:
    from core.pose_dedup import PoseCandidate, PoseCluster

Arm = Literal["d2", "graph", "combined"]
Axis3 = tuple[float, float, float]
APP_ROOT = Path(__file__).resolve().parents[1]
CASE_INPUTS = ("receptor.pdbqt", "ligand.pdbqt", "ligand.sdf")
POSTPROCESS_CPU_SECONDS = 1.0
BOX_SIZE = (24.0, 24.0, 24.0)
DEFAULT_SEED = 22037
PRIMARY_THRESHOLD = 0.50
BENCHMARK_THRESHOLDS = (0.25, PRIMARY_THRESHOLD, 1.00)
THREAD_LIMITS = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "BLIS_NUM_THREADS")
MAX_SEED = 2147483647
_MODEL_RECORD = re.compile(r"MODEL[ \t]+([1-9][0-9]*)")


@dataclass(frozen=True)
class Trial:
    seed: int
    pose_count: int
    status: str
    path: str
    reason: str = ""
    native_term: str = ""


@dataclass(frozen=True)
class Stage:
    source: str
    quota: float
    cpu_seconds: float
    wall_seconds: float
    trials: tuple[Trial, ...]
    invocations: tuple[ProcessReceipt, ...]
    cutoff: bool
    error: str = ""


@dataclass(frozen=True)
class SearchResult:
    arm: Arm
    seed: int
    budget_seconds: float
    cpu_seconds: float
    wall_seconds: float
    postprocess_cpu_seconds: float
    candidates: tuple[PoseCandidate, ...]
    clusters_by_threshold: dict[float, tuple[PoseCluster, ...]]
    stages: tuple[Stage, ...]

    @property
    def clusters(self) -> tuple[PoseCluster, ...]:
        return self.clusters_by_threshold[PRIMARY_THRESHOLD]

    @property
    def within_cpu_budget(self) -> bool:
        return (self.cpu_seconds <= self.budget_seconds
                and self.postprocess_cpu_seconds <= POSTPROCESS_CPU_SECONDS
                and all(stage.cpu_seconds <= stage.quota for stage in self.stages))


def allocate_quota(arm: Arm, seconds: float) -> dict[str, float]:
    if not math.isfinite(seconds) or seconds <= POSTPROCESS_CPU_SECONDS:
        raise ValueError("CPU budget must exceed the 1 second reserved for deduplication.")
    available = seconds - POSTPROCESS_CPU_SECONDS
    if arm == "combined":
        return {"d2": available / 2, "graph": available / 2}
    if arm in {"d2", "graph"}:
        return {arm: available}
    raise ValueError(f"Unknown search arm: {arm}")


def trial_seeds(seed: int) -> Iterator[int]:
    """Use the same seed stream for a source alone and in the combined search."""
    if type(seed) is not int or not 1 <= seed <= MAX_SEED:
        raise ValueError(f"Seed must be an integer from 1 to {MAX_SEED}.")
    for index in range(MAX_SEED):
        yield 1 + ((seed - 1 + 104729 * index) % MAX_SEED)


def cobalt_center(receptor: Path) -> Axis3:
    """Read the single Co site center from a prepared rigid receptor."""
    cobalt = []
    for line in receptor.read_text(encoding="utf-8").splitlines():
        if not line.startswith(("ATOM  ", "HETATM")) or line[77:].strip().casefold() != "co":
            continue
        xyz = (float(line[30:38]), float(line[38:46]), float(line[46:54]))
        if not all(math.isfinite(value) for value in xyz):
            raise ValueError("The receptor has non-finite Co coordinates.")
        cobalt.append(xyz)
    if len(cobalt) != 1:
        raise ValueError(f"Expected one Co site in the receptor PDBQT, found {len(cobalt)}.")
    return cobalt[0]


def native_term(log: bytes, center: Axis3) -> str:
    for location, term in re.findall(
        rb"CoordiPose site index=\d+ metal=Co center=([^\s]+) receptor_donors=\d+ term=(\w+)", log
    ):
        xyz = tuple(map(float, location.split(b",")))
        if len(xyz) == 3 and math.dist(xyz, center) < 0.1:
            return term.decode("ascii")
    return "unreported"


def load_candidates(path: Path, source: str, seed: int) -> tuple[PoseCandidate, ...]:
    from core.pose_dedup import PoseCandidate

    payload = path.read_text(encoding="utf-8")
    if not payload.strip():
        return ()
    poses, model = [], None
    for line in payload.splitlines(keepends=True):
        marker = line.rstrip(" \t\n")
        mode = len(poses) + 1
        if model is None:
            header = _MODEL_RECORD.fullmatch(marker)
            if not header or header[1] != str(mode):
                raise ValueError(f"Invalid MODEL {mode} header in {path.name}.")
            model = [line]
        elif marker == "ENDMDL":
            if not any(record.startswith(("ATOM  ", "HETATM")) for record in model):
                raise ValueError(f"MODEL {mode} has no atoms in {path.name}.")
            poses.append(PoseCandidate(f"{source}-{seed}-{mode}", "".join((*model, line)), source))
            model = None
        elif marker.lstrip(" \t").startswith(("MODEL", "ENDMDL")):
            raise ValueError(f"Nested MODEL or malformed ENDMDL in {path.name}.")
        else:
            model.append(line)
    if model is not None:
        raise ValueError(f"Missing ENDMDL for MODEL {len(poses) + 1} in {path.name}.")
    return tuple(poses)


def _native_stage(case_dir, folder, budget, native, seed, center, size):
    candidates, trials = [], []
    cutoff, error = False, ""
    env = native_tool_env(native)
    for trial_seed in trial_seeds(seed):
        output = folder / f"{trial_seed}.pdbqt"
        try:
            proc = run_d2(budget, native, case_dir, output, trial_seed, center, size, env=env)
        except SearchCancelled:
            raise
        except SearchStalled as exc:
            error = str(exc)
            trials.append(Trial(trial_seed, 0, "stalled", output.name, error))
            break
        except BudgetExhausted:
            cutoff = True
            trials.append(Trial(trial_seed, 0, "cutoff", output.name))
            break
        log = proc.stdout + proc.stderr
        term = native_term(log, center)
        if proc.returncode or not output.is_file() or term not in {"radial", "vinardo"}:
            error = f"D2 exit {proc.returncode}, active Co term {term}. See {output.with_suffix('.log').name}."
            trials.append(Trial(trial_seed, 0, "failed", output.name, error, term))
            break
        poses = load_candidates(output, "d2", trial_seed)
        if len(poses) > 9:
            raise ValueError("D2 returned more than nine modes.")
        candidates.extend(poses)
        trials.append(Trial(trial_seed, len(poses), "ok" if poses else "empty", output.name, native_term=term))
    return tuple(candidates), tuple(trials), cutoff, error


def _graph_stage(case_dir, folder, budget, seed):
    command = [sys.executable, "-m", "core.combined_graph_worker", str(case_dir), str(folder), str(seed)]
    env = {**os.environ, **dict.fromkeys(THREAD_LIMITS, "1")}
    cutoff, error = False, ""
    max_child_cpu = budget.remaining
    try:
        proc = budget.run(command, cwd=APP_ROOT, env=env)
    except SearchCancelled:
        raise
    except SearchStalled as exc:
        error = str(exc)
        proc = getattr(exc, "result", None)
    except BudgetExhausted as exc:
        cutoff = True
        proc = getattr(exc, "result", None)
    else:
        if proc.returncode:
            error = f"Graph worker exit {proc.returncode}. See graph/worker.log."
    if proc is not None:
        (folder / "worker.log").write_bytes(proc.stdout + proc.stderr)

    context = folder / "context.json"
    if context.is_file():
        state = json.loads(context.read_bytes())
        if state["status"] != "ok":
            error = f"{state['status']} ({state['stage']}): {state['reason']}"
    candidates, trials = [], []
    for trial_seed in trial_seeds(seed):
        directory = folder / str(trial_seed)
        receipt = directory / "result.json"
        if not receipt.is_file():
            if cutoff:
                trials.append(Trial(trial_seed, 0, "cutoff", str(directory.name)))
            break
        report = json.loads(receipt.read_bytes())
        output = directory / "pose.pdbqt"
        if report["process_cpu_seconds"] > max_child_cpu:
            trials.append(Trial(trial_seed, 0, "cutoff", str(directory.name)))
            break
        if hashlib.sha256(output.read_bytes()).hexdigest() != report["output_sha256"]:
            raise ValueError(f"Graph search pose digest mismatch for seed {trial_seed}.")
        poses = load_candidates(output, "graph", trial_seed)
        if len(poses) != report["modes"]:
            raise ValueError(f"Graph search pose count mismatch for seed {trial_seed}.")
        candidates.extend(poses)
        trials.append(Trial(trial_seed, len(poses), "ok" if poses else "empty", str(directory.name)))
    return tuple(candidates), tuple(trials), cutoff, error


def run_search(
    case_dir: Path, output_dir: Path, *, arm: Arm, seed: int, cpu_seconds: float,
    center: Axis3, size: Axis3, native: Path | None, cancelled: Callable[[], bool] | None = None,
    thresholds: tuple[float, ...] = BENCHMARK_THRESHOLDS,
) -> SearchResult:
    """Run selected arms within separate CPU allocations, then deduplicate the retained poses."""
    from core.pose_dedup import cluster_poses

    started = time.perf_counter()
    setup_start = time.thread_time()
    quotas = allocate_quota(arm, cpu_seconds)
    next(trial_seeds(seed))
    if len(size) != 3 or not all(math.isfinite(v) and v > 0 for v in size):
        raise ValueError("Search box widths must be three positive, finite numbers.")
    case_dir, output_dir = case_dir.resolve(), output_dir.resolve()
    for name in CASE_INPUTS:
        if not (case_dir / name).is_file():
            raise ValueError(f"Missing prepared search input: {case_dir / name}")
    if len(center) != 3 or not all(map(math.isfinite, center)) or math.dist(cobalt_center(case_dir / CASE_INPUTS[0]), center) >= 0.1:
        raise ValueError("The search box must be centered on the single Co atom in the receptor.")
    if "d2" in quotas and (native is None or not native.is_file()):
        raise ValueError("A native CoordiPose D2 executable is required for this search.")
    if PRIMARY_THRESHOLD not in thresholds:
        raise ValueError("Thresholds must include the primary 0.50 Å cut.")
    if cancelled and cancelled():
        raise SearchCancelled("Search cancelled before generating poses")
    output_dir.mkdir(parents=True, exist_ok=False)
    setup_cpu = time.thread_time() - setup_start
    stages, candidates = [], []
    for source, quota in quotas.items():
        budget = CpuBudget(quota, cancelled)
        folder = output_dir / source
        folder.mkdir()
        if source == "d2":
            poses, trials, cutoff, error = _native_stage(case_dir, folder, budget, native.resolve(), seed, center, size)
        else:
            poses, trials, cutoff, error = _graph_stage(case_dir, folder, budget, seed)
        candidates.extend(poses)
        stages.append(Stage(source, quota, budget.cpu_seconds, budget.wall_seconds,
                            trials, budget.invocations, cutoff, error))

    post_begin = time.thread_time()
    if cancelled and cancelled():
        raise SearchCancelled("Search cancelled before deduplication")
    clusters = cluster_poses(candidates, thresholds=thresholds) if candidates else {t: () for t in thresholds}
    post_cpu = setup_cpu + time.thread_time() - post_begin
    return SearchResult(arm, seed, cpu_seconds, sum(stage.cpu_seconds for stage in stages) + post_cpu,
                        time.perf_counter() - started, post_cpu, tuple(candidates), clusters, tuple(stages))
