"""Apply deposited pose labels to previously generated and archived geometry."""

import json

import numpy as np

from coordipose.benchmark.run import pose_coordinates
from coordipose.external.panel import contacts


def assess_development(path, case_path, rows):
    case = json.loads(case_path.read_bytes())
    center, ref, perms = map(np.asarray, (case['center'], case['ref'], case['perms']))
    native = contacts(ref, center, case['elements'])
    models = [block for block in path.read_text(encoding='ascii').split('ENDMDL') if 'ATOM  ' in block]
    labels = []
    for block, row in zip(models, rows, strict=True):
        coords = pose_coordinates(block, case)
        found = contacts(coords, center, case['elements'])
        rmsds = np.sqrt(np.square(coords[perms] - ref).sum(axis=2).mean(axis=1))
        matches = np.all(found[perms] == native, axis=1)
        match_rmsd = float(rmsds[matches].min()) if matches.any() else None
        joint = match_rmsd is not None and match_rmsd <= 2.0
        labels.append(dict(rank=row['rank'], rmsd=float(rmsds.min()), donor_match=bool(matches.any()),
                           joint=joint, joint_rmsd=match_rmsd if joint else None,
                           physical_joint=joint and row['physical_pass'] and row['chelate_pass']))
    eligible = [row for row in labels if row['physical_joint']]
    best = min(eligible, key=lambda row: (row['joint_rmsd'], row['rank']), default=None)
    return dict(poses=labels, joint_count=sum(row['joint'] for row in labels),
                physical_joint_count=len(eligible), min_rmsd=min((r['rmsd'] for r in labels), default=None),
                min_physical_joint_rmsd=best['joint_rmsd'] if best else None,
                best_physical_joint_rank=best['rank'] if best else None)


def freeze_key(record):
    outcome = record['assessment']
    if outcome['physical_joint_count']:
        return (0, outcome['min_physical_joint_rmsd'], outcome['best_physical_joint_rank'],
                -outcome['physical_joint_count'], record['trial'])
    rmsd = outcome['min_rmsd']
    return (1, -record['modes'], float('inf') if rmsd is None else rmsd, record['trial'])
