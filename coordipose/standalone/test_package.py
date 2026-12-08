"""Contract for the independent release archive."""
import hashlib
import stat
import zipfile
from pathlib import Path

import pytest

from .build import archive_path, build, verified_bytes


ROOT = Path(__file__).resolve().parents[2]


def test_archive_reproduces_and_verifies_all_files(tmp_path):
    first = build(ROOT, tmp_path / "first", "1.2.0")
    second = build(ROOT, tmp_path / "second", "1.2.0")
    assert first.name == "CoordiPose-standalone-1.2.0.zip"
    assert first.read_bytes() == second.read_bytes()
    prefix = first.stem + "/"
    with zipfile.ZipFile(first) as archive:
        assert archive.testzip() is None
        names = set(archive.namelist())
        manifest = archive.read(prefix + "SHA256SUMS.txt").decode().splitlines()
        listed = {}
        for line in manifest:
            digest, path = line.split("  ", 1)
            assert digest == hashlib.sha256(archive.read(prefix + path)).hexdigest()
            listed[prefix + path] = digest
        assert set(listed) == names - {prefix + "SHA256SUMS.txt"}
        for path in ("windows/coordipose.exe", "windows/boost_thread.dll", "linux/coordipose",
                     "linux/LICENSE-Vina.txt", "windows/LICENSE-Boost.txt", "LICENSE",
                     "example/site.pdbqt", "example/probe.pdbqt", "example/box.txt",
                     "coordipose/native/CMakeLists.txt", "coordipose/native/vina-1.2.7.patch"):
            assert prefix + path in names
        assert archive.getinfo(prefix + "linux/coordipose").external_attr >> 16 & stat.S_IXUSR
        assert not any("__pycache__" in name or "goldscore" in name.lower() for name in names)


def test_pinned_runtime_rejects_mismatch(tmp_path):
    path = tmp_path / "coordipose.exe"
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA-256"):
        verified_bytes(path, "0" * 64)


@pytest.mark.parametrize("version", ["../1.2.0", "v1.2.0", "1.2"])
def test_filename_accepts_release_number_only(tmp_path, version):
    with pytest.raises(ValueError):
        archive_path(tmp_path, version)
