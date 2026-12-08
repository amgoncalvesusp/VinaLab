"""Run 100 sequential Co(II) bidentate trials, or replay one frozen configuration."""

import argparse
import hashlib
import json
import os
import platform
import sys
import time
from dataclasses import asdict
from pathlib import Path

THREAD_LIMITS = ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'BLIS_NUM_THREADS')
if __name__ == '__main__':
    for variable in THREAD_LIMITS:
        os.environ[variable] = '1'

import numpy as np
import rdkit
import scipy

from coordipose.experiments.co100.search.geometry import (
    CASE, PHYSICAL_LIMITS, SEARCH_INPUTS, assess_candidate, load_context,
)
from coordipose.experiments.co100.search.optimize import optimize
from coordipose.experiments.co100.search.policy import RETENTION_CAP, TRIALS, Params, merit, next_trial, seed_for


HERE = Path(__file__).resolve().parent
MODULES = ('geometry.py', 'optimize.py', 'policy.py', 'labels.py', Path(__file__).name)
FROZEN_INPUTS = {
    'ligand.sdf': '0129ad64b8d960f6fd4f817b8f543db3bb67c093e08357ec8d1ca37540cd0638',
    'ligand.pdbqt': '881a4e5310b9e34deeea74d5fdd268b400b92e1a668f528b8abc1a8288a34b6b',
    'receptor.pdbqt': '79a385cf0366e5d3ad70fd004e11526c18c221d772bbe6687585239c96a69adf',
}


def digest(body):
    return hashlib.sha256(body).hexdigest()


def sha_file(path):
    return digest(path.read_bytes())


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def provenance(case_dir):
    inputs = {name: sha_file(case_dir / name) for name in SEARCH_INPUTS}
    if inputs != FROZEN_INPUTS:
        raise ValueError('Search input hashes differ from frozen Panel A')
    return dict(inputs=inputs, code={name: sha_file(HERE / name) for name in MODULES},
                packages=dict(python=platform.python_version(), numpy=np.__version__,
                              rdkit=rdkit.__version__, scipy=scipy.__version__),
                platform=platform.platform(), cpu=platform.processor(),
                thread_environment={k: os.environ.get(k) for k in THREAD_LIMITS},
                physical_limits=PHYSICAL_LIMITS, cap=RETENTION_CAP)


def run_trial(space, params, seed, output):
    if type(seed) is not int or not 0 < seed < 2**31:
        raise ValueError('Seed must be an integer from 1 to 2^31−1')
    if isinstance(params, dict):
        params = Params(**params)
    started, cpu_started = time.perf_counter(), time.process_time()
    result = optimize(space, params, seed)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    batch, poses = [], []
    for rank, index in enumerate(result['selected'], 1):
        diagnostics = result['diagnostics'][index]
        body = space.body(result['candidates'].coords[index])
        header = f"MODEL {rank:8d}\nREMARK CO100 FIELD: {diagnostics['field']:.8f}\n".encode('ascii')
        block = header + body + b'ENDMDL\n'
        batch.append(block)
        poses.append(dict(rank=rank, sha256=digest(block), ligand_pdbqt_sha256=digest(body),
                          **diagnostics))
    payload = b''.join(batch)
    (output / 'pose.pdbqt').write_bytes(payload)
    refined = len(result['candidates'].coords)
    diagnostics = dict(modes=len(poses), survival_fraction=len(result['viable']) / refined,
                       rejected=result['rejected'], best_canonical_field=result['canonical_field'])
    receipt = dict(seed=seed, params=asdict(params), output_sha256=digest(payload), modes=len(poses),
                   poses=poses, diagnostics=diagnostics, generated=len(result['raw'].coords),
                   refined=refined, constraint_converged=int(result['convergence'].sum()),
                   unconstrained_reference_kcal=space.free_energy,
                   preplacement_strain_kcal=result['strains'].tolist(),
                   conformer_sha256=digest(result['shapes'].astype('<f8').tobytes()),
                   proposal_sha256=digest(result['raw'].coords.astype('<f8').tobytes()),
                   refined_sha256=digest(result['candidates'].coords.astype('<f8').tobytes()),
                   refinement_evaluations=refined * params.refine_steps,
                   accepted_refinements=result['accepted'],
                   cpu_seconds=time.process_time() - cpu_started, wall_seconds=time.perf_counter() - started)
    write_json(output / 'result.json', receipt)
    return receipt


def read_config(path):
    return Params(**json.loads(Path(path).read_bytes())['params'])


def blind_record(record):
    return {name: record[name] for name in ('trial', 'params', 'diagnostics')}


