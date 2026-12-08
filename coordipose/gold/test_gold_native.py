"""Optional end-to-end test. Requires the user's licensed GOLD installation."""

import csv
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from .gold_coordipose import native_score
else:
    from gold_coordipose import native_score


HERE = Path(__file__).resolve().parent


class LicensedGoldTest(unittest.TestCase):
    @unittest.skipUnless(
        os.environ.get("CCDC_GOLD_EXE") and os.environ.get("COORDIPOSE_EXE"),
        "Set CCDC_GOLD_EXE and COORDIPOSE_EXE to run the licensed docking test",
    )
    def test_gold_generation_and_native_score_agreement(self):
        engine = Path(os.environ["COORDIPOSE_EXE"]).resolve(strict=True)
        gold = Path(os.environ["CCDC_GOLD_EXE"]).resolve(strict=True)
        with TemporaryDirectory() as temp:
            work = Path(temp) / "example"
            shutil.copytree(HERE / "example_9H1D", work)
            subprocess.run(
                [str(gold), "gold.conf"], cwd=work, check=True, timeout=400, capture_output=True
            )
            box = ["-15.737", "-4.404", "19.717"]
            subprocess.run(
                [
                    sys.executable,
                    str(HERE / "gold_coordipose.py"),
                    "rescore",
                    "--engine",
                    str(engine),
                    "--center",
                    *box,
                    "--size",
                    "34",
                    "--solutions",
                    "output",
                    "--receptor",
                    "receptor.pdbqt",
                    "--output",
                    "ranked",
                ],
                cwd=work,
                check=True,
                timeout=240,
            )
            with (work / "ranked/ranking.csv").open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 3)
            self.assertEqual(sorted(int(r["model"]) for r in rows), [1, 2, 3])
            scores = [float(r["coordipose_d2_model_units"]) for r in rows]
            self.assertEqual(scores, sorted(scores))
            for row in rows:
                fixed = work / "ranked" / Path(row["gold_solution"]).with_suffix(".pdbqt")
                direct = subprocess.run(
                    [
                        str(engine),
                        "--score_only",
                        "--cpu",
                        "1",
                        "--receptor",
                        "receptor.pdbqt",
                        "--ligand",
                        str(fixed),
                        "--scoring",
                        "coordipose",
                        "--center_x",
                        box[0],
                        "--center_y",
                        box[1],
                        "--center_z",
                        box[2],
                        "--size_x",
                        "34",
                        "--size_y",
                        "34",
                        "--size_z",
                        "34",
                    ],
                    cwd=work,
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                self.assertEqual(
                    native_score(direct.stdout), float(row["coordipose_d2_model_units"])
                )
