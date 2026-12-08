"""Build the independent CoordiPose binary and source-kit ZIP from a Light checkout."""
import argparse
import hashlib
import json
import re
import tempfile
import zipfile
from pathlib import Path


NATIVE_FILES = (
    "README.md", "CMakeLists.txt", "cli_test.py", "potential_test.cpp",
    "coordination.hpp", "vina_field.hpp", "vina-1.2.7.patch", "LICENSE-Boost.txt",
    "phenyl_pinacol_boronate.pdbqt", "artifact_provenance.json",
)
EXTRAS = (
    "README.md", "example/site.pdbqt", "example/probe.pdbqt", "example/box.txt",
    "licenses/glibc-copyright.txt", "licenses/GCC-copyright.txt",
    "licenses/LGPL-2.1.txt", "licenses/GPL-3.txt",
)


def archive_path(output, version):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Expected a numeric major.minor.patch release version.")
    return output / f"CoordiPose-standalone-{version}.zip"


def verified_bytes(path, expected):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() == expected:
        return data
    if path.suffix in {".txt", ".hpp", ".patch"}:
        lf = data.replace(b"\r\n", b"\n")
        for restored in (lf, lf.replace(b"\n", b"\r\n")):
            if hashlib.sha256(restored).hexdigest() == expected:
                return restored
    raise ValueError(f"SHA-256 mismatch for {path}")


def release_files(root):
    native = root / "coordipose" / "native"
    provenance = json.loads((native / "artifact_provenance.json").read_text(encoding="utf-8"))
    package = root / "coordipose" / "standalone"
    files = {name: (package / name).read_bytes().replace(b"\r\n", b"\n") for name in EXTRAS}
    files["LICENSE"] = (root / "LICENSE").read_bytes().replace(b"\r\n", b"\n")
    for name in NATIVE_FILES:
        path = native / name
        expected = provenance["source_sha256"].get(name)
        data = verified_bytes(path, expected) if expected else path.read_bytes().replace(b"\r\n", b"\n")
        files[f"coordipose/native/{name}"] = data
    for platform in ("windows", "linux"):
        hashes = provenance["platforms"][platform]["distribution_sha256"]
        for name, expected in hashes.items():
            if Path(name).name != name or "/" in name or "\\" in name:
                raise ValueError(f"Invalid runtime entry in provenance: {name}")
            path = root / "tools" / "coordipose" / platform / name
            files[f"{platform}/{name}"] = verified_bytes(path, expected)
    return files


def build(root, output, version):
    archive = archive_path(output, version)
    files = release_files(root)
    return write_archive(archive, files)


def write_archive(archive, files):
    output = archive.parent
    manifest = [f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(files.items())]
    files = {**files, "SHA256SUMS.txt": "".join(manifest).encode("utf-8")}
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as stage:
        candidate = Path(stage) / archive.name
        with zipfile.ZipFile(candidate, "w") as bundle:
            for name, data in sorted(files.items()):
                info = zipfile.ZipInfo(f"{archive.stem}/{name}", date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = (0o100755 if name == "linux/coordipose" else 0o100644) << 16
                bundle.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        if archive.exists() and archive.read_bytes() != candidate.read_bytes():
            raise FileExistsError(f"Different archive already present: {archive}")
        if not archive.exists():
            candidate.replace(archive)
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(build(Path(__file__).resolve().parents[2], args.output, args.version))