def resume_history(journal, output):
    if not journal.exists():
        return []
    history = [json.loads(line) for line in journal.read_text(encoding='utf-8').splitlines()]
    for index, row in enumerate(history, 1):
        check = output / row['pose_path']
        if row['trial'] != index or row['seed'] != seed_for(index) or sha_file(check) != row['output_sha256']:
            raise ValueError(f'Cannot resume from invalid trial {index}')
    return history


def develop(case_dir, output):
    from coordipose.experiments.co100.search.labels import assess_development, freeze_key

    output.mkdir(parents=True, exist_ok=True)
    run_provenance = provenance(case_dir)
    run_provenance['evaluator_case_sha256'] = sha_file(case_dir / 'case.json')
    metadata = output / 'development_provenance.json'
    if metadata.exists() and json.loads(metadata.read_bytes()) != run_provenance:
        raise ValueError('Existing development run metadata differs from requested experiment')
    write_json(metadata, run_provenance)
    started, cpu_started = time.perf_counter(), time.process_time()
    space = load_context(case_dir)
    journal = output / 'trials.jsonl'
    history = resume_history(journal, output)
    for trial in range(len(history) + 1, TRIALS + 1):
        params, decision = next_trial([blind_record(row) for row in history])
        branch = output / 'poses' / f'trial_{trial:03d}'
        result = run_trial(space, params, seed_for(trial), branch)
        path = branch / 'pose.pdbqt'
        assessment = assess_development(path, case_dir / 'case.json', result['poses'])
        memo = dict(trial=trial, **result, decision=decision, assessment=assessment,
                    blind_incumbent=not history or merit(result['diagnostics']) >
                    max(merit(row['diagnostics']) for row in history),
                    pose_path=path.relative_to(output).as_posix())
        with journal.open('a', encoding='utf-8', newline='\n') as handle:
            handle.write(json.dumps(memo, separators=(',', ':'), allow_nan=False) + '\n')
        history.append(memo)
        print(f"{trial:03d}/100 {result['modes']} modes, {assessment['physical_joint_count']} joint, "
              f"{result['wall_seconds']:.3f} s", flush=True)
    best = min(history, key=freeze_key)
    frozen = dict(params=best['params'], selection_trial=best['trial'], selection_seed=best['seed'],
                  selection_metrics=best['assessment'], selection_pose_sha256=best['output_sha256'],
                  selection_rule='physical joint: RMSD, rank, −joint count, trial; else: −poses, RMSD, trial',
                  trial_journal_sha256=sha_file(journal), **run_provenance)
    write_json(output / 'frozen_best.json', frozen)
    summary = dict(attempts=len(history), distinct_conformer_sha256=len({r['conformer_sha256'] for r in history}),
                   distinct_proposal_sha256=len({r['proposal_sha256'] for r in history}),
                   distinct_nonempty_pose_sha256=len({r['output_sha256'] for r in history if r['modes']}),
                   generated=sum(r['generated'] for r in history), retained=sum(r['modes'] for r in history),
                   trials_with_physical_joint=sum(r['assessment']['physical_joint_count'] > 0 for r in history),
                   cpu_seconds=sum(r['cpu_seconds'] for r in history), wall_seconds=sum(r['wall_seconds'] for r in history),
                   session_cpu_seconds=time.process_time() - cpu_started,
                   session_wall_seconds=time.perf_counter() - started,
                   selection_trial=best['trial'], selection_seed=best['seed'])
    write_json(output / 'development_summary.json', summary)


def validate(case_dir, config, seeds, output):
    if not seeds or len(set(seeds)) != len(seeds) or any(seed in map(seed_for, range(1, TRIALS + 1)) for seed in seeds):
        raise ValueError('Provide distinct new seeds for frozen validation')
    frozen = json.loads(config.read_bytes())
    current = provenance(case_dir)
    if any(current[key] != frozen[key] for key in ('inputs', 'code', 'physical_limits', 'cap')):
        raise ValueError('Frozen configuration, software, or inputs changed')
    params = read_config(config)
    space = load_context(case_dir)
    results = [run_trial(space, params, seed, output / str(seed)) for seed in seeds]
    write_json(output / 'guided_receipt.json', dict(frozen_sha256=sha_file(config), runs=results, **current))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('develop', 'validate'))
    parser.add_argument('--case-dir', type=Path, default=CASE)
    parser.add_argument('--output', type=Path, default=HERE)
    parser.add_argument('--config', type=Path, default=HERE / 'frozen_best.json')
    parser.add_argument('--seeds', type=int, nargs='+', default=[])
    args = parser.parse_args()
    if args.action == 'develop':
        develop(args.case_dir, args.output)
    else:
        validate(args.case_dir, args.config, args.seeds, args.output)


if __name__ == '__main__':
    sys.exit(main())
