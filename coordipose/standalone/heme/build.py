"""Build the standalone fixed-pose Fe–N scoring distribution."""

import argparse
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
def build(root, output, version):
    from coordipose.standalone.build import archive_path, write_archive

    name = archive_path(output, version).name.replace("-standalone-", "-heme-")
    here = root / "coordipose/standalone/heme"
    local = (
        "score.py",
        "README.md",
        "example/poses.pdbqt",
        "example/receptor.pdbqt",
        "example/native_energies.json",
    )
    frozen = (
        "coordipose/experiments/heme_axial/scoring/axial.py",
        "coordipose/experiments/heme_axial/scoring/profile.json",
        "coordipose/experiments/heme_axial/axial_adjust/adjust.py",
    )
    paths = {key: here / key for key in local}
    paths.update({key: root / key for key in frozen})
    paths["LICENSE"] = root / "LICENSE"
    files = {key: path.read_bytes().replace(b"\r\n", b"\n") for key, path in paths.items()}
    for folder in (
        "coordipose",
        "coordipose/experiments",
        "coordipose/experiments/heme_axial",
        "coordipose/experiments/heme_axial/scoring",
        "coordipose/experiments/heme_axial/axial_adjust",
    ):
        files[folder + "/__init__.py"] = b""
    return write_archive(output / name, files)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--version", required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    print(build(ROOT, args.output, args.version))
