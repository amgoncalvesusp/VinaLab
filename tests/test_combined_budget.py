import sys
import time

import pytest

from core.combined_budget import BudgetExhausted, CpuBudget, SearchCancelled, d2_command


def python_command(source):
    return [sys.executable, "-c", source]


def test_completed_child_and_wall_idle():
    budget = CpuBudget(0.5)
    child = budget.run(python_command("import time; time.sleep(0.55); print('ok')"))
    assert child.stdout.strip() == b"ok"
    assert child.returncode == 0
    assert budget.wall_seconds >= 0.55
    assert budget.cpu_seconds < 0.5
    assert budget.invocations[0].status == "ok"


def test_child_tree_is_charged_and_terminated(tmp_path):
    output = tmp_path / "escaped.txt"
    grandchild = (
        "from pathlib import Path; import time; end = time.process_time() + 1; "
        f"exec('while time.process_time() < end: pass'); Path({str(output)!r}).touch()"
    )
    child = f"import subprocess, sys; subprocess.Popen([sys.executable,'-c',{grandchild!r}]).wait()"
    budget = CpuBudget(0.45)
    with pytest.raises(BudgetExhausted):
        budget.run(python_command(child))
    assert budget.invocations[0].status == "cutoff"
    assert 0.25 <= budget.invocations[0].cpu_seconds <= 0.45
    assert budget.cpu_seconds <= budget.seconds
    time.sleep(0.75)
    assert not output.exists()


def test_cancel_and_failed_exit_are_explicit():
    cutoff = time.monotonic() + 0.15
    budget = CpuBudget(1, lambda: time.monotonic() >= cutoff)
    with pytest.raises(SearchCancelled):
        budget.run(python_command("import time; time.sleep(20)"))
    assert budget.invocations[0].status == "cancelled"
    failing = CpuBudget(1)
    result = failing.run(python_command("import sys; print('failed', file=sys.stderr); sys.exit(17)"))
    assert result.returncode == 17 and b"failed" in result.stderr
    assert failing.invocations[0].status == "failed"


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 0, -1])
def test_invalid_cpu_limit(value):
    with pytest.raises(ValueError):
        CpuBudget(value)


def test_cumulative_charge_prevents_new_invocation():
    budget = CpuBudget(1)
    budget.charge(0.98)
    with pytest.raises(BudgetExhausted):
        budget.run(python_command("raise RuntimeError('must not execute')"))
    assert budget.remaining == pytest.approx(0.02, abs=0.02)
    assert not budget.invocations


def test_d2_native_parameters_are_fixed():
    args = d2_command("native", "receptor", "ligand", "out", (1, 2, 3), (4, 5, 6), 7)
    flags = dict(zip(args[1::2], args[2::2], strict=True))
    assert flags["--scoring"] == "coordipose-radial"
    assert flags["--cpu"] == flags["--exhaustiveness"] == "1"
    assert flags["--num_modes"] == "9"
    assert flags["--energy_range"] == "8"
    assert flags["--seed"] == "7"
    assert [flags[f"--center_{axis}"] for axis in "xyz"] == ["1", "2", "3"]
    assert [flags[f"--size_{axis}"] for axis in "xyz"] == ["4", "5", "6"]
