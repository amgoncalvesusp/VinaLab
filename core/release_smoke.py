"""Smoke-test the actual frozen runtime without a developer Python environment."""

import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import traceback


def run(output_directory: str, receptor_path: str | None = None, ligand_path: str | None = None) -> int:
    root = Path(output_directory).resolve()
    for source in (receptor_path, ligand_path):
        if source and Path(source).resolve().is_relative_to(root):
            if sys.stderr is not None:
                print("Smoke inputs must be outside the output directory; no files changed.", file=sys.stderr)
            return 1
    root.mkdir(parents=True, exist_ok=True)
    report = {"success": False, "frozen": bool(getattr(sys, "frozen", False))}
    log = io.StringIO()
    try:
        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            from scripts.check_runtime_dependencies import main as check_runtime
            if check_runtime() != 0:
                raise RuntimeError("Runtime dependency check failed")
            from rdkit import Chem
            from rdkit.Chem import AllChem
            from core.converter import FileConverter
            from core.file_utils import validate_ligand_pdbqt, validate_pdbqt_charges
            from core.native_tools import coordipose_version, find_coordipose_executable, find_vina_executable, native_tool_env
            from core.conversion_smoke import check_conversion_formats
            report["conversion_formats"] = check_conversion_formats(root)

            peptide = Chem.AddHs(Chem.MolFromSequence("AG"))
            AllChem.EmbedMolecule(peptide, randomSeed=42)
            receptor = root / "receptor.pdb"
            Chem.MolToPDBFile(Chem.RemoveHs(peptide), str(receptor))
            companion_dir = Path(sys.executable).resolve().parent / "tools" / "protonation"
            if report["frozen"] and companion_dir.is_dir():
                report["protonation"] = check_protonation(root)
            if receptor_path:
                receptor.write_bytes(Path(receptor_path).read_bytes())
            converted = FileConverter.auto_convert(receptor, "receptor")
            if not converted.success:
                raise RuntimeError(converted.log + converted.errors)
            assert "Meeko" in converted.log
            assert validate_pdbqt_charges(converted.output_path)
            if receptor_path is None and sys.platform.startswith(("win", "linux")):
                cobalt_source = root / "cobalt_control.pdb"
                cobalt_site = "HETATM   99 CO    CO Z 501       5.000   5.000   5.000  1.00 20.00          CO2+"
                cobalt_source.write_text(receptor.read_text().replace("\nEND\n", f"\n{cobalt_site}\nEND\n"))
                converted = FileConverter._convert_via_openbabel(
                    cobalt_source, root / "cobalt_control.pdbqt", True, "Open Babel selected for cobalt control.",
                )
                if not converted.success:
                    raise RuntimeError(converted.log + converted.errors)
                report["cobalt_control"] = True
            ligand = root / "ligand.sdf"
            molecule = Chem.AddHs(Chem.MolFromSmiles("CCO"))
            AllChem.EmbedMolecule(molecule, randomSeed=42)
            with Chem.SDWriter(str(ligand)) as writer:
                writer.write(molecule)
            if ligand_path:
                original_ligand = Path(ligand_path)
                ligand = root / ("user_ligand" + original_ligand.suffix)
                ligand.write_bytes(original_ligand.read_bytes())
            prepared = FileConverter.auto_convert(ligand, "ligand")
            if not prepared.success:
                raise RuntimeError(prepared.log + prepared.errors)
            validate_ligand_pdbqt(prepared.output_path)
            vina = find_vina_executable()
            coordinates = [atom["xyz"] for atom in FileConverter._pdbqt_atoms(prepared.output_path)]
            center = [sum(xyz[axis] for xyz in coordinates) / len(coordinates) for axis in range(3)]
            engines = {"vina": vina, "vinardo": vina}
            coordipose_ligand = prepared.output_path
            if sys.platform.startswith(("win", "linux")):
                coordipose = find_coordipose_executable()
                if coordipose is None:
                    raise RuntimeError("CoordiPose executable missing from native runtime.")
                engines["coordipose"] = coordipose
                engines["coordipose-radial"] = coordipose
                report["coordipose_version"] = coordipose_version(coordipose)
                report["coordipose_sha256"] = hashlib.sha256(coordipose.read_bytes()).hexdigest()
                if ligand_path is None:
                    molecule = Chem.AddHs(Chem.MolFromSmiles("OB(O)c1ccccc1"))
                    if AllChem.EmbedMolecule(molecule, randomSeed=17) != 0:
                        raise RuntimeError("Could not generate arylboronic acid smoke ligand.")
                    source = root / "phenylboronic.sdf"
                    with Chem.SDWriter(str(source)) as writer:
                        writer.write(molecule)
                    boron = FileConverter.auto_convert(source, "ligand")
                    if not boron.success:
                        raise RuntimeError(boron.log + boron.errors)
                    coordipose_ligand = boron.output_path
            for scoring, engine in engines.items():
                dock_ligand = coordipose_ligand if scoring.startswith("coordipose") else prepared.output_path
                output = root / f"{scoring}_out.pdbqt"
                command = [str(engine), "--receptor", str(converted.output_path),
                           "--ligand", str(dock_ligand), "--scoring", scoring,
                           "--center_x", str(center[0]), "--center_y", str(center[1]), "--center_z", str(center[2]),
                           "--size_x", "20", "--size_y", "20", "--size_z", "20",
                           "--exhaustiveness", "1", "--num_modes", "1", "--cpu", "1",
                           "--seed", "42", "--out", str(output)]
                result = subprocess.run(command, env=native_tool_env(engine), capture_output=True,
                    text=True, timeout=90, creationflags=subprocess.CREATE_NO_WINDOW if sys.platform.startswith("win") else 0)
                if result.returncode or not output.exists() or "REMARK VINA RESULT" not in output.read_text():
                    raise RuntimeError(result.stdout + result.stderr)
                if scoring.startswith("coordipose") and report.get("cobalt_control"):
                    lines = [line for line in result.stdout.splitlines() if " metal=Co " in line]
                    if not lines:
                        raise RuntimeError("Native CoordiPose did not detect the prepared cobalt site.")
                    report[scoring + "_site"] = lines[0]
                report[scoring] = output.name
                from tabs.results_dialogs import ExportWorker
                from core.complex_export import read_export_atoms, validate_export_atoms
                from core.docking_engine import extract_pose_model
                expected_pose = read_export_atoms(extract_pose_model(output, 1), "pdbqt")
                if scoring.startswith("coordipose") and ligand_path is None:
                    from core.converter_boron import validated_boron_graph
                    if validated_boron_graph(output) is None:
                        raise RuntimeError("Missing boron chemical graph in CoordiPose output.")
                    report["coordipose_ligand"] = "phenylboronic acid"
                expected_complex = read_export_atoms(converted.output_path.read_text(encoding="utf-8"), "pdbqt") + expected_pose
                exports = root / f"exports_{scoring}"
                exports.mkdir(exist_ok=True)
                row = {"_export_name": scoring, "output_file": str(output), "mode": 1,
                       "receptor_file": str(converted.output_path)}
                export_counts = {}
                for fmt in ("pdbqt", "pdb", "mol2"):
                    destination = exports / fmt
                    destination.mkdir(exist_ok=True)
                    worker = ExportWorker([row], destination, fmt, True, "en")
                    worker._export_row(row, destination, fmt)
                    complex_fmt = "mol2" if fmt == "mol2" else "pdb"
                    complex_path = destination / f"{scoring}_complex.{complex_fmt}"
                    for path, expected, export_fmt in (
                        (complex_path, expected_complex, complex_fmt),
                        (destination / f"{scoring}.{fmt}", expected_pose, fmt),
                    ):
                        text = path.read_text(encoding="utf-8")
                        validate_export_atoms(expected, text, export_fmt)
                        if path == complex_path and report.get("cobalt_control"):
                            cobalt_xyz = [atom.xyz for atom in read_export_atoms(text, export_fmt)
                                          if atom.element == "CO"]
                            if cobalt_xyz != [(5.0, 5.0, 5.0)]:
                                raise RuntimeError(f"Cobalt moved or missing from {path.name}: {cobalt_xyz}")
                        if export_fmt == "pdb":
                            from Bio.PDB import PDBParser
                            structure = PDBParser(PERMISSIVE=False).get_structure("export", io.StringIO(text))
                            if len(list(structure.get_atoms())) != len(expected):
                                raise RuntimeError("PDB parser lost atoms in exported structure")
                    export_counts[fmt] = len(read_export_atoms(complex_path.read_text(encoding="utf-8"), complex_fmt))
                report[f"{scoring}_complex_atoms"] = export_counts
            report["success"] = True
    except Exception:
        report["error"] = traceback.format_exc()
    report["log"] = log.getvalue()
    (root / "smoke.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0 if report["success"] else 1


def check_protonation(root: Path) -> dict:
    from rdkit import Chem
    from rdkit.Chem import AllChem
    from core.converter import FileConverter
    from core.protein_protonation import prepare_protein_at_ph

    source = root / "protonation_input.pdb"
    peptide = Chem.AddHs(Chem.MolFromSequence("AHDA"))
    if AllChem.EmbedMolecule(peptide, randomSeed=42) != 0:
        raise RuntimeError("Could not generate the protonation smoke peptide.")
    Chem.MolToPDBFile(Chem.RemoveHs(peptide), str(source))

    results = [
        prepare_protein_at_ph(source, root / f"protonation_ph_{ph:g}.pdb", ph=ph)
        for ph in (5.0, 8.0)
    ]
    if results[0].report["hydrogen_states"] == results[1].report["hydrogen_states"]:
        raise RuntimeError("The packaged companion produced the same hydrogen states at pH 5 and 8.")
    pdbqt_names = []
    for result in results:
        conversion = FileConverter.auto_convert(result.output_path, "receptor")
        if not conversion.success:
            raise RuntimeError(conversion.log + conversion.errors)
        pdbqt_names.append(conversion.output_path.name)
    return {
        "tools": results[0].report["tools"],
        "reports": [result.report_path.name for result in results],
        "pdbqt": pdbqt_names,
    }
