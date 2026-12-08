"""Dock with licensed GOLD, rank GOLD MOL2 solutions with native CoordiPose D2."""

import argparse
import csv
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


AD = {
    "A": "C",
    "NA": "N",
    "NS": "N",
    "OA": "O",
    "OS": "O",
    "SA": "S",
    "HD": "H",
    "HS": "H",
    **{x: x for x in ("C", "N", "O", "S", "P", "F", "Cl", "Br", "I", "H")},
}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def program(name):
    path = shutil.which(str(name))
    if not path:
        raise ValueError(f"Executable not found: {name}")
    return Path(path).resolve()


def run(args):
    result = subprocess.run(
        [str(a) for a in args], capture_output=True, timeout=180, encoding="utf-8", errors="replace"
    )
    if result.returncode:
        raise ValueError(
            f"{Path(args[0]).name} exited {result.returncode}: "
            f"{(result.stdout + result.stderr)[-2000:]}"
        )
    return result.stdout + result.stderr


def write_config(path, center, runs):
    if not 1 <= runs <= 10000 or not all(math.isfinite(v) for v in center):
        raise ValueError("Invalid site center or number of GA runs")
    template = Path(__file__).with_name("gold.conf.template").read_text(encoding="ascii")
    with path.open("x", encoding="ascii") as out:
        out.write(template.format(center=" ".join(f"{n:g}" for n in center), runs=runs))
    print(path)


def mol2_atoms(path, clean_path=None):
    sections = {}
    current = ""
    for line in path.read_text(encoding="utf-8-sig", errors="strict").splitlines():
        line = line.strip()
        if line.startswith("@<TRIPOS>"):
            current = line[9:]
            if current in ("MOLECULE", "ATOM", "BOND") and current in sections:
                raise ValueError(f"{path.name}: expected one molecule per file")
            sections.setdefault(current, [])
        elif line and current:
            sections[current].append(line.split())
    atoms, identity = {}, []
    counts = sections.get("MOLECULE", [])
    if len(counts) < 2 or len(counts[1]) < 2:
        raise ValueError(f"{path.name}: missing MOL2 molecule header")
    all_ids, virtual, clean_atoms, clean_bonds = set(), set(), [], []
    for row in sections.get("ATOM", []):
        if len(row) < 6:
            raise ValueError(f"{path.name}: malformed atom record")
        idx, kind = int(row[0]), row[5]
        el = kind.split(".")[0]
        if idx in all_ids or (el not in set(AD.values()) and kind != "LP"):
            raise ValueError(f"{path.name}: duplicate ID or unsupported atom type {kind}")
        all_ids.add(idx)
        if kind == "LP":
            virtual.add(idx)
            continue
        xyz = tuple(map(float, row[2:5]))
        if not all(map(math.isfinite, xyz)):
            raise ValueError("Non-finite MOL2 coordinate")
        atoms[idx] = (el, xyz)
        identity.append((idx, row[1], kind))
        clean_atoms.append(row)
    bonds = []
    for row in sections.get("BOND", []):
        if len(row) < 4:
            raise ValueError(f"{path.name}: malformed bond record")
        a, b = sorted(map(int, row[1:3]))
        if a not in all_ids or b not in all_ids or a == b:
            raise ValueError(f"{path.name}: invalid bond")
        if a in virtual or b in virtual:
            continue
        bonds.append((a, b, row[3]))
        clean_bonds.append(row)
    if (
        not atoms
        or len(all_ids) != int(counts[1][0])
        or len(sections.get("BOND", [])) != int(counts[1][1])
    ):
        raise ValueError(f"{path.name}: incomplete molecule")
    # Open Babel's preserved index is the input atom position, not an arbitrary MOL2 serial.
    indices = {atom_id: i for i, atom_id in enumerate(atoms, 1)}
    if clean_path is not None:
        lines = [
            "@<TRIPOS>MOLECULE",
            "CoordiPose input",
            f"{len(atoms)} {len(bonds)} 0 0 0",
            "SMALL",
            "USER_CHARGES",
            "",
            "@<TRIPOS>ATOM",
        ]
        lines.extend(" ".join([str(indices[int(r[0])]), *r[1:]]) for r in clean_atoms)
        lines.append("@<TRIPOS>BOND")
        lines.extend(
            f"{i} {indices[int(r[1])]} {indices[int(r[2])]} {r[3]}"
            for i, r in enumerate(clean_bonds, 1)
        )
        clean_path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return {indices[k]: v for k, v in atoms.items()}, (sorted(identity), sorted(bonds))


