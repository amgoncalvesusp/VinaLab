"""Build a reference-free, anionic nitisinone search space at receptor Co."""

from dataclasses import dataclass
from itertools import combinations
from pathlib import Path

import numpy as np
from rdkit import Chem
from rdkit.Chem import AllChem
from scipy.spatial import cKDTree
from scipy.spatial.distance import cdist
from scipy.spatial.transform import Rotation

from coordipose.experiments.d18.polar import parse_atoms
from coordipose.experiments.d5.guided.generate import _render
from coordipose.experiments.d5.guided.geometry import directions, frame, unit


CASE = Path(__file__).resolve().parents[2] / 'co_expansion/panel_a/cases/8im2_rcsb_co'
SEARCH_INPUTS = ('ligand.sdf', 'ligand.pdbqt', 'receptor.pdbqt')
RADIUS = {'C': 1.70, 'F': 1.47, 'N': 1.55, 'O': 1.52, 'S': 1.80}
RECEPTOR_ELEMENT = dict(A='C', C='C', F='F', N='N', NA='N', O='O', OA='O', S='S', SA='S')
CHELATE = Chem.MolFromSmarts('[O-]-[CX3]=[CX3]-[CX3]=[OX1]')
PHYSICAL_LIMITS = dict(max_overlap_A=0.55, min_Co_A=1.75, max_strain_kcal=20.0,
                       max_heavy_bond_delta_A=0.12, min_bite_deg=65.0, max_bite_deg=95.0,
                       min_Co_O_A=1.85, max_Co_O_A=2.50, min_Co_O_C_deg=90.0,
                       max_Co_O_C_deg=150.0, min_occupied_site_angle_deg=58.0)


@dataclass(frozen=True)
class Space:
    graph: Chem.Mol
    template: bytes
    line_indices: tuple
    elements: tuple
    paths: np.ndarray
    permutations: tuple
    center: np.ndarray
    anchors: np.ndarray
    vacancies: np.ndarray
    pocket: cKDTree
    pocket_radii: np.ndarray
    ligand_radii: np.ndarray
    hydrophobic: cKDTree
    polar_donors: cKDTree
    bonds: np.ndarray
    reference_bonds: np.ndarray
    free_energy: float

    def body(self, coords):
        return _render(self.template, coords[list(self.line_indices)])


def chelate_paths(graph):
    paths = graph.GetSubstructMatches(CHELATE, uniquify=False)
    if len(paths) != 2 or paths[0][0] != paths[1][0]:
        raise ValueError('Expected two six-membered rings sharing the enolate donor')
    return paths


def embed(graph, seed, count):
    mol = Chem.AddHs(graph)
    parameters = AllChem.ETKDGv3()
    parameters.randomSeed = seed
    parameters.numThreads = 1
    ids = tuple(AllChem.EmbedMultipleConfs(mol, numConfs=count, params=parameters))
    if len(ids) != count:
        raise ValueError(f'Incomplete ETKDG conformer schedule ({len(ids)}/{count})')
    energies = AllChem.MMFFOptimizeMoleculeConfs(mol, numThreads=1, maxIters=500,
                                                mmffVariant='MMFF94s')
    return mol, ids, tuple(float(energy) for _, energy in energies)


def graph_and_template(case_dir):
    graph = Chem.MolFromMolFile(str(case_dir / 'ligand.sdf'), removeHs=True)
    if graph is None or Chem.GetFormalCharge(graph) != -1:
        raise ValueError('Expected the prepared NTD enolate graph')
    graph.RemoveAllConformers()
    template = (case_dir / 'ligand.pdbqt').read_bytes()
    flat = [int(item) for line in template.splitlines() if line.startswith(b'REMARK INDEX MAP ')
            for item in line.split()[3:]]
    index = {serial: i - 1 for i, serial in zip(flat[::2], flat[1::2], strict=True)}
    elements = tuple(atom.GetSymbol() for atom in graph.GetAtoms())
    records = parse_atoms(template)
    line_indices = tuple(index[atom.serial] for atom in records)
    if (sorted(line_indices) != list(range(len(elements))) or
            any(RECEPTOR_ELEMENT[atom.kind] != elements[i]
                for atom, i in zip(records, line_indices, strict=True))):
        raise ValueError('PDBQT atom map disagrees with ligand graph')
    return graph, template, line_indices, elements


