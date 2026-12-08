"""Run paired Vina-style CPU jobs and evaluate deposited-pose recovery."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import itertools
import json
from pathlib import Path
import re
import subprocess
import time

import numpy as np


def pose_coordinates(block, case):
    atoms = {int(line[6:11]): [float(line[k:k+8]) for k in (30, 38, 46)]
             for line in block.splitlines() if line.startswith(("ATOM  ", "HETATM"))}
    return np.asarray([atoms[s] for s in case["serials"]])


def metrics(coords, case):
    ref, zn = np.array(case["reference"]), np.array(case["center"])
    eligible = np.isin(case["elements"], ["O", "N", "S"])
    predicted = set(np.where(eligible & (np.linalg.norm(coords - zn, axis=1) <= 2.65))[0])
    reference = set(case["donors"])
    rmsd_best, coord_ok, joint_ok = float("inf"), False, False
    for perm in case["permutations"]:
        rmsd = float(np.sqrt(np.mean(np.sum((coords[perm] - ref)**2, axis=1))))
        rmsd_best = min(rmsd_best, rmsd)
        mapped = {perm[idx] for idx in reference}
        aligned = predicted == mapped
        coord_ok |= aligned
        joint_ok |= aligned and rmsd <= 2.0
    return dict(rmsd=round(rmsd_best, 4), pose=rmsd_best <= 2,
                coordination=coord_ok, joint=joint_ok,
                donor_names=[case["names"][i] for i in sorted(predicted)])


def dock(job):
    case, method, seed, exe, work, label = job
    if not re.fullmatch(r"[0-9][A-Z0-9]{3}", case["pdb"]):
        raise ValueError("Invalid PDB identifier")
    directory = work / case["pdb"]
    prefix = f"{label}_{method}_{seed}" if label else f"{method}_{seed}"
    out = directory / f"{prefix}.pdbqt"
    base = {k: case[k] for k in ("pdb", "family", "partition", "ligand")}
    result = dict(base, method=method, seed=seed)
    if "error" in case:
        return dict(result, error=case["error"])
    args = [str(exe), "--scoring", method, "--receptor", str(directory / "receptor.pdbqt"),
            "--ligand", str(directory / "ligand.pdbqt"), "--out", str(out),
            "--cpu", "1", "--seed", str(seed), "--exhaustiveness", "4",
            "--num_modes", "9", "--energy_range", "10"]
    for axis, value in zip("xyz", case["center"]):
        args.extend([f"--center_{axis}", str(value), f"--size_{axis}", "24"])
    if method == "ad4zn":
        args = [str(exe), "--scoring", "ad4", "--maps", str(directory / "ad4zn" / "grid"),
                "--ligand", str(directory / "ligand.pdbqt"), "--out", str(out),
                "--cpu", "1", "--seed", str(seed), "--exhaustiveness", "4",
                "--num_modes", "9", "--energy_range", "10"]
    started = time.monotonic()
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=600)
        output = proc.stdout + proc.stderr
        (directory / f"{prefix}.log").write_text(output)
        if proc.returncode:
            raise ValueError(output.strip()[-600:])
        scores = [metrics(pose_coordinates(block, case), case)
                  for block in out.read_text().split("ENDMDL") if block.strip()]
        if not scores:
            raise ValueError("No poses produced")
        result.update(poses=scores, reference_donors=[case["names"][i] for i in case["donors"]])
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        result["error"] = str(exc)
    result["seconds"] = round(time.monotonic() - started, 2)
    print(method, case["pdb"], seed, result.get("error", "OK"), flush=True)
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--work", required=True, type=Path)
    p.add_argument("--exe", required=True, type=Path)
    p.add_argument("--methods", required=True, nargs="+",
                   choices=["vina", "vinardo", "coordipose", "coordipose-radial", "ad4zn"])
    p.add_argument("--partition", required=True, choices=["development", "external"])
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--label", choices=["challenger", "final", "linux"], default="")
    p.add_argument("--seeds", nargs="+", type=int, default=[1729, 31415])
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    work, exe = args.work.resolve(), args.exe.resolve()
    cases = [case for case in json.loads((work / "manifest.json").read_text())
             if case["partition"] == args.partition]
    jobs = [(c, m, s, exe, work, args.label) for c, m, s in itertools.product(cases, args.methods, args.seeds)]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        rows = list(pool.map(dock, jobs))
    data = dict(executable_sha256=hashlib.sha256(exe.read_bytes()).hexdigest(),
                manifest_sha256=hashlib.sha256((work / "manifest.json").read_bytes()).hexdigest(),
                protocol="cpu=1,exhaustiveness=4,box=24,energy_range=10,num_modes=9",
                rows=rows)
    args.output.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
