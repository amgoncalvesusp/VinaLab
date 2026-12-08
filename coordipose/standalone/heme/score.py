"""Rank fixed poses of one ligand at a selected heme with the frozen Fe–N profile."""

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path

import numpy as np

from coordipose.experiments.heme_axial.axial_adjust.adjust import adjusted_delta
from coordipose.experiments.heme_axial.scoring.axial import load_profile, site_geometry


ATOM = ("ATOM  ", "HETATM")
ENGINE = "vina-1.2.7-score(0.0)"
SCHEMA = "coordipose-fixed-v1"


def xyz(line):
    point = [float(line[i : i + 8]) for i in (30, 38, 46)]
    if not all(map(math.isfinite, point)):
        raise ValueError("PDBQT contains non-finite coordinates")
    return point


def make_site(receptor, selector):
    chain, resid = selector.split(":")
    atoms = [s for s in receptor.splitlines() if s.startswith(ATOM)]

    def selected(s):
        return s[17:20].strip() == "HEM" and s[21:22].strip() == chain and s[22:27].strip() == resid

    site = [s for s in atoms if selected(s)]
    required = ("FE", "NA", "NB", "NC", "ND")
    named = [[s for s in site if s[12:16].strip().upper() == name] for name in required]
    if any(len(group) != 1 for group in named):
        raise ValueError("Select one complete HEM residue with FE and NA/NB/NC/ND")
    lines = [group[0] for group in named]
    if lines[0].split()[-1] != "Fe" or any(s.split()[-1] not in {"N", "NA"} for s in lines[1:]):
        raise ValueError("Heme Fe or porphyrin nitrogen PDBQT types do not match")
    fe = np.asarray(xyz(lines[0]))
    elements = {"N": "N", "NA": "N", "O": "O", "OA": "O", "S": "S", "SA": "S"}
    near = [
        {"element": elements[s.split()[-1]], "xyz": xyz(s)}
        for s in atoms
        if not selected(s) and s.split()[-1] in elements
    ]
    return site_geometry(fe, [xyz(s) for s in lines[1:]], near, load_profile())


def model_body(number, lines):
    lines = [s for s in lines if s.strip() and not s.startswith(("REMARK", "WARNING"))]
    body = "\n".join(lines) + "\n"
    atoms = [s for s in lines if s.startswith(ATOM)]
    serials = [int(s[6:11]) for s in atoms]
    if (
        not atoms
        or len(serials) != len(set(serials))
        or lines.count("ROOT") != 1
        or lines.count("ENDROOT") != 1
        or sum(s.startswith("TORSDOF ") for s in lines) != 1
    ):
        raise ValueError("Expected one PDBQT ligand and unique atom serials in each model")
    topology = [s[:30] + s[54:] if s.startswith(ATOM) else s for s in lines]
    return (
        number,
        body,
        topology,
        serials,
        [s.split()[-1] for s in atoms],
        np.array([xyz(s) for s in atoms]),
    )


def parse_models(text):
    lines = text.splitlines()
    if not any(s.startswith("MODEL ") for s in lines):
        if "ENDMDL" in lines:
            raise ValueError("Unexpected ENDMDL")
        return [model_body(1, lines)]
    models, current, seen = [], None, set()
    for line in lines:
        if line.startswith("MODEL "):
            number = int(line.split()[1])
            if current is not None or number in seen or number <= 0:
                raise ValueError("Invalid or duplicate MODEL identifier")
            seen.add(number)
            current = []
        elif line.strip() == "ENDMDL" and current is not None:
            model = model_body(number, current)
            if models and model[2] != models[0][2]:
                raise ValueError("Models must have the same atom order, chemistry and torsion tree")
            models.append(model)
            current = None
        elif current is not None:
            current.append(line)
        elif line.strip() and not line.startswith("REMARK"):
            raise ValueError("Unexpected text outside MODEL")
    if current is not None or not models:
        raise ValueError("Unterminated MODEL or empty pool")
    return models


def check_vectors(energies, expected):
    matrix = np.asarray(energies, dtype=float)
    if matrix.shape != (expected, 8) or not np.isfinite(matrix).all() or np.any(matrix[:, 7] != 0):
        raise ValueError(
            "Expected eight finite native energy fields and an explicit zero unbound reference for each pose"
        )
    return matrix


