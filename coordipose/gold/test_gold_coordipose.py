import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

if __package__:
    from . import gold_coordipose as g
else:
    import gold_coordipose as g


def atom(serial=1, x=1.0, kind="C"):
    return f"ATOM  {serial:5d}  C   LIG A   1    {x:8.3f}{2.0:8.3f}{3.0:8.3f}  0.00  0.00     0.000 {kind}"


MOL = """@<TRIPOS>MOLECULE
test
1 0 0 0 0
SMALL
USER_CHARGES
@<TRIPOS>ATOM
1 C1 1.0000 2.0000 3.0000 C.3 1 LIG 0.0000
@<TRIPOS>BOND
"""


class GoldBridgeTest(unittest.TestCase):
    def test_cli_writes_config_and_validates_programs(self):
        with TemporaryDirectory() as folder:
            cfg = Path(folder) / "gold.conf"
            argv = ["g", "config", "--center", "1", "2", "3", "--out", str(cfg)]
            with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
                g.main()
            self.assertTrue(cfg.is_file())
            self.assertEqual(g.program(sys.executable), Path(sys.executable).resolve())
            self.assertEqual(g.run([sys.executable, "-c", "print('ok')"]).strip(), "ok")
            with self.assertRaises(ValueError):
                g.program("absent_coordipose_fixture_executable")
            with self.assertRaises(ValueError):
                g.run([sys.executable, "-c", "raise SystemExit(3)"])
            with self.assertRaises(ValueError):
                g.write_config(cfg, (1.0, 2.0, 3.0), 0)

    def test_invalid_or_incomplete_inputs_are_rejected(self):
        with TemporaryDirectory() as folder:
            mol = Path(folder) / "pose.mol2"
            for bad in (
                MOL.replace("1 0 0 0 0", "2 0 0 0 0"),
                MOL.replace("C.3", "Ru"),
                MOL.replace("1.0000", "nan"),
                MOL.replace("1 C1 1.0000", "1"),
                MOL.replace("@<TRIPOS>MOLECULE", "@<TRIPOS>OTHER"),
            ):
                mol.write_text(bad)
                with self.assertRaises(ValueError):
                    g.mol2_atoms(mol)

    def test_pose_geometry_checked_by_atom_id(self):
        with TemporaryDirectory() as folder:
            mol = Path(folder) / "pose.mol2"
            mol.write_text(MOL)
            coords, graph = g.mol2_atoms(mol)
            tags = g.pdbqt_check([atom(), "TORSDOF 0"], coords, (1, 2, 3), 12)
            self.assertTrue(tags)
            for line in (atom(x=1.02), atom(kind="NA"), atom(serial=9)):
                with self.assertRaises(ValueError):
                    g.pdbqt_check([line, "TORSDOF 0"], coords, (1, 2, 3), 12)
            with self.assertRaises(ValueError):
                g.pdbqt_check([atom(), "TORSDOF 0"], coords, (12, 2, 3), 12)
            mol.write_text(MOL + MOL)
            with self.assertRaises(ValueError):
                g.mol2_atoms(mol)

    def test_native_total_only(self):
        self.assertEqual(g.native_score("CoordiPose score : -2.500 (model units) [=(1)]"), -2.5)
        for text in (
            "Affinity: -3.22",
            "CoordiPose score : nan (model units)",
            "CoordiPose score : -2 (model units)\nCoordiPose score : -3 (model units)",
        ):
            with self.assertRaises(ValueError):
                g.native_score(text)
        self.assertIsNone(g.reported_goldscore("No GoldScore"))
        self.assertEqual(g.reported_goldscore("> <Gold.Goldscore.Fitness>\n30"), 30)
        with self.assertRaises(ValueError):
            g.reported_goldscore("> <Gold.Goldscore.Fitness>\nnan")

    def test_virtual_gold_lone_pair_removed_and_real_ids_retained(self):
        raw = (
            MOL.replace("1 0 0 0 0", "2 1 0 0 0")
            .replace("1 C1 ", "5 C1 ")
            .replace("@<TRIPOS>BOND", "8 LP 1.1 2 3 LP\n@<TRIPOS>BOND\n1 5 8 1")
        )
        with TemporaryDirectory() as path:
            src, clean = Path(path) / "p.mol2", Path(path) / "physical.mol2"
            src.write_text(raw)
            mapped, identity = g.mol2_atoms(src, clean)
            self.assertEqual(mapped, {1: ("C", (1.0, 2.0, 3.0))})
            self.assertEqual(identity, ([(5, "C1", "C.3")], []))
            self.assertNotIn(" LP", clean.read_text())

    def test_batch_writes_atomic_ranking_and_keeps_coordinates(self):
        with TemporaryDirectory() as path:
            base = Path(path)
            rec = base / "rec.pdbqt"
            rec.write_text(atom())
            a = SimpleNamespace(
                output=base / "ranks",
                solutions=base,
                receptor=rec,
                engine=str(rec),
                obabel=str(rec),
                center=(1.0, 2.0, 3.0),
                size=20,
                mode="coordipose",
            )
            for name, val in (("a", 8), ("b", 4)):
                (base / f"gold_soln_{name}.mol2").write_text(
                    MOL + f"@<TRIPOS>COMMENT\n> <Gold.Goldscore.Fitness>\n{val}\n"
                )

            def simulated(cmd):
                if "-imol2" in cmd:
                    Path(cmd[cmd.index("-O") + 1]).write_text(atom() + "\nTORSDOF 0\n")
                    return "1 molecule converted"
                if "--version" in cmd:
                    return "CoordiPose 0.1.1-d2"
                if "-V" in cmd:
                    return "Open Babel"
                self.assertIn("--score_only", cmd)
                return "CoordiPose score : -2.0 (model units)"

            with (
                patch.object(g, "program", side_effect=Path),
                patch.object(g, "run", side_effect=simulated),
            ):
                g.rescore(a)
                with self.assertRaises(FileExistsError):
                    g.rescore(a)
                scores = (a.output / "ranking.csv").read_text()
                self.assertIn("1,gold_soln_a.mol2,1,-2.0,8.0", scores)
                self.assertEqual((a.output / "poses.pdbqt").read_text().count("ENDMDL"), 2)
                a.output = base / "failed"
                (base / "gold_soln_b.mol2").write_text(MOL.replace(" C.3 ", " N.3 "))
                with self.assertRaises(ValueError):
                    g.rescore(a)
                self.assertFalse(a.output.exists())

    def test_configuration_is_real_gold_syntax_and_does_not_overwrite(self):
        with TemporaryDirectory() as folder:
            out = Path(folder) / "gold.conf"
            with redirect_stdout(io.StringIO()):
                g.write_config(out, (1.0, 2.0, 3.0), 2)
            self.assertIn("origin = 1 2 3", out.read_text())
            self.assertIn("gold_fitfunc_path = goldscore", out.read_text())
            self.assertIn("ligand_data_file ligand.mol2 2", out.read_text())
            with self.assertRaises(FileExistsError):
                g.write_config(out, (1.0, 2.0, 3.0), 2)