def load_context(case_dir=None):
    case_dir = Path(case_dir) if case_dir is not None else CASE
    graph, template, indices, elements = graph_and_template(case_dir)
    receptor = parse_atoms((case_dir / 'receptor.pdbqt').read_bytes())
    (cobalt,) = [a.xyz for a in receptor if a.kind.upper() == 'CO']
    center = np.array(cobalt)
    nearby = [a for a in receptor if a.kind in RECEPTOR_ELEMENT and
              np.linalg.norm(np.asarray(a.xyz) - center) <= 19.0]
    anchors = np.array([unit(np.array(a.xyz) - center) for a in nearby
                        if a.kind in ('N', 'NA', 'OA', 'O') and
                        np.linalg.norm(np.asarray(a.xyz) - center) <= 2.60])
    if len(anchors) < 2:
        raise ValueError('Need receptor donors identified by atom type and distance to Co')
    hydrogen = cKDTree([a.xyz for a in receptor if a.kind == 'HD'])
    polar = [a.xyz for a in nearby if RECEPTOR_ELEMENT[a.kind] in ('N', 'O') and
             hydrogen.query(a.xyz)[0] <= 1.2]
    bonds = np.array([(bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()) for bond in graph.GetBonds()])
    mol, ids, energies = embed(graph, 271279, 32)
    free_xyz = mol.GetConformer(ids[int(np.argmin(energies))]).GetPositions()
    bond_lengths = np.linalg.norm(free_xyz[bonds[:, 0]] - free_xyz[bonds[:, 1]], axis=1)
    return Space(graph, template, indices, elements, np.array(chelate_paths(graph)),
                 graph.GetSubstructMatches(graph, uniquify=False, useChirality=True),
                 center, anchors, directions('Co', anchors), cKDTree([a.xyz for a in nearby]),
                 np.array([RADIUS[RECEPTOR_ELEMENT[a.kind]] for a in nearby]),
                 np.array([RADIUS[element] for element in elements]),
                 cKDTree([a.xyz for a in nearby if a.kind in ('A', 'C', 'F')]), cKDTree(polar),
                 bonds, bond_lengths, min(energies))


def constrain(mol, properties, cid, path, params, rng):
    oxygen, exo, _, _, carbonyl = path
    conf = mol.GetConformer(cid)
    aryl = next(atom.GetIdx() for atom in mol.GetAtomWithIdx(int(exo)).GetNeighbors()
                if atom.GetIsAromatic())
    aryl_side = min(atom.GetIdx() for atom in mol.GetAtomWithIdx(aryl).GetNeighbors()
                    if atom.GetIsAromatic())
    ff = AllChem.MMFFGetMoleculeForceField(mol, properties, confId=cid)
    ff.MMFFAddDistanceConstraint(int(oxygen), int(carbonyl), False,
                                 params.oo_max - 0.20, params.oo_max, 300.0)
    ff.Initialize()
    ff.Minimize(maxIts=350)
    # Perturb around the independently minimized aryl–exocyclic single bond.
    # A flat interval allows the force field to accommodate the starting rotamer.
    torsion_atoms = (int(oxygen), int(exo), aryl, aryl_side)
    base = AllChem.GetDihedralDeg(conf, *torsion_atoms)
    shift = rng.uniform(-params.aryl_span, params.aryl_span)
    AllChem.SetDihedralDeg(conf, *torsion_atoms, base + shift)
    ff = AllChem.MMFFGetMoleculeForceField(mol, properties, confId=cid)
    ff.MMFFAddDistanceConstraint(int(oxygen), int(carbonyl), False,
                                 params.oo_max - 0.20, params.oo_max, 300.0)
    ff.MMFFAddTorsionConstraint(*torsion_atoms, True, -9.0, 9.0, 3.0)
    ff.Initialize()
    status = ff.Minimize(maxIts=350)
    ligand_only = AllChem.MMFFGetMoleculeForceField(mol, properties, confId=cid)
    return conf.GetPositions(), float(ligand_only.CalcEnergy()), status


