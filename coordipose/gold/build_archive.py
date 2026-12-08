"""Package the explicitly redistributable GOLD bridge files from this checkout."""

import argparse
import hashlib
import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parent
FILES = (
    "LICENSE",
    "README.md",
    "__init__.py",
    "build_archive.py",
    "gold.conf.template",
    "gold_coordipose.py",
    "test_gold_coordipose.py",
    "test_gold_native.py",
    "verification.json",
    "example_9H1D/gold.conf",
    "example_9H1D/ligand.mol2",
    "example_9H1D/protein.pdb",
    "example_9H1D/receptor.pdbqt",
)


def build(dest, version):
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Expected a numeric x.y.z release version")
    prefix = f"CoordiPose-GOLD-{version}"
    dest.mkdir(parents=True, exist_ok=True)
    archive = dest / (prefix + ".zip")
    with ZipFile(archive, "x", compression=ZIP_DEFLATED) as handle:
        for name in sorted(FILES):
            entry = ZipInfo(prefix + "/" + name)
            entry.compress_type = ZIP_DEFLATED
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            handle.writestr(entry, (ROOT / name).read_bytes(), compresslevel=9)
    with ZipFile(archive) as handle:
        if handle.testzip() or any(
            handle.read(prefix + "/" + name) != (ROOT / name).read_bytes() for name in FILES
        ):
            raise ValueError("Archive verification failed")
    print(hashlib.sha256(archive.read_bytes()).hexdigest(), archive.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--dest", type=Path, required=True)
    args = parser.parse_args()
    build(args.dest, args.version)