def pdbqt_check(lines, original, center, size):
    seen, native_ids, types, torsions = set(), set(), [], []
    for line in lines:
        if line.startswith(("BRANCH ", "ENDBRANCH ", "TORSDOF ")):
            torsions.append(tuple(line.split()))
        if not line.startswith(("ATOM  ", "HETATM")):
            continue
        idx, kind = int(line[6:11]), line.split()[-1]
        if idx in native_ids:
            raise ValueError(f"Duplicate PDBQT serial {idx}")
        native_ids.add(idx)
        xyz = tuple(float(line[i : i + 8]) for i in (30, 38, 46))
        if not all(math.isfinite(n) for n in xyz):
            raise ValueError(f"Non-finite PDBQT coordinate at {idx}")
        # Open Babel compacts retained HD serials when nonpolar hydrogens are merged.
        if AD.get(kind) == "H":
            match = [
                i
                for i, (el, p) in original.items()
                if el == "H" and max(abs(x - y) for x, y in zip(xyz, p)) <= 0.00051
            ]
            if len(match) != 1:
                raise ValueError(f"Ambiguous or changed polar hydrogen {idx}")
            mapped = match[0]
        else:
            mapped = idx
        if mapped in seen or mapped not in original or original[mapped][0] != AD.get(kind):
            raise ValueError(f"PDBQT atom mapping changed at {idx} ({kind})")
        seen.add(mapped)
        if max(abs(x - y) for x, y in zip(xyz, original[mapped][1])) > 0.00051:
            raise ValueError(f"Conversion moved atom {idx}")
        if any(abs(x - c) >= size / 2 for x, c in zip(xyz, center)):
            raise ValueError("An atom lies outside the common scoring box")
        types.append((idx, mapped, kind, line.split()[-2]))
    if {i for i, (el, _) in original.items() if el != "H"} - seen:
        raise ValueError("Conversion lost heavy atoms")
    if sum(t[0] == "TORSDOF" for t in torsions) != 1:
        raise ValueError("Expected a single ligand torsion tree")
    return sorted(types), torsions


def native_score(log):
    matches = re.findall(r"(?m)^CoordiPose score\s*:\s*([-+\d.eE]+)\s*\(model units\)", log)
    if len(matches) != 1 or not math.isfinite(float(matches[0])):
        raise ValueError("Expected one finite native CoordiPose score in model units")
    return float(matches[0])


def reported_goldscore(text):
    """Keep GOLD's original GoldScore field separate from native D2 values."""
    hits = re.findall(r"(?im)^>\s*<Gold\.Goldscore\.Fitness>[ \t]*\r?\n([^\r\n]+)", text)
    if not hits:
        return None
    if len(hits) != 1 or not math.isfinite(value := float(hits[0])):
        raise ValueError("Expected one finite Gold.Goldscore.Fitness annotation")
    return value


