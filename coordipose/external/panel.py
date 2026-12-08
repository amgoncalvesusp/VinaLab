"""Paired redocking of a fixed independent CHELATE cohort."""
import argparse
import csv
import hashlib
import json
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from rdkit import Chem

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from coordipose.benchmark.prepare import automorphisms, ligand_input
from coordipose.benchmark.run import pose_coordinates


def contacts(xyz, center, elements):
    limits = np.array([{"N": 2.6, "O": 2.6, "S": 2.85}.get(s, -1) for s in elements])
    return np.linalg.norm(xyz - center, axis=1) <= limits


def active_term(log, element, center):
    pattern = r"CoordiPose site index=\d+ metal=(\w+) center=([^\s]+) receptor_donors=\d+ term=(\w+)"
    for metal, location, term in re.findall(pattern, log):
        xyz = np.array([float(v) for v in location.split(",")])
        if metal == element and np.linalg.norm(xyz - center) < 0.1:
            return term
    return "unreported"


def assess_arrays(ref, pred, center, elements, permutations):
    native = contacts(ref, center, elements)
    permutations = np.asarray(permutations)
    predicted = contacts(pred, center, elements)
    distances = np.sqrt(np.sum((pred[permutations] - ref) ** 2, axis=2).mean(axis=1))
    matching = np.all(predicted[permutations] == native, axis=1)
    return {"rmsd": float(min(distances)), "native_donors": int(native.sum()),
            "joint": bool(native.any() and np.any(matching & (distances <= 2)))}


def prepare(cache):
    cases = json.loads((cache / "manifest.json").read_text())
    for case in cases:
        folder = cache / case["system"]
        try:
            mol = Chem.MolFromMolFile(str(folder / "reference.sdf"), removeHs=True)
            if mol is None:
                raise ValueError("Unreadable reference SDF")
            case["ref"] = mol.GetConformer().GetPositions().tolist()
            mol.RemoveAllConformers()
            case["serials"] = ligand_input(mol, folder)
            case["perms"] = automorphisms(mol)
            case["elements"] = [atom.GetSymbol() for atom in mol.GetAtoms()]
            case["ligand_sha256"] = hashlib.sha256((folder / "ligand.pdbqt").read_bytes()).hexdigest()
        except (ValueError, RuntimeError, KeyError, OSError) as exc:
            case["error"] = str(exc)
    (cache / "prepared.json").write_text(json.dumps(cases))


def run_case(case, cache, exe, method, seed, timeout=300):
    folder = cache / case["system"]
    row = {"system": case["system"], "metal": case["element"], "method": method, "seed": seed}
    if "error" in case:
        return dict(row, error=case["error"])
    outfile = folder / f"{method}_{seed}.pdbqt"
    args = [str(exe), "--scoring", method, "--ligand", str(folder / "ligand.pdbqt"),
            "--receptor", str(folder / "receptor.pdbqt"), "--out", str(outfile), "--cpu", "1",
            "--seed", str(seed), "--exhaustiveness", "2", "--num_modes", "9", "--energy_range", "8"]
    for axis, value in zip("xyz", case["center"]):
        args.extend([f"--center_{axis}", str(value), f"--size_{axis}", "24"])
    started = time.monotonic()
    try:
        result = subprocess.run(args, capture_output=True, timeout=timeout)
        log = (result.stdout + result.stderr).decode(errors="replace")
        (folder / f"{method}_{seed}.log").write_text(log, encoding="utf-8")
        if result.returncode:
            raise ValueError(log[-400:].strip())
        if method.startswith("coordipose"):
            row["site_term"] = active_term(log, case["element"], np.array(case["center"]))
        poses = [pose_coordinates(block, case) for block in outfile.read_text().split("ENDMDL")
                 if any(line.startswith(("ATOM  ", "HETATM")) for line in block.splitlines())]
        if not poses:
            raise ValueError("Zero poses")
        scores = [assess_arrays(np.array(case["ref"]), pose, np.array(case["center"]),
                                case["elements"], case["perms"]) for pose in poses]
        row.update(poses=len(poses), rmsd=round(scores[0]["rmsd"], 4),
                   native_donors=scores[0]["native_donors"], top1=int(scores[0]["joint"]),
                   top5=int(any(s["joint"] for s in scores[:5])), any_joint=int(any(s["joint"] for s in scores)),
                   pose1=int(scores[0]["rmsd"] <= 2))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        row["error"] = str(exc)
    row["seconds"] = round(time.monotonic() - started, 2)
    return row


def run(args):
    cases = json.loads((args.cache / "prepared.json").read_text())
    exe = args.exe.resolve(strict=True)
    digest = hashlib.sha256(exe.read_bytes()).hexdigest()
    previous = {}
    if args.retry_timeouts:
        with args.out.open(encoding="utf-8") as handle:
            previous = {r["system"]: r for r in csv.DictReader(handle)}
        if (set(previous) != {c["system"] for c in cases} or
                any(r["executable_sha256"] != digest or r["method"] != args.method
                    or int(r["seed"]) != args.seed for r in previous.values())):
            raise ValueError("Timeout retry requires identical executable, cases, seed and method")
    def evaluate(case):
        prior = previous.get(case["system"])
        if prior is None:
            return run_case(case, args.cache, exe, args.method, args.seed, timeout=args.timeout)
        if "timed out after" not in prior["error"]:
            return prior
        row = run_case(case, args.cache, exe, args.method, args.seed, timeout=900)
        return dict(row, first_timeout_seconds=prior["seconds"])
    with ThreadPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(evaluate, cases))
    args.out.parent.mkdir(exist_ok=True, parents=True)
    fields = "system metal method seed poses rmsd native_donors top1 top5 any_joint pose1 seconds error site_term executable_sha256 first_timeout_seconds".split()
    with args.out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow(dict(row, executable_sha256=digest))
    successes = sum(int(r.get("top1") or 0) for r in rows)
    print(f"{args.method}: {successes}/{len(rows)} joint top-1")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("prepare")
    command = sub.add_parser("run")
    command.add_argument("exe", type=Path)
    command.add_argument("method", choices=("vina", "vinardo", "coordipose", "coordipose-radial"))
    command.add_argument("out", type=Path)
    command.add_argument("--jobs", type=int, default=4)
    command.add_argument("--seed", type=int, default=701)
    command.add_argument("--timeout", type=int, default=300, help="Wall-clock watchdog in seconds")
    command.add_argument("--retry-timeouts", action="store_true", help="Retry only wall-clock timeouts with identical search settings")
    opts = parser.parse_args()
    prepare(opts.cache) if opts.action == "prepare" else run(opts)
