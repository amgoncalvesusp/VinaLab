"""Run a local PDB2PQR/PROPKA protein preparation job."""

from __future__ import annotations

import argparse
import json
import logging
from math import isfinite
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from protonation_helper.model import helper_info
from protonation_helper.workflow import protonate


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="store_true")
    parser.add_argument("--input", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--ph", type=float)
    parser.add_argument("--chain")
    parser.add_argument("--strip-hetero", action="store_true")
    parser.add_argument("--keep-residue", action="append", default=[])
    args = parser.parse_args()
    if args.version:
        print(json.dumps(helper_info()))
        return 0
    if not (args.input and args.output and args.report and args.ph is not None):
        parser.error("--input, --output, --report and --ph are required")
    if not isfinite(args.ph) or not 0 <= args.ph <= 14:
        parser.error("pH must be between 0 and 14")
    paths = (args.input, args.output, args.report)
    if len({path.resolve() for path in paths}) != 3 or any(
        other.exists() and args.input.samefile(other) for other in paths[1:]
    ):
        parser.error("Input, output and report must be different files")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    try:
        with TemporaryDirectory(prefix="vinagui-protonation-") as working:
            report = protonate(args.input, args.output, Path(working), args.ph, chain=args.chain,
                               strip_hetero=args.strip_hetero, keep_residues=args.keep_residue)
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
                               encoding="utf-8", newline="\n")
    except Exception as exc:  # Report upstream failures to the calling application.
        print(f"Protein protonation failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
