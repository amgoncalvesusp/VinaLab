"""Pose retention independent of crystal coordinates or donor labels."""
import numpy as np


def retain(candidates, permutations, limit=9):
    """Return indices ordered by lower native inter+intra, with symmetry-aware diversity."""
    perms = np.asarray(permutations, dtype=int)
    if not all(np.isfinite(score) and np.isfinite(xyz).all() for score, xyz in candidates):
        raise ValueError("Nonfinite energy or pose coordinate")
    selected = []
    for i in sorted(range(len(candidates)), key=lambda j: candidates[j][0]):
        alternatives = candidates[i][1][perms]
        if all(np.min(np.sum((alternatives - candidates[j][1]) ** 2, axis=2).mean(axis=1)) >= 1
               for j in selected):
            selected.append(i)
            if len(selected) == limit:
                break
    return selected
