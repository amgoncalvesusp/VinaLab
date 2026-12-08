"""Run the initial Co(II) search, with literal and graph-transfer arms."""

import argparse
import csv
import json
import os
import platform
import re
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path

THREAD_LIMITS = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "BLIS_NUM_THREADS")
if __name__ == "__main__":
    for variable in THREAD_LIMITS:
        os.environ[variable] = "1"

import numpy as np
import rdkit
import scipy
from rdkit import Chem

from coordipose.experiments.co100.search import geometry as original
from coordipose.experiments.co100.search import search_co100 as frozen
from coordipose.experiments.co100.search.policy import Params, RETENTION_CAP

from .geometry import SearchInapplicable, aryl_linked_paths, load_context
from .optimize import optimize


HERE = Path(__file__).resolve().parent
CO100 = HERE.parents[1] / "co100"
OUTPUT = HERE.parent
CONTROL_ID = "8im2_rcsb_co"
CONTROL_SEED = 482751631
CALIBRATION = (701, 7701)
VALIDATION = (837206119, 842591377, 864130729, 875963183, 892517621, 916384327)
LITERAL = "guided_trial1_literal"
GRAPH = "guided_trial1_graph"
ARMS = (GRAPH, LITERAL)
LIST_FIELDS = (
    "case_id", "arm", "seed", "partition", "n_poses", "status", "reason", "stage",
    "pose_path", "pose_sha256", "cpu_seconds", "wall_seconds", "result_path", "result_sha256",
)


class InputError(ValueError):
    stage = "inputs"


def read_json(path):
    return json.loads(path.read_bytes())


