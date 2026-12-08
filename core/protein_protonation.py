"""Run the optional offline protein pH preparation and publish verified results."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from importlib.util import find_spec
import json
from math import isfinite
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory, gettempdir
from threading import Lock
import time
from typing import Callable, Collection

from protonation_helper import PDB_MARKER, PROTOCOL


TIMEOUT = 600  # seconds
PROJECT_ROOT = Path(__file__).resolve().parents[1]
_DLL_LOCK = Lock()


class ProtonationError(ValueError):
    """The requested preparation could not be verified or completed."""


class ProtonationCancelled(ProtonationError):
    """The user cancelled before the prepared structure was published."""


@dataclass(frozen=True)
class ProtonationResult:
    output_path: Path
    report_path: Path
    report: dict
    warnings: tuple[str, ...]


def _report_path(path: Path) -> Path:
    return path.with_suffix(".protonation.json")


def _digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _pdb_has_marker(path: Path) -> bool:
    marker = PDB_MARKER.encode("ascii")
    with path.open("rb") as stream:
        return any(row.startswith(marker) for row in stream)


def is_ph_prepared_pdb(path: Path) -> bool:
    """Recognize both prepared PDB copies and an adjacent preparation report."""
    path = Path(path)
    if path.suffix.lower() == ".pdb" and _report_path(path).is_file():
        return True
    try:
        return _pdb_has_marker(path)
    except OSError:
        return False


def _helper_command() -> tuple[str, ...]:
    windows = sys.platform.startswith("win")
    linux = sys.platform.startswith("linux")
    if windows or linux:
        name = "vinagui-protonation.exe" if windows else "vinagui-protonation"
        system = "windows" if windows else "linux"
        roots = (Path(getattr(sys, "_MEIPASS", PROJECT_ROOT)), Path(sys.executable).resolve().parent, PROJECT_ROOT)
        for root in roots:
            for directory in (root / "tools" / "protonation", root / "tools" / "protonation" / system):
                candidate = directory / name
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return (str(candidate),)
    if not getattr(sys, "frozen", False) and find_spec("pdb2pqr") and find_spec("propka"):
        return (sys.executable, "-m", "protonation_helper")
    raise ProtonationError("The offline PDB2PQR/PROPKA helper is unavailable in this installation.")


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle and sys.platform.startswith("linux"):
        original = env.get("LD_LIBRARY_PATH_ORIG")
        if original is None:
            env.pop("LD_LIBRARY_PATH", None)
        else:
            env["LD_LIBRARY_PATH"] = original
    elif bundle and sys.platform.startswith("win"):
        env["PATH"] = os.pathsep.join(item for item in env.get("PATH", "").split(os.pathsep)
                                       if os.path.normcase(item).find(os.path.normcase(str(bundle))) < 0)
    return env


@contextmanager
def _external_dll_search():
    if not (sys.platform.startswith("win") and getattr(sys, "_MEIPASS", None)):
        yield
        return
    # PyInstaller changes the Windows DLL search directory inherited by subprocesses.
    import ctypes

    with _DLL_LOCK:
        kernel = ctypes.windll.kernel32
        original = ctypes.create_unicode_buffer(32768)
        kernel.GetDllDirectoryW(len(original), original)
        kernel.SetDllDirectoryW(None)
        try:
            yield
        finally:
            kernel.SetDllDirectoryW(original.value or None)


def _check_cancel(cancel):
    if cancel is not None and cancel():
        raise ProtonationCancelled("Protein protonation was cancelled.")


def _terminate_process(process, windows):
    if windows:
        # Python venv launchers can have a child that owns the helper's output pipe.
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        try:
            subprocess.run([str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
        if process.poll() is None:
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.communicate()


def _invoke(arguments, working, cancel) -> None:
    command = _helper_command()
    cwd = PROJECT_ROOT if len(command) > 1 else working
    windows = sys.platform.startswith("win")
    flags = subprocess.CREATE_NO_WINDOW if windows else 0
    with _external_dll_search():
        process = subprocess.Popen([*command, *arguments], cwd=cwd, env=_child_env(),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, creationflags=flags, start_new_session=not windows)
    deadline = time.monotonic() + TIMEOUT
    try:
        while True:
            _check_cancel(cancel)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProtonationError(f"PDB2PQR/PROPKA exceeded {TIMEOUT} seconds.")
            try:
                diagnostics, _ = process.communicate(timeout=min(0.2, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            _terminate_process(process, windows)
        elif process.stdout is not None:
            process.stdout.close()
    _check_cancel(cancel)
    if process.returncode:
        lines = diagnostics[-16000:].decode("utf-8", errors="replace").strip().splitlines()
        remaining_lines = "\n".join(lines[-8:])
        raise ProtonationError(remaining_lines or f"Helper failed with exit code {process.returncode}.")


def _different(*paths):
    canonical = [path.resolve() for path in paths]
    if len(set(canonical)) != len(canonical) or any(
        left.exists() and right.exists() and left.samefile(right)
        for index, left in enumerate(paths) for right in paths[index + 1:]
    ):
        raise ProtonationError("The input, output and report must be different files.")


@contextmanager
def _output_lock(target):
    """Take an OS lock released even when a preparation process crashes."""
    windows = sys.platform.startswith("win")
    suffix = "" if windows else f"-{os.getuid()}"
    directory = Path(gettempdir()) / f"vinagui-protonation-locks{suffix}"
    directory.mkdir(mode=0o700, exist_ok=True)
    key = sha256(os.fsencode(os.path.normcase(str(target.resolve())))).hexdigest()
    with (directory / key).open("a+b") as stream:
        try:
            if windows:
                import msvcrt

                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ProtonationError(f"Could not obtain the preparation lock for {target.name}: {exc}") from exc
        yield


def _publish(staged, staged_report, target, report_path):
    """Replace a verified structure with its receipt and restore on partial failure."""
    backup = staged.parent / "previous-report.json"
    had_report = report_path.is_file()
    if had_report:
        shutil.copy2(report_path, backup)
    staged_report.replace(report_path)
    try:
        staged.replace(target)
    except OSError:
        if had_report:
            backup.replace(report_path)
        else:
            report_path.unlink(missing_ok=True)
        raise


def _read_report(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(report, dict) or report.get("protocol") != PROTOCOL:
        raise ProtonationError("The protonation report is missing or uses an unsupported version.")
    ph = report.get("ph")
    if not isinstance(ph, (int, float)) or isinstance(ph, bool) or not isfinite(ph) or not 0 <= ph <= 14:
        raise ProtonationError("The protonation report contains an invalid pH.")
    return report


def _verify_output(snapshot, staged, staged_report, ph):
    report = _read_report(staged_report)
    if (report.get("ph") != ph or report.get("input_sha256") != _digest(snapshot)
            or report.get("output_sha256") != _digest(staged) or not _pdb_has_marker(staged)
            or not report.get("hydrogen_states")):
        raise ProtonationError("The helper's PDB or report failed verification.")
    warnings = report.get("warnings")
    if not isinstance(warnings, list) or any(not isinstance(warning, str) for warning in warnings):
        raise ProtonationError("The helper's report failed verification.")
    return report


def prepare_protein_at_ph(input_path: Path, output_path: Path, *, ph: float, chain: str | None = None,
                          strip_hetero: bool = False, keep_residues: Collection[str] = (),
                          cancel: Callable[[], bool] | None = None) -> ProtonationResult:
    """Publish a prepared PDB and JSON sidecar, preserving previous outputs on failure."""
    source, target = Path(input_path).absolute(), Path(output_path).absolute()
    if not isfinite(ph) or not 0 <= ph <= 14:
        raise ProtonationError("pH must be between 0 and 14.")
    if target.suffix.lower() != ".pdb":
        raise ProtonationError("Protein protonation requires a .pdb output path.")
    if chain is not None and (len(chain) != 1 or not chain.isascii() or not chain.isprintable()):
        raise ProtonationError("Choose one valid PDB chain identifier.")
    report_path = _report_path(target)
    try:
        _different(source, target, report_path)
        _check_cancel(cancel)
        target.parent.mkdir(parents=True, exist_ok=True)
        with _output_lock(target), TemporaryDirectory(prefix=".vinalab-ph-", dir=target.parent) as directory:
            working = Path(directory)
            snapshot, staged, staged_report = (working / name for name in ("input.pdb", "output.pdb", "report.json"))
            shutil.copyfile(source, snapshot)
            args = ["--input", str(snapshot), "--output", str(staged), "--report", str(staged_report), "--ph", str(ph)]
            if chain is not None:
                args.append(f"--chain={chain}")
            if strip_hetero:
                args.append("--strip-hetero")
            args.extend(f"--keep-residue={residue.strip().upper()}" for residue in sorted(keep_residues))
            _invoke(args, working, cancel)
            report = _verify_output(snapshot, staged, staged_report, ph)
            _check_cancel(cancel)
            _publish(staged, staged_report, target, report_path)
    except (OSError, TypeError, json.JSONDecodeError) as exc:
        raise ProtonationError(str(exc)) from exc
    return ProtonationResult(target, report_path, report, tuple(report["warnings"]))


def convert_protonated_receptor(input_path: Path, output_path: Path):
    """Write an explicitly verified PDBQT and record its preparation provenance."""
    from core.conversion_io import validate_prepared_pdbqt
    from core.converter import ConversionResult
    source, target = Path(input_path).absolute(), Path(output_path).absolute()
    original_report = _report_path(source)
    report_path = target.with_suffix(".pdbqt.protonation.json")
    try:
        from core.protonation_pdbqt import write_protonation_preserving_pdbqt

        if target.suffix.lower() != ".pdbqt":
            raise ProtonationError("The receptor conversion requires a .pdbqt output path.")
        _different(source, original_report, target, report_path)
        report = _read_report(original_report)
        target.parent.mkdir(parents=True, exist_ok=True)
        with _output_lock(target), TemporaryDirectory(prefix=".vinalab-ph-", dir=target.parent) as directory:
            working = Path(directory)
            snapshot, staged, staged_report = (working / name for name in ("input.pdb", "output.pdbqt", "report.json"))
            shutil.copyfile(source, snapshot)
            if not _pdb_has_marker(snapshot) or report.get("output_sha256") != _digest(snapshot):
                raise ProtonationError("The PDB does not match its pH preparation report. Prepare it again before converting.")
            conversion = write_protonation_preserving_pdbqt(snapshot, staged, report=report)
            validate_prepared_pdbqt(staged, "receptor")
            staged_report.write_text(json.dumps({**report, "pdbqt": conversion, "pdbqt_sha256": _digest(staged)},
                                                indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
            _publish(staged, staged_report, target, report_path)
    except (OSError, ValueError, TypeError, KeyError, ImportError) as exc:
        return ConversionResult(False, target, "", str(exc))
    return ConversionResult(True, target, f"pH {report['ph']:g}; PDBQT validated. {report_path}", "")
