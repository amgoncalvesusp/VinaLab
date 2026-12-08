"""Rigid transforms for graph-identified coordinating atoms. Distances in angstroms."""

from itertools import combinations

import numpy as np
from coordipose.experiments.d4.native.geometry import vacancies
from rdkit import Chem

IDEAL = {"O": 2.10, "N": 2.15, "S": 2.35}
EPS = 1e-8


def unit(vector):
    length = np.linalg.norm(vector)
    if length <= EPS:
        raise ValueError("Cannot determine orientation from coincident coordinates")
    return vector / length


def perpendicular(axis):
    basis = np.eye(3)[np.argmin(np.abs(axis))]
    return unit(np.cross(axis, basis))


def frame(axis, side=None):
    first = unit(axis)
    if side is None or np.linalg.norm(np.cross(first, side)) < EPS:
        second = perpendicular(first)
    else:
        second = unit(side - np.dot(side, first) * first)
    return np.array([first, second, np.cross(first, second)])


def sphere():
    i = np.arange(96) + 0.5
    z = 1 - 2 * i / len(i)
    theta = i * np.pi * (3 - np.sqrt(5))
    r = np.sqrt(1 - z * z)
    return np.stack((r * np.cos(theta), r * np.sin(theta), z), axis=1)


def directions(element, vectors):
    if element == "Co":
        fitted = vacancies(vectors)
        if len(fitted):
            return np.array(sorted(map(tuple, np.round(fitted, 9))))
    occupied = np.array([unit(v) for v in vectors]).reshape(-1, 3)
    points = sphere()
    if len(occupied) == 3 and np.linalg.norm(occupied.sum(axis=0)) > 0.2:
        # The exact complementary vector is present for a tetrahedral triplet.
        points = np.vstack((-unit(occupied.sum(axis=0)), points))
    cosines = np.max(points @ occupied.T, axis=1) if len(occupied) else np.zeros(len(points))
    result = []
    for idx in np.argsort(np.round(cosines, 9), kind="stable"):
        point = points[idx]
        if cosines[idx] > 0.57:
            break
        if all(np.dot(point, axis) < 0.70 for axis in result):
            result.append(point)
        if len(result) == 6:
            break
    return np.array(result).reshape(-1, 3)


def anchors(graph, classes, xyz):
    donors = sorted(classes, key=lambda i: ({"strong": 0, "weak": 1, "other": 2}[classes[i]], i))
    pairs = []
    for i, j in combinations(donors, 2):
        distance = np.linalg.norm(xyz[i] - xyz[j])
        path = Chem.GetShortestPath(graph, i, j)
        if 3 <= len(path) <= 5 and 1.8 <= distance <= 3.6:
            pairs.append((i, j))
    return [(i,) for i in donors], pairs


def mono_transform(i, graph, xyz, symbols, axis, roll):
    neighbors = [atom.GetIdx() for atom in graph.GetAtomWithIdx(i).GetNeighbors()]
    v = xyz[neighbors].mean(axis=0) - xyz[i] if neighbors else xyz.mean(axis=0) - xyz[i]
    source = frame(v if np.linalg.norm(v) > EPS else np.array([1.0, 0.0, 0.0]))
    target = frame(axis)
    sideways = np.cos(roll) * target[1] + np.sin(roll) * target[2]
    return xyz[i], source.T @ frame(axis, sideways), axis * IDEAL[symbols[i]]


def pair_transform(pair, xyz, symbols, axis, roll, tilt):
    i, j = pair
    chord = xyz[j] - xyz[i]
    dist = np.linalg.norm(chord)
    ri, rj = IDEAL[symbols[i]], IDEAL[symbols[j]]
    along = (ri * ri - rj * rj + dist * dist) / (2 * dist)
    height = np.sqrt(max(0.0, ri * ri - along * along))
    source = frame(chord, xyz.mean(axis=0) - (xyz[i] + xyz[j]) / 2)
    axial = frame(axis)
    tangent = np.cos(roll) * axial[1] + np.sin(roll) * axial[2]
    body = np.cos(tilt) * axis + np.sin(tilt) * np.cross(tangent, axis)
    return xyz[i], source.T @ frame(tangent, body), axis * height - tangent * along