def rescore(args):
    dest = args.output.resolve()
    if dest.exists():
        raise FileExistsError(dest)
    if not math.isfinite(args.size) or args.size <= 0 or not all(map(math.isfinite, args.center)):
        raise ValueError("Invalid scoring box")
    engine, babel = program(args.engine), program(args.obabel)
    engine_version = run([engine, "--version"]).strip()
    if "CoordiPose" not in engine_version or "d2" not in engine_version.lower():
        raise ValueError("Expected a native CoordiPose D2 executable")
    receptor = args.receptor.resolve(strict=True)
    paths = sorted(args.solutions.glob("gold_soln_*.mol2"), key=lambda p: p.name)
    if not paths:
        raise ValueError(
            "No gold_soln_*.mol2 solutions; select the GOLD output directory for a single ligand"
        )
    common = [f"--{key}_{a}" for key in ("center", "size") for a in "xyz"]
    for_flags = [v for pair in zip(common, [*args.center, *([args.size] * 3)]) for v in pair]
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as stage:
        out = Path(stage) / "result"
        out.mkdir()
        previous = None
        scores = []
        inputs = {}
        for model, source in enumerate(paths, 1):
            stripped = Path(stage) / "physical.mol2"
            atoms, graph = mol2_atoms(source, stripped)
            pose = out / source.with_suffix(".pdbqt").name
            conversion = run([babel, "-imol2", stripped, "-opdbqt", "-O", pose, "-xp"])
            (out / f"{source.stem}.conversion.log").write_text(conversion, encoding="utf-8")
            signature = (
                graph,
                pdbqt_check(
                    pose.read_text(encoding="ascii").splitlines(), atoms, args.center, args.size
                ),
            )
            if previous is not None and signature != previous:
                raise ValueError(
                    f"{source.name}: ligand graph, typing, charges or torsion tree differ"
                )
            previous = signature
            log = run(
                [
                    engine,
                    "--scoring",
                    args.mode,
                    "--receptor",
                    receptor,
                    "--ligand",
                    pose,
                    "--score_only",
                    "--cpu",
                    1,
                    *for_flags,
                ]
            )
            (out / f"{source.stem}.score.log").write_text(log, encoding="utf-8")
            scores.append(
                (
                    native_score(log),
                    source.name,
                    model,
                    reported_goldscore(source.read_text(encoding="utf-8-sig")),
                )
            )
            inputs[source.name] = sha(source)
        with (out / "poses.pdbqt").open("w", encoding="ascii", newline="\n") as merged:
            for model, source in enumerate(paths, 1):
                body = (out / source.with_suffix(".pdbqt").name).read_text(encoding="ascii")
                merged.write(f"MODEL {model}\n{body.rstrip()}\nENDMDL\n")
        with (out / "ranking.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                (
                    "rank",
                    "gold_solution",
                    "model",
                    "coordipose_d2_model_units",
                    "gold_goldscore_fitness",
                )
            )
            for i, (value, name, model, gold) in enumerate(sorted(scores), 1):
                writer.writerow((i, name, model, value, gold))
        report = dict(
            engine=engine_version,
            engine_sha256=sha(engine),
            obabel=run([babel, "-V"]).strip(),
            receptor_sha256=sha(receptor),
            solution_sha256=inputs,
            mode=args.mode,
            center=args.center,
            size=args.size,
            n_solutions=len(scores),
        )
        (out / "run.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        out.rename(dest)
    print(dest / "ranking.csv")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    config = commands.add_parser("config", help="write an editable GOLD configuration")
    config.add_argument("--runs", type=int, default=10)
    config.add_argument("--out", type=Path, default=Path("gold.conf"))
    score = commands.add_parser(
        "rescore", help="score same-ligand GOLD MOL2 poses on a fixed receptor"
    )
    for sub in (config, score):
        sub.add_argument("--center", type=float, nargs=3, required=True, metavar=("X", "Y", "Z"))
    score.add_argument("--solutions", type=Path, required=True)
    score.add_argument("--receptor", type=Path, required=True)
    score.add_argument("--engine", required=True)
    score.add_argument("--obabel", default="obabel")
    score.add_argument("--size", type=float, default=24)
    score.add_argument("--mode", choices=("coordipose", "coordipose-radial"), default="coordipose")
    score.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "config":
        write_config(args.out, args.center, args.runs)
    else:
        rescore(args)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        sys.exit(str(exc))
