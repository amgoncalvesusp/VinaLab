"""Receptor-only octahedral completion and pose-specific contact weights."""

from itertools import combinations, permutations
from math import exp

import numpy as np


OCTAHEDRON = np.vstack((np.eye(3), -np.eye(3)))


def vacancies(vectors):
    """Fit an octahedron to a partial rigid site and return its empty unit vectors."""
    n = len(vectors)
    if not 3 <= n <= 5:
        return np.empty((0, 3))
    directions = vectors / np.linalg.norm(vectors, axis=1)[:, None]
    angles = directions @ directions.T
    pairs = angles[np.triu_indices(n, 1)]
    if np.any((pairs > -0.84) & (np.abs(pairs) > 0.30)):
        return np.empty((0, 3))
    best_error, best_empty = float("inf"), np.empty((0, 3))
    # Octahedral symmetry permits fixing the first observed contact to +x.
    for tail in permutations(range(1, 6), n - 1):
        assigned = (0, *tail)
        occupied = OCTAHEDRON[list(assigned)]
        if np.max(np.abs(occupied @ occupied.T - angles)) > 0.31:
            continue
        u, _, vh = np.linalg.svd(occupied.T @ directions)
        rotation = u @ np.diag([1.0, 1.0, np.linalg.det(u @ vh)]) @ vh
        cosines = np.sum((occupied @ rotation) * directions, axis=1)
        errors = np.degrees(np.arccos(np.clip(cosines, -1.0, 1.0)))
        rms = np.sqrt(np.mean(errors**2))
        if rms < best_error and rms <= 18.0 and np.max(errors) <= 30.0:
            best_error = rms
            best_empty = OCTAHEDRON[[i for i in range(6) if i not in assigned]] @ rotation
    return best_empty


def shell(distance, symbol):
    if not 1.5 <= distance <= 3.25:
        return 0.0
    optimum = {"O": 2.1, "N": 2.15, "S": 2.35}[symbol]
    return exp(-0.5 * ((distance - optimum) / 0.4) ** 2)


def co_adjustment(empty, offsets, symbols):
    if not len(empty) or not len(offsets):
        return 0.0
    distances = np.linalg.norm(offsets, axis=1)
    selected = [i for i, d in enumerate(distances) if 1.5 <= d <= 3.25]
    if not selected:
        return 0.0
    unit = offsets[selected] / distances[selected, None]
    weights = np.array([shell(distances[i], symbols[i]) for i in selected])
    edges = np.maximum(0.0, unit @ empty.T) ** 6 * weights[:, None]
    best = edges.max()
    for first, second in combinations(range(len(empty)), 2):
        first_scores, second_scores = edges[:, first], edges[:, second]
        i, j = int(first_scores.argmax()), int(second_scores.argmax())
        if i != j:
            best = max(best, first_scores[i] + second_scores[j])
        elif len(edges) > 1:
            best = max(
                best,
                first_scores[i] + np.partition(second_scores, -2)[-2],
                second_scores[j] + np.partition(first_scores, -2)[-2],
            )
    return float(-1.6 * best)