def conformers(space, seed, params, rng):
    mol, ids, _ = embed(space.graph, seed, params.conformers)
    props = AllChem.MMFFGetMoleculeProperties(mol, mmffVariant='MMFF94s')
    coords, strain, paths, convergence = [], [], [], []
    for k, cid in enumerate(ids):
        path = space.paths[k % len(space.paths)]
        xyz, energy, status = constrain(mol, props, cid, path, params, rng)
        coords.append(xyz[:space.graph.GetNumAtoms()])
        strain.append(energy - space.free_energy)
        paths.append(path)
        convergence.append(status == 0)
    return np.array(coords), np.array(strain), np.array(paths), np.array(convergence)


def orient(space, coords, path, params, rng):
    left, right = coords[path[[0, -1]]]
    mid = (left + right) / 2.0
    chord = right - left
    outward = mid - coords[path[1:-1]].mean(axis=0)
    source = frame(chord, outward)
    # Synthetic Co center from generic Co–O lengths and the relaxed ligand chord.
    height = np.sqrt(max(0.0, params.co_dist**2 - np.dot(chord, chord) / 4.0))
    relative = (coords - mid - height * source[1]) @ source.T
    n = params.orientations
    rotations = Rotation.random(n, random_state=rng).as_matrix()
    # Combine unrestricted orientations with attempts to align both ligand donors
    # to adjacent receptor-fitted vacancies. Both donor assignments are sampled.
    focused = int(n * params.vacancy_bias)
    pairs = [(a, b) for a, b in combinations(space.vacancies, 2) if abs(a @ b) < 0.55]
    for i in range(focused):
        if pairs and i < focused * 0.80:
            a, b = pairs[i % len(pairs)]
            sign = 1 if i % 2 else -1
            target = frame(sign * (b - a), -(a + b))
            jitter = Rotation.from_rotvec(rng.normal(0.0, 0.22, size=3)).as_matrix()
            rotations[i] = target @ jitter
        else:
            axis = space.vacancies[rng.integers(len(space.vacancies))] + rng.normal(0.0, 0.28, 3)
            axis = unit(axis)
            tangent = rotations[i, 0] - np.dot(rotations[i, 0], axis) * axis
            rotations[i] = frame(tangent, -axis)
    hinge = np.array([0.0, -height, 0.0])
    twist = Rotation.from_rotvec(rng.uniform(-0.50, 0.50, n)[:, None] * np.array([1.0, 0.0, 0.0]))
    return ((relative - hinge) @ twist.as_matrix() + hinge) @ rotations + space.center


def angle(first, second):
    a = first / np.linalg.norm(first, axis=-1, keepdims=True)
    b = second / np.linalg.norm(second, axis=-1, keepdims=True)
    return np.degrees(np.arccos(np.clip(np.sum(a * b, axis=-1), -1.0, 1.0)))


