"""Transfer the frozen trial-1 proposal and screening method to graph paths."""

from collections import Counter
from dataclasses import replace
from itertools import cycle, islice

import numpy as np
from rdkit import Chem
from rdkit.Chem import AllChem

from coordipose.experiments.co100.search.geometry import (
    chelate_geometry,
    constrain,
    embed,
    orient,
    physical,
)
from coordipose.experiments.co100.search.optimize import Candidates, field, refine
from coordipose.experiments.co100.search.policy import RETENTION_CAP
from coordipose.experiments.d5.bench.selection import retain

from .geometry import pose_forcefield


def distance_constraint(mol, properties, cid, path, params):
    ff = AllChem.MMFFGetMoleculeForceField(mol, properties, confId=cid)
    ff.MMFFAddDistanceConstraint(path[0], path[-1], False,
                                 params.oo_max - 0.20, params.oo_max, 300.0)
    ff.Initialize()
    status = ff.Minimize(maxIts=350)
    ligand_only = AllChem.MMFFGetMoleculeForceField(mol, properties, confId=cid)
    return mol.GetConformer(cid).GetPositions(), float(ligand_only.CalcEnergy()), status


def constrain_paths(space, params, seed, rng):
    mol, ids, _ = embed(space.graph, seed, params.conformers)
    props = AllChem.MMFFGetMoleculeProperties(mol, mmffVariant="MMFF94s")
    planned = max(len(space.paths), len(ids))
    retries = tuple(islice(cycle(ids), planned - len(ids)))
    if retries:
        copies = [Chem.Conformer(mol.GetConformer(cid)) for cid in retries]
        ids += tuple(mol.AddConformer(conf, assignId=True) for conf in copies)
    for cid, path in zip(ids, cycle(space.paths)):
        aryl_order = next((p for p in (path, path[::-1]) if p in space.ortho_aryl_paths), None)
        if aryl_order is None:
            xyz, energy, status = distance_constraint(mol, props, cid, path, params)
        else:
            xyz, energy, status = constrain(mol, props, cid, aryl_order, params, rng)
        yield xyz[:len(space.elements)], energy - space.free_energy, path, status == 0


def proposals(space, params, seed, rng):
    shapes, strain, paths, converged = [], [], [], []
    coverage = Counter()
    invalid_chords = Counter()
    for xyz, energy, path, status in constrain_paths(space, params, seed, rng):
        coverage[path] += 1
        chord = np.linalg.norm(xyz[path[0]] - xyz[path[-1]])
        if not np.isfinite(chord) or not 0.0 < chord < 2 * params.co_dist:
            invalid_chords[path] += 1
            continue
        shapes.append(xyz)
        strain.append(energy)
        paths.append(path)
        converged.append(status)
    placements = [orient(space, xyz, np.array(path), params, rng)
                  for xyz, path in zip(shapes, paths, strict=True)]
    # The frozen field and screen need both donors and their attached carbons.
    # The full path, of possibly different lengths, is used in the orientation.
    compact = [(path[0], path[1], path[-2], path[-1]) for path in paths]
    n = params.orientations
    raw = Candidates(
        np.concatenate(placements) if placements else np.empty((0, len(space.elements), 3)),
        np.repeat(np.array(compact, dtype=int).reshape(-1, 4), n, axis=0),
        np.repeat(strain, n), np.repeat(converged, n),
    )
    return raw, shapes, strain, converged, coverage, invalid_chords


def screen(space, poses, scores):
    usable, diagnostics, rejects = [], [], Counter()
    full_paths = {(path[0], path[-1]): np.array(path) for path in space.paths}
    for i, xyz in enumerate(poses.coords):
        mol, ff = pose_forcefield(space.graph, xyz)
        if mol.GetNumAtoms() > len(xyz):
            ff.Minimize(maxIts=300)
        strain = ff.CalcEnergy() - space.free_energy
        controls = physical(space, xyz, strain)
        path = full_paths[(poses.paths[i, 0], poses.paths[i, -1])]
        chelate = chelate_geometry(space, xyz, path)
        converged = bool(poses.converged[i])
        diagnostics.append(dict(controls, **chelate, field=float(scores[i]),
                                constrained_minimization_converged=converged))
        rejects.update(controls["physical_violations"])
        if not chelate["chelate_pass"]:
            rejects["chelate_geometry"] += 1
        if not converged:
            rejects["minimization"] += 1
        if controls["physical_pass"] and chelate["chelate_pass"] and converged:
            usable.append(i)
    return usable, diagnostics, dict(rejects)


def optimize(space, params, seed):
    rng = np.random.default_rng(seed)
    raw, shapes, strain, converged, coverage, invalid = proposals(space, params, seed, rng)
    rejected = {"invalid_placement_chord": sum(invalid.values())}
    common = dict(raw=raw, shapes=np.array(shapes), strains=np.array(strain),
                  convergence=np.array(converged), paths_attempted=coverage, invalid_chords=invalid)
    if not len(raw.coords):
        return dict(common, candidates=raw, diagnostics=[], selected=[], viable=[],
                    rejected=rejected, canonical_field=None, accepted=0)
    refined, values, accepted = refine(space, raw, params, rng)
    rounded = replace(refined, coords=np.round(refined.coords, 3))
    usable, diagnostics, filters = screen(space, rounded, values)
    scores = field(space, rounded, params)
    chosen = retain([(values[i], rounded.coords[i]) for i in usable], space.permutations,
                    limit=RETENTION_CAP)
    return dict(common, candidates=rounded, diagnostics=diagnostics, selected=[usable[i] for i in chosen],
                viable=usable, rejected={**rejected, **filters},
                canonical_field=float(scores[usable].min()) if usable else None, accepted=accepted)
