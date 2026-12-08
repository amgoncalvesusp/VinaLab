"""CPU envelope for the conventional and graph-guided search stages."""

import math
import os
import subprocess
import tempfile
import time
from dataclasses import dataclass, replace

from core.combined_process import ProcessTree


POLL_SECONDS = 0.005
GUARD_SECONDS = 0.075


class BudgetExhausted(RuntimeError):
    """The search used its allocatable CPU time."""


class SearchCancelled(BudgetExhausted):
    """The user cancelled the search."""


class SearchStalled(BudgetExhausted):
    """The process exceeded the wall-time liveness limit."""


@dataclass(frozen=True)
class ProcessReceipt:
    argv: tuple[str, ...]
    cpu_seconds: float
    wall_seconds: float
    returncode: int
    status: str


class CpuBudget:
    def __init__(self, seconds, cancelled=None):
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("CPU time allowance must be positive and finite")
        self.seconds = seconds
        self._cancelled = cancelled or (lambda: False)
        self._wall_start = time.perf_counter()
        self._cpu_start = time.thread_time()
        self._extra_seconds = 0.0
        self._invocations = ()

    @property
    def invocations(self):
        return self._invocations

    @property
    def child_cpu_seconds(self):
        return sum(invocation.cpu_seconds for invocation in self.invocations)

    @property
    def cpu_seconds(self):
        return time.thread_time() - self._cpu_start + self._extra_seconds + self.child_cpu_seconds

    @property
    def remaining(self):
        return max(0.0, self.seconds - self.cpu_seconds)

    @property
    def wall_seconds(self):
        return time.perf_counter() - self._wall_start

    @property
    def elapsed_seconds(self):
        return self.wall_seconds

    def charge(self, cpu_seconds):
        if not math.isfinite(cpu_seconds) or cpu_seconds < 0:
            raise ValueError("CPU charge must be finite and nonnegative")
        self._extra_seconds += cpu_seconds

    def _wait(self, process, argv, started):
        status = None
        stopped = False
        wall_limit = max(60.0, 15.0 * self.seconds)
        while True:
            used, complete = process.sample()
            if self._cancelled():
                status = "cancelled"
            elif complete:
                status = status or ("ok" if process.returncode == 0 else "failed")
            elif status is None and used >= self.remaining - GUARD_SECONDS:
                status = "cutoff"
            elif status is None and time.perf_counter() - started >= wall_limit:
                status = "stalled"
            if complete:
                break
            if status is not None and not stopped:
                process.stop()
                stopped = True
            time.sleep(POLL_SECONDS)
        return ProcessReceipt(argv, used, time.perf_counter() - started, process.returncode, status)

    def run(self, command, *, cwd=None, env=None):
        if self._cancelled():
            raise SearchCancelled("Search cancelled before starting the process")
        if self.remaining <= GUARD_SECONDS:
            raise BudgetExhausted("Insufficient CPU allowance to start a process")
        argv = tuple(os.fsdecode(argument) for argument in command)
        started = time.perf_counter()
        with (open(os.devnull, "rb") as stdin, tempfile.TemporaryFile() as stdout,
              tempfile.TemporaryFile() as stderr):
            process = ProcessTree(argv, cwd, env, stdin, stdout, stderr)
            try:
                receipt = self._wait(process, argv, started)
            finally:
                process.close()
            stdout.seek(0)
            stderr.seek(0)
            result = subprocess.CompletedProcess(argv, receipt.returncode, stdout.read(), stderr.read())
        if self.cpu_seconds + receipt.cpu_seconds > self.seconds and receipt.status in {"ok", "failed"}:
            receipt = replace(receipt, status="cutoff")
        self._invocations += (receipt,)
        if receipt.status == "cancelled":
            raise SearchCancelled("Search cancelled while the process tree was running")
        if receipt.status == "cutoff":
            error = BudgetExhausted("Process tree reached the CPU cutoff")
        elif receipt.status == "stalled":
            error = SearchStalled("Process tree reached the wall-time liveness limit")
        else:
            return result
        error.result = result
        raise error


def d2_command(executable, receptor, ligand, output, center, size, seed):
    command = [
        str(executable), "--scoring", "coordipose-radial", "--receptor", str(receptor),
        "--ligand", str(ligand), "--out", str(output), "--cpu", "1", "--seed", str(seed),
        "--exhaustiveness", "1", "--num_modes", "9", "--energy_range", "8",
    ]
    for axis, coordinate, width in zip("xyz", center, size, strict=True):
        command.extend((f"--center_{axis}", str(coordinate), f"--size_{axis}", str(width)))
    return command


def run_d2(budget, native, case_dir, output, seed, center, size, *, env=None):
    output.parent.mkdir(parents=True, exist_ok=True)
    log = output.with_suffix(".log")
    if output.exists() or log.exists():
        raise FileExistsError(f"Conventional search output already exists: {output}")
    command = d2_command(native, case_dir / "receptor.pdbqt", case_dir / "ligand.pdbqt",
                         output, center, size, seed)
    try:
        result = budget.run(command, cwd=native.parent, env=env)
    except BudgetExhausted as error:
        output.unlink(missing_ok=True)
        interrupted = getattr(error, "result", None)
        if interrupted is not None:
            log.write_bytes(interrupted.stdout + interrupted.stderr)
        raise
    log.write_bytes(result.stdout + result.stderr)
    return result