def torsion_scale(energies):
    m = check_vectors(energies, len(energies))
    total = m[:, 1:6].sum(axis=1)
    usable = abs(total) >= 1.0
    if not usable.any():
        raise ValueError("Insufficient energy range for ligand-specific torsion normalization")
    ratio = float(np.median(m[usable, 0] / total[usable]))
    if not 0 < ratio <= 1.001:
        raise ValueError("Invalid Vina torsion normalization")
    count = round(2 * (1 / ratio - 1) / 0.05846) / 2
    scale = 1 / (1 + 0.05846 * count)
    if count < 0 or np.max(abs(total * scale - m[:, 0])) > 0.003:
        raise ValueError("Energy vector is inconsistent with Vina torsion normalization")
    return scale


def energies_from_cache(cache, receptor_hash, poses_hash, center, size, count):
    binding = {
        "schema": SCHEMA,
        "engine": ENGINE,
        "receptor_sha256": receptor_hash,
        "poses_sha256": poses_hash,
        "center": list(center),
        "size": list(size),
    }
    if any(cache.get(key) != value for key, value in binding.items()):
        raise ValueError(
            "Energy cache does not match receptor, ligand coordinates, box or Vina method"
        )
    check_vectors(cache.get("energies"), count)
    return cache["energies"]


def native_energies(receptor, poses, center, size):
    import vina

    if vina.__version__ != "1.2.7":
        raise ValueError("Native calculation requires Python vina 1.2.7")
    engine = vina.Vina(sf_name="vina", cpu=1, verbosity=0)
    engine.set_receptor(str(receptor))
    engine.set_ligand_from_string(poses[0][1])
    engine.compute_vina_maps(center=list(center), box_size=list(size))
    energies = []
    for _, body, *_ in poses:
        engine.set_ligand_from_string(body)
        energies.append(list(map(float, engine.score(0.0))))
    check_vectors(energies, len(poses))
    return energies


def score_rows(poses, site, energies):
    cfg = load_profile()
    scale = torsion_scale(energies)
    rows = []
    for (model, _, _, serials, types, points), vector in zip(poses, energies, strict=True):
        axial, extra, chosen = adjusted_delta(points, types, site, cfg, scale)
        rows.append(
            dict(
                model=model,
                vina=vector[0],
                axial=axial,
                correction=extra,
                adjusted=vector[0] + axial + extra,
                torsion_scale=scale,
                donor_serial=serials[chosen] if chosen is not None else "",
            )
        )
    return sorted(rows, key=lambda row: (row["adjusted"], row["model"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("receptor", "poses", "output"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--site", required=True, help="HEM chain and residue, e.g. A:300")
    parser.add_argument("--center", nargs=3, type=float, required=True)
    parser.add_argument("--size", nargs=3, type=float, required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--use-cache", type=Path)
    group.add_argument("--save-cache", type=Path)
    args = parser.parse_args(argv)
    if any(not math.isfinite(x) for x in args.center + args.size) or min(args.size) <= 0:
        raise ValueError("A finite center and positive box dimensions are required")
    inputs = [p.resolve() for p in (args.receptor, args.poses, args.use_cache) if p]
    outputs = [p.resolve() for p in (args.output, args.save_cache) if p]
    if len(set(inputs + outputs)) != len(inputs + outputs) or any(p.exists() for p in outputs):
        raise ValueError("Use distinct input paths and new output files")
    receptor, pdbqt = args.receptor.read_bytes(), args.poses.read_bytes()
    rh, ph = (hashlib.sha256(data).hexdigest() for data in (receptor, pdbqt))
    site = make_site(receptor.decode("ascii"), args.site)
    poses = parse_models(pdbqt.decode("ascii"))
    lo = np.asarray(args.center) - np.asarray(args.size) / 2
    hi = np.asarray(args.center) + np.asarray(args.size) / 2
    if any(np.any(m[-1] < lo) or np.any(m[-1] > hi) for m in poses):
        raise ValueError("All ligand coordinates must lie inside the supplied box")
    if args.use_cache:
        cache = json.loads(args.use_cache.read_text(encoding="utf-8"))
        energies = energies_from_cache(cache, rh, ph, args.center, args.size, len(poses))
    else:
        energies = native_energies(args.receptor, poses, args.center, args.size)
    rows = score_rows(poses, site, energies)
    if args.save_cache:
        cache = dict(
            schema=SCHEMA,
            engine=ENGINE,
            receptor_sha256=rh,
            poses_sha256=ph,
            center=args.center,
            size=args.size,
            energies=energies,
        )
        with args.save_cache.open("x", encoding="utf-8") as handle:
            json.dump(cache, handle, indent=2, allow_nan=False)
            handle.write("\n")
    with args.output.open("x", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