def write_json(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes((json.dumps(value, indent=2, allow_nan=False) + "\n").encode("utf-8"))
    tmp.replace(path)


def frozen_params():
    design = read_json(CO100 / "validation/initial_guided/design.json")
    if design["trial"] != 1 or design["params"] != asdict(Params()):
        raise ValueError("Frozen initial CO100 parameters disagree with trial 1 defaults")
    return Params(**design["params"])


def source_sha256():
    required = read_json(CO100 / "search/development_provenance.json")["code"]
    observed = {name: frozen.sha_file(CO100 / "search" / name) for name in required}
    if observed != required:
        raise ValueError("Original CO100 search sources disagree with their frozen provenance")
    dependencies = (
        "d4/native/geometry.py", "d5/guided/geometry.py", "d5/guided/generate.py",
        "d5/bench/selection.py", "d18/polar.py",
    )
    return {
        **{f"co100/{name}": value for name, value in observed.items()},
        **{name: frozen.sha_file(HERE.parents[1] / name) for name in dependencies},
        **{name: frozen.sha_file(HERE / name) for name in ("geometry.py", "optimize.py", "run.py")},
        "co100/validation/initial_guided/design.json": frozen.sha_file(CO100 / "validation/initial_guided/design.json"),
    }


def literal_context(case_dir):
    try:
        graph, _, _, _ = original.graph_and_template(case_dir)
        paths = original.chelate_paths(graph)
    except (KeyError, ValueError) as error:
        raise SearchInapplicable("literal_ligand_graph", str(error)) from error
    if not all(path in aryl_linked_paths(graph) for path in paths):
        raise SearchInapplicable("literal_ligand_graph", "A CO100 path lacks the required aryl torsion")
    return original.load_context(case_dir)


def path_counts(counter):
    return [dict(path_atom_indices=list(path), count=int(count)) for path, count in counter.items()]


def transferred_trial(space, params, seed, folder):
    wall, cpu = time.perf_counter(), time.process_time()
    result = optimize(space, params, seed)
    blocks, poses = [], []
    for rank, i in enumerate(result["selected"], 1):
        diag = result["diagnostics"][i]
        body = space.body(result["candidates"].coords[i])
        header = f"MODEL {rank:8d}\nREMARK CO100 FIELD: {diag['field']:.8f}\n".encode("ascii")
        block = header + body + b"ENDMDL\n"
        blocks.append(block)
        poses.append(dict(rank=rank, sha256=frozen.digest(block),
                          ligand_pdbqt_sha256=frozen.digest(body), **diag))
    payload = b"".join(blocks)
    (folder / "pose.pdbqt").write_bytes(payload)
    refined = len(result["candidates"].coords)
    counts = Counter()
    for row in result["diagnostics"]:
        counts["physical_pass"] += int(row["physical_pass"])
        counts["chelate_pass"] += int(row["chelate_pass"])
        counts["converged"] += int(row["constrained_minimization_converged"])
    diagnostics = dict(
        modes=len(poses), survival_fraction=len(result["viable"]) / refined if refined else 0.0,
        rejected=result["rejected"], best_canonical_field=result["canonical_field"],
        screen_passes=dict(counts), paths_attempted=path_counts(result["paths_attempted"]),
        invalid_chords=path_counts(result["invalid_chords"]),
    )
    return dict(
        output_sha256=frozen.digest(payload), modes=len(poses), poses=poses,
        diagnostics=diagnostics, generated=len(result["raw"].coords), refined=refined,
        constraint_converged=int(result["convergence"].sum()),
        unconstrained_reference_kcal=space.free_energy, preplacement_strain_kcal=result["strains"].tolist(),
        conformer_sha256=frozen.digest(result["shapes"].astype("<f8").tobytes()),
        proposal_sha256=frozen.digest(result["raw"].coords.astype("<f8").tobytes()),
        refined_sha256=frozen.digest(result["candidates"].coords.astype("<f8").tobytes()),
        refinement_evaluations=refined * params.refine_steps, accepted_refinements=result["accepted"],
        cpu_seconds=time.process_time() - cpu, wall_seconds=time.perf_counter() - wall,
        space=space.summary(),
    )


def run_result(folder, expected, space, setup_error, context_times):
    result_path = folder / "result.json"
    pose_path = folder / "pose.pdbqt"
    if result_path.is_file():
        result = read_json(result_path)
        old = {key: result.get(key) for key in expected}
        if old == expected and pose_path.is_file() and frozen.sha_file(pose_path) == result["output_sha256"]:
            return result
    folder.mkdir(parents=True, exist_ok=True)
    wall, cpu = time.perf_counter(), time.process_time()
    try:
        if setup_error:
            raise setup_error
        params = Params(**expected["params"])
        sampler = transferred_trial if expected["arm"] == GRAPH else frozen.run_trial
        result = sampler(space, params, expected["seed"], folder)
        if result["modes"]:
            status, stage, reason = "ok", "retention", ""
        elif not result["generated"]:
            status, stage, reason = "empty", "placement", "No conformer supported rigid Co–O placement"
        else:
            status, stage, reason = "empty", "screen", "No admissible conformer survived"
    except (OSError, RuntimeError, ValueError) as error:
        pose_path.write_bytes(b"")
        status = "inapplicable" if isinstance(error, SearchInapplicable) else "failed"
        stage, reason = getattr(error, "stage", "execution"), str(error)
        result = dict(modes=0, output_sha256=frozen.sha_file(pose_path),
                      space=getattr(error, "diagnostics", {}),
                      cpu_seconds=time.process_time() - cpu, wall_seconds=time.perf_counter() - wall)
    complete = dict(result, **expected, **context_times, status=status, stage=stage, reason=reason)
    write_json(result_path, complete)
    return complete


def list_row(folder, out, result):
    receipt = folder / "result.json"
    return dict(
        **{k: result[k] for k in ("case_id", "arm", "seed", "partition", "status", "reason", "stage",
                                 "cpu_seconds", "wall_seconds")},
        n_poses=result["modes"], pose_path=(folder / "pose.pdbqt").relative_to(out).as_posix(),
        pose_sha256=result["output_sha256"], result_path=receipt.relative_to(out).as_posix(),
        result_sha256=frozen.sha_file(receipt),
    )


def packages():
    return dict(python=platform.python_version(), numpy=np.__version__,
                scipy=scipy.__version__, rdkit=rdkit.__version__)


def run_case(case_id, case_dir, arm, schedule, out):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", case_id) or arm not in ARMS:
        raise ValueError("Invalid case or arm")
    params = asdict(frozen_params())
    source = source_sha256()
    case_dir = Path(case_dir).resolve()
    inputs = {name: frozen.sha_file(case_dir / name) if (case_dir / name).is_file() else None
              for name in original.SEARCH_INPUTS}
    if case_id == CONTROL_ID and inputs != frozen.FROZEN_INPUTS:
        raise ValueError("8IM2 input hashes disagree with the frozen control")
    wall, cpu = time.perf_counter(), time.process_time()
    space, error = None, None
    try:
        missing = [name for name, digest in inputs.items() if digest is None]
        if missing:
            raise InputError(f"Missing prepared search inputs: {', '.join(missing)}")
        loader = load_context if arm == GRAPH else literal_context
        space = loader(case_dir)
    except (OSError, ValueError, RuntimeError) as caught:
        error = caught
    context_times = dict(context_cpu_seconds=time.process_time() - cpu,
                         context_wall_seconds=time.perf_counter() - wall)
    rows = []
    for seed, partition in schedule:
        folder = out / "search/generation" / case_id / arm / str(seed)
        expected = dict(case_id=case_id, arm=arm, seed=seed, partition=partition,
                        params=params, inputs_sha256=inputs, code_sha256=source, packages=packages())
        result = run_result(folder, expected, space, error, context_times)
        rows.append(list_row(folder, out, result))
    return rows


def write_lists(out):
    folder = out / "search"
    paths = sorted((folder / "generation").glob("*/*/*/result.json"))
    code = source_sha256()
    rows, stale = [], []
    for path in paths:
        result = read_json(path)
        if result.get("code_sha256") != code or result.get("packages") != packages():
            stale.append(path.relative_to(out).as_posix())
            continue
        if frozen.sha_file(path.parent / "pose.pdbqt") != result["output_sha256"]:
            raise ValueError(f"Pose hash disagrees with receipt {path}")
        if path.relative_to(folder / "generation").parts[:3] != (
            result["case_id"], result["arm"], str(result["seed"])
        ):
            raise ValueError(f"Directory does not agree with receipt {path}")
        rows.append(list_row(path.parent, out, result))
    target = folder / "lists.csv"
    tmp = target.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=LIST_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(target)
    write_json(folder / "receipt.json", dict(
        validation_seeds=VALIDATION, calibration_seeds=CALIBRATION,
        control_seed=CONTROL_SEED, arms=ARMS, cap=RETENTION_CAP, params=asdict(frozen_params()),
        physical_limits=original.PHYSICAL_LIMITS, lists_sha256=frozen.sha_file(target),
        cells=len(rows), stale_results=stale, status_counts=dict(Counter(row["status"] for row in rows)),
        packages=packages(), code_sha256=code,
        thread_environment={name: os.environ.get(name) for name in THREAD_LIMITS},
    ))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", nargs=2, action="append", metavar=("ID", "DIR"), default=[])
    parser.add_argument("--control", action="store_true")
    parser.add_argument("--stage", choices=("calibration", "validation", "all"), default="all")
    parser.add_argument("--out", type=Path, default=OUTPUT)
    ns = parser.parse_args()
    if not ns.case and not ns.control:
        parser.error("Supply one or more --case ID DIR arguments, or --control")
    if len({case_id for case_id, _ in ns.case}) != len(ns.case):
        parser.error("Supply unique case IDs")
    if ns.control:
        for arm in ARMS:
            rows = run_case(CONTROL_ID, original.CASE, arm, [(CONTROL_SEED, "control")], ns.out)
            print(f"{CONTROL_ID} {arm}: {rows[0]['status']} {rows[0]['n_poses']}", flush=True)
        write_lists(ns.out)
    for partition, seeds in (("calibration", CALIBRATION), ("validation", VALIDATION)):
        if ns.stage not in (partition, "all"):
            continue
        for case_id, case_dir in ns.case:
            for arm in ARMS:
                rows = run_case(case_id, case_dir, arm, [(seed, partition) for seed in seeds], ns.out)
                print(f"{case_id} {arm} {partition}: {[row['n_poses'] for row in rows]} "
                      f"{dict(Counter(row['status'] for row in rows))}", flush=True)
            write_lists(ns.out)


if __name__ == "__main__":
    main()