def physical(space, coords, strain):
    """Common coordinate-based hard validation, independent of chelation/reference."""
    coords = np.asarray(coords, dtype=float)
    if coords.shape != (len(space.elements), 3) or not np.isfinite(coords).all():
        raise ValueError('Expected one finite coordinate triple per heavy graph atom')
    distances = cdist(coords, space.pocket.data)
    overlap = space.ligand_radii[:, None] + space.pocket_radii - distances
    bonds = np.linalg.norm(coords[space.bonds[:, 0]] - coords[space.bonds[:, 1]], axis=1)
    info = dict(max_overlap_A=float(overlap.max()),
                min_receptor_heavy_A=float(distances.min()),
                min_Co_A=float(np.linalg.norm(coords - space.center, axis=1).min()),
                max_heavy_bond_delta_A=float(np.max(np.abs(bonds - space.reference_bonds))),
                strain_kcal=float(strain),
                severe_overlap_count=int(np.sum(overlap > PHYSICAL_LIMITS['max_overlap_A'])))
    violations = []
    if info['max_overlap_A'] > PHYSICAL_LIMITS['max_overlap_A']:
        violations.append('clash')
    if info['min_Co_A'] < PHYSICAL_LIMITS['min_Co_A']:
        violations.append('metal_collision')
    if info['max_heavy_bond_delta_A'] > PHYSICAL_LIMITS['max_heavy_bond_delta_A']:
        violations.append('bond')
    if info['strain_kcal'] > PHYSICAL_LIMITS['max_strain_kcal']:
        violations.append('strain')
    return dict(info, physical_pass=not violations, physical_violations=violations)


def measure_strain(space, coords):
    """Optimize explicit H with heavy atoms fixed for comparison across generators."""
    mol = Chem.Mol(space.graph)
    conf = Chem.Conformer(len(space.elements))
    for atom, xyz in enumerate(coords):
        conf.SetAtomPosition(atom, xyz)
    mol.AddConformer(conf)
    mol = Chem.AddHs(mol, addCoords=True)
    props = AllChem.MMFFGetMoleculeProperties(mol, mmffVariant='MMFF94s')
    ff = AllChem.MMFFGetMoleculeForceField(mol, props)
    for i in range(len(space.elements)):
        ff.AddFixedPoint(i)
    ff.Initialize()
    ff.Minimize(maxIts=300)
    return float(ff.CalcEnergy()) - space.free_energy


def chelate_geometry(space, coords, path):
    donors = coords[path[[0, -1]]]
    backbones = coords[path[[1, -2]]]
    co_vectors = donors - space.center
    co_distances = np.linalg.norm(co_vectors, axis=1)
    bite = float(angle(*co_vectors))
    approaches = angle(-co_vectors, backbones - donors)
    occupancy = float(np.degrees(np.arccos(np.clip(
        ((co_vectors / co_distances[:, None]) @ space.anchors.T).max(), -1.0, 1.0))))
    all_co_distances = np.linalg.norm(coords - space.center, axis=1)
    others = [i for i, (element, dist) in enumerate(zip(space.elements, all_co_distances, strict=True))
              if i not in (path[0], path[-1]) and dist <= {'N': 2.60, 'O': 2.60, 'S': 2.85}.get(element, 0)]
    controls = PHYSICAL_LIMITS
    passes = (controls['min_bite_deg'] <= bite <= controls['max_bite_deg'] and
              np.all((co_distances >= controls['min_Co_O_A']) &
                     (co_distances <= controls['max_Co_O_A'])) and
              np.all((approaches >= controls['min_Co_O_C_deg']) &
                     (approaches <= controls['max_Co_O_C_deg'])) and
              occupancy >= controls['min_occupied_site_angle_deg'] and not others)
    return dict(path_atom_indices=path.tolist(), co_o_distances_A=co_distances.tolist(),
                bite_deg=bite, co_o_c_deg=approaches.tolist(), occupied_site_angle_deg=occupancy,
                oo_distance_A=float(np.linalg.norm(donors[0] - donors[1])),
                extra_contact_atom_indices=others, chelate_pass=bool(passes))


def assess_candidate(space, coords):
    """Run the same physics diagnostics on a heavy-atom pose from either arm."""
    coords = np.asarray(coords, dtype=float)
    controls = physical(space, coords, measure_strain(space, coords))
    evaluated = [chelate_geometry(space, coords, path) for path in space.paths]
    metrics = min(evaluated, key=lambda item: (not item['chelate_pass'],
                                              max(item['co_o_distances_A'])))
    return dict(controls, **metrics, admissible_bidentate=controls['physical_pass'] and metrics['chelate_pass'])
