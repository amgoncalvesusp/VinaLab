"""Native fixed-pose scoring. Coordinate records and torsion trees are kept verbatim."""

import hashlib
import math
import re
import subprocess

RADIAL = "coordipose-radial"
CANDIDATE = "coordipose-d3"
MODES = (RADIAL, CANDIDATE)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def split_models(content):
    models, block = [], None
    for line in content.splitlines(keepends=True):
        marker = line.strip()
        if marker.startswith(b"MODEL "):
            if block is not None or marker.split() != [b"MODEL", str(len(models) + 1).encode()]:
                raise ValueError("Invalid model number or missing ENDMDL")
            block = []
        elif marker == b"ENDMDL":
            if block is None or not any(x.startswith((b"ATOM  ", b"HETATM")) for x in block):
                raise ValueError("No coordinates in model")
            scores = [float(x.split()[3]) for x in block if x.startswith(b"REMARK VINA RESULT:")]
            if len(scores) != 1 or not math.isfinite(scores[0]):
                raise ValueError("Invalid archived affinity")
            models.append((b"".join(block), scores[0]))
            block = None
        elif not marker.strip(b"\x00"):
            continue
        elif block is None or b"\x00" in line:
            raise ValueError("Unexpected PDBQT data")
        else:
            block.append(line)
    if not models or block is not None:
        raise ValueError("Incomplete pose file")
    return models


def batch_values(text, files):
    values = {}
    for line in text.splitlines():
        if line.startswith("CoordiPose batch score\t"):
            _, name, value = line.split("\t")
            if name in values or not math.isfinite(float(value)):
                raise ValueError("Duplicate record or invalid native score")
            values[name] = float(value)
    if set(values) != set(files) or len(values) != len(files):
        raise ValueError("Incomplete batch scoring results")
    return [values[name] for name in files]


def corrected_order(original, radial, candidate):
    if not original or not len(original) == len(radial) == len(candidate):
        raise ValueError("Mismatched fixed-pose scores")
    scores = [old + (new - base) for old, base, new in zip(original, radial, candidate)]
    if not all(map(math.isfinite, scores)):
        raise ValueError("Invalid corrected score")
    return scores, sorted(range(len(scores)), key=lambda i: (scores[i], i))


def scoring_box(extent):
    if not math.isfinite(extent) or extent > 12.000501:
        raise ValueError("Archived pose outside its docking box beyond PDBQT precision")
    return 24.002 if extent > 12.0 + 1e-10 else 24.0


def native(exe, folder, mode, files, center, single=False, box=24.0):
    cmd = [
        str(exe),
        "--receptor",
        "receptor.pdbqt",
        "--scoring",
        mode,
        "--score_only",
        "--cpu",
        "1",
        "--seed",
        "701",
    ]
    for axis, xyz in zip("xyz", center):
        cmd += ["--center_" + axis, str(xyz), "--size_" + axis, str(box)]
    cmd += ["--ligand", files[0]] if single else ["--batch", *files, "--dir", "."]
    proc = subprocess.run(
        cmd, cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300, check=False
    )
    text = proc.stdout.decode(errors="replace")
    log = mode + ("_" + files[0] if single else "") + ".log"
    (folder / log).write_bytes(proc.stdout)
    if proc.returncode:
        raise RuntimeError(f"Native scorer failed in {folder / log}: {proc.returncode}")
    if single:
        hits = re.findall(r"^CoordiPose score\s*:\s*(\S+)", text, re.MULTILINE)
        if len(hits) != 1 or not math.isfinite(float(hits[0])):
            raise ValueError("Invalid single-pose scoring result")
        return [float(hits[0])]
    return batch_values(text, files)


def check_single(exe, folder, names, batch, center, box):
    checks = []
    for name in ("s701_01.pdbqt", "s701_02.pdbqt"):
        idx = names.index(name)
        values = [
            native(exe, folder, mode, [name], center, single=True, box=box)[0] for mode in MODES
        ]
        errors = [abs(single - batch[mode][idx]) for single, mode in zip(values, MODES)]
        correction_error = abs(
            (values[1] - values[0]) - (batch[CANDIDATE][idx] - batch[RADIAL][idx])
        )
        if max(errors) > 1e-8 or correction_error > 2e-8:
            raise ValueError(f"Batch/single-mode mismatch: {folder.name}/{name}")
        checks.append(
            {
                "pose": name,
                "radial_single": values[0],
                "candidate_single": values[1],
                "radial_batch": batch[RADIAL][idx],
                "candidate_batch": batch[CANDIDATE][idx],
                "delta_disagreement": correction_error,
            }
        )
    return checks
