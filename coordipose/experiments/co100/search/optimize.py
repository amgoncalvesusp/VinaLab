"""Reference-free receptor field and batch local refinement for O,O candidates."""

from collections import Counter
from dataclasses import dataclass

import numpy as np
from scipy.spatial.transform import Rotation

from coordipose.experiments.d5.bench.selection import retain

from .geometry import chelate_geometry, conformers, measure_strain, orient, physical
from .policy import Params, RETENTION_CAP


@dataclass(frozen=True)
class Candidates:
    coords: np.ndarray
    paths: np.ndarray
    strain: np.ndarray
    converged: np.ndarray

    def take(self, i):
        return Candidates(self.coords[i], self.paths[i], self.strain[i], self.converged[i])


def field(space, candidates, params):
    coords, paths = candidates.coords, candidates.paths
    distances, indexes = space.pocket.query(coords, k=4)
    surface = distances - space.pocket_radii[indexes] - space.ligand_radii[None, :, None]
    overlap = np.minimum(surface + 0.25, 0.0)
    max_overlap = np.maximum(-surface.min(axis=(1, 2)) - 0.45, 0.0)
    soft_repulsion = np.square(overlap).sum(axis=(1, 2)) + 4.0 * np.square(max_overlap)
    contact = space.hydrophobic.query(coords[:, np.isin(space.elements, ('C', 'F'))])[0]
    hydrophobic = np.exp(-np.square((contact - 3.86) / 0.70)).sum(axis=1)
    polar = space.polar_donors.query(coords[:, np.equal(space.elements, 'O')])[0]
    polar = np.exp(-np.square((polar - 2.91) / 0.46)).sum(axis=1)
    metal = coords - space.center
    metal_distances = np.linalg.norm(metal, axis=2)
    donor_vec = metal[np.arange(len(coords))[:, None], paths[:, [0, -1]]]
    donor_dist = np.linalg.norm(donor_vec, axis=2)
    occupied = (donor_vec / donor_dist[:, :, None]) @ space.anchors.T
    angle_penalty = np.square(np.maximum(occupied - 0.30, 0.0)).sum(axis=(1, 2))
    metal_collision = np.square(np.maximum(1.83 - metal_distances, 0.0)).sum(axis=1)
    metal_restraint = np.square(donor_dist - params.co_dist).sum(axis=1)
    return (params.steric_weight * soft_repulsion - params.hydrophobic_weight * hydrophobic
            - params.polar_weight * polar + params.angle_weight * angle_penalty
            + 40.0 * metal_collision + 8.0 * metal_restraint + params.strain_weight * candidates.strain)


def proposals(space, params, seed, rng):
    shapes, strain, paths, convergence = conformers(space, seed, params, rng)
    world = np.concatenate([orient(space, shape, path, params, rng)
                            for shape, path in zip(shapes, paths, strict=True)])
    n = params.orientations
    return (Candidates(world, np.repeat(paths, n, axis=0), np.repeat(strain, n),
                       np.repeat(convergence, n)), shapes, strain, convergence)


def refine(space, starts, params, rng):
    scores = field(space, starts, params)
    sorted_ids = np.argsort(scores, kind='stable')
    # Ensure coarse screening does not consume all refinement slots on one conformer.
    step = params.orientations
    stratified = np.argmin(scores.reshape(-1, step), axis=1) + np.arange(0, len(scores), step)
    initial = sorted(stratified, key=lambda i: scores[i]) + sorted_ids.tolist()
    indices = list(dict.fromkeys(initial))[:params.refine_starts]
    candidates = starts.take(indices)
    best = scores[indices]
    accepted = 0
    for fraction in np.geomspace(1.0, 0.12, params.refine_steps):
        axes = rng.normal(size=(len(indices), 3))
        axes /= np.linalg.norm(axes, axis=1)[:, None]
        rotations = Rotation.from_rotvec(axes * np.deg2rad(params.rotation_max * fraction)).as_matrix()
        delta = rng.normal(0, params.translation_max * fraction, size=axes.shape)
        coords = (candidates.coords - space.center) @ rotations + space.center + delta[:, None, :]
        proposal = Candidates(coords, candidates.paths, candidates.strain, candidates.converged)
        proposed = field(space, proposal, params)
        improve = proposed < best
        accepted += int(improve.sum())
        candidates = Candidates(np.where(improve[:, None, None], coords, candidates.coords),
                                candidates.paths, candidates.strain, candidates.converged)
        best = np.minimum(proposed, best)
    return candidates, best, accepted


def screen(space, candidates, scores):
    usable, diagnostics, rejects = [], [], Counter()
    for i, xyz in enumerate(candidates.coords):
        controls = physical(space, xyz, measure_strain(space, xyz))
        chelate = chelate_geometry(space, xyz, candidates.paths[i])
        diagnostics.append(dict(controls, **chelate, field=float(scores[i]),
                                constrained_minimization_converged=bool(candidates.converged[i])))
        rejects.update(controls['physical_violations'])
        if not chelate['chelate_pass']:
            rejects['chelate_geometry'] += 1
        if not candidates.converged[i]:
            rejects['minimization'] += 1
        if controls['physical_pass'] and chelate['chelate_pass'] and candidates.converged[i]:
            usable.append(i)
    return usable, diagnostics, dict(rejects)


def optimize(space, params, seed):
    rng = np.random.default_rng(seed)
    raw, shapes, strains, convergence = proposals(space, params, seed, rng)
    refined, field_values, accepted = refine(space, raw, params, rng)
    # The PDBQT records three decimal places. Screen exactly the coordinates exported.
    rounded = Candidates(np.round(refined.coords, 3), refined.paths, refined.strain, refined.converged)
    usable, diagnostics, rejects = screen(space, rounded, field_values)
    scores = field(space, rounded, Params())
    chosen = retain([(field_values[i], rounded.coords[i]) for i in usable], space.permutations,
                    limit=RETENTION_CAP)
    return dict(raw=raw, shapes=shapes, strains=strains, convergence=convergence, candidates=rounded,
                diagnostics=diagnostics, selected=[usable[i] for i in chosen], viable=usable,
                rejected=rejects, canonical_field=float(scores[usable].min()) if usable else None,
                accepted=accepted)
