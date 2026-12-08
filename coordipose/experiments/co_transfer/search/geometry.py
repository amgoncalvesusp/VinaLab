"""Build a cobalt search context from an independent ligand graph and receptor."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path

import numpy as np
from rdkit import Chem
from rdkit.Chem import AllChem
from scipy.spatial import cKDTree

from coordipose.experiments.co100.search.geometry import (
    CHELATE,
    RECEPTOR_ELEMENT,
    Space,
    embed,
)
from coordipose.experiments.co100.search.geometry import RADIUS as CO100_RADII
from coordipose.experiments.d18.polar import parse_atoms
from coordipose.experiments.d4.native.geometry import vacancies
from coordipose.experiments.d5.guided.generate import _render
from coordipose.experiments.d5.guided.geometry import directions, unit


EXTRA_ELEMENTS = {"B": "B", "Cl": "Cl", "Br": "Br", "I": "I", "P": "P"}
ATOM_TYPES = {**RECEPTOR_ELEMENT, **EXTRA_ELEMENTS}
RADII = {
    **CO100_RADII,
    **{e: Chem.GetPeriodicTable().GetRvdw(e) for e in EXTRA_ELEMENTS},
}
OXYGEN = Chem.MolFromSmarts("[#8;+0,-1;!$([OH]-[C,S,P](=[O,S]));!$([#8]~[#8])]~[#6]")
HYDROGEN_TYPES = {"H", "HD", "HS"}


class SearchInapplicable(ValueError):
    def __init__(self, stage, reason, **diagnostics):
        super().__init__(reason)
        self.stage = stage
        self.diagnostics = diagnostics


@dataclass(frozen=True)
class PreparedLigand:
    graph: Chem.Mol
    template: bytes
    line_indices: tuple
    elements: tuple
    hydrogen_lines: tuple


@dataclass(frozen=True)
class TransferSpace(Space):
    hydrogen_lines: tuple
    ortho_aryl_paths: tuple
    shell_method: str
    receptor_contacts: tuple

    def body(self, coords):
        if not self.hydrogen_lines:
            return super().body(coords)
        heavy_by_line = iter(coords[list(self.line_indices)])
        all_coords, protons = hydrogen_positions(self.graph, coords)
        hydrogen_by_line = {
            line: all_coords[protons[parent][slot]] for line, parent, slot in self.hydrogen_lines
        }
        output = [hydrogen_by_line[i] if i in hydrogen_by_line else next(heavy_by_line)
                  for i in range(len(self.line_indices) + len(self.hydrogen_lines))]
        return _render(self.template, output)

    def summary(self):
        return dict(
            formal_charge=Chem.GetFormalCharge(self.graph),
            path_atom_indices=[list(path) for path in self.paths],
            aryl_torsion_paths=[list(path) for path in self.ortho_aryl_paths],
            shell_method=self.shell_method,
            receptor_contacts=list(self.receptor_contacts),
            center_xyz_A=self.center.tolist(),
            vacancy_vectors=self.vacancies.tolist(),
        )


def graph_paths(graph):
    """Enumerate distinct O–C–C–O and O–C–C–C–O chelation hypotheses."""
    donors = sorted({i for i, _ in graph.GetSubstructMatches(OXYGEN)
                     if graph.GetAtomWithIdx(i).GetDegree() <= 2})
    paths = (Chem.GetShortestPath(graph, i, j) for i, j in combinations(donors, 2))
    return tuple(path for path in paths if len(path) in (4, 5) and
                 all(graph.GetAtomWithIdx(i).GetAtomicNum() == 6 for i in path[1:-1]))


def remarks(block, prefix):
    values = [int(part) for line in block.splitlines() if line.startswith(prefix)
              for part in line[len(prefix):].split()]
    return tuple(zip(values[::2], values[1::2], strict=True))


def hydrogen_mapping(graph, template, atoms, heavy_index):
    smiles_to_serial = dict(remarks(template, b"REMARK SMILES IDX"))
    parents = dict(reversed(pair) for pair in remarks(template, b"REMARK H PARENT"))
    slots = Counter()
    mapped = []
    for line, atom in enumerate(atoms):
        if atom.kind not in HYDROGEN_TYPES:
            continue
        parent = heavy_index.get(smiles_to_serial.get(parents.get(atom.serial)))
        if parent is None or slots[parent] >= graph.GetAtomWithIdx(parent).GetTotalNumHs():
            raise ValueError("PDBQT hydrogen parent disagrees with the ligand graph")
        mapped.append((line, parent, slots[parent]))
        slots[parent] += 1
    return tuple(mapped)


def graph_and_template(case_dir):
    graph = Chem.MolFromMolFile(str(case_dir / "ligand.sdf"), removeHs=True)
    if graph is None or len(Chem.GetMolFrags(graph)) != 1:
        raise ValueError("Expected one sanitizable connected ligand")
    graph.RemoveAllConformers()
    template = (case_dir / "ligand.pdbqt").read_bytes()
    if any(line.startswith((b"MODEL", b"ENDMDL")) for line in template.splitlines()):
        raise ValueError("Expected a single prepared starting PDBQT document")
    raw_index = remarks(template, b"REMARK INDEX MAP")
    index = {serial: i - 1 for i, serial in raw_index}
    atoms = parse_atoms(template)
    if len(index) != len(raw_index) or len({atom.serial for atom in atoms}) != len(atoms):
        raise ValueError("Duplicate PDBQT atom serials in map or coordinates")
    heavy = tuple(atom for atom in atoms if atom.kind not in HYDROGEN_TYPES)
    line_indices = tuple(index.get(atom.serial, -1) for atom in heavy)
    elements = tuple(atom.GetSymbol() for atom in graph.GetAtoms())
    if (sorted(line_indices) != list(range(len(elements))) or
            any(ATOM_TYPES.get(atom.kind) != elements[i]
                for atom, i in zip(heavy, line_indices, strict=True))):
        raise ValueError("PDBQT heavy atom map disagrees with the ligand graph")
    hydrogen_lines = hydrogen_mapping(graph, template, atoms, index)
    return PreparedLigand(graph, template, line_indices, elements, hydrogen_lines)


def pose_forcefield(graph, coords):
    mol = Chem.Mol(graph)
    conf = Chem.Conformer(len(coords))
    for index, xyz in enumerate(coords):
        conf.SetAtomPosition(index, xyz)
    mol.AddConformer(conf)
    mol = Chem.AddHs(mol, addCoords=True)
    props = AllChem.MMFFGetMoleculeProperties(mol, mmffVariant="MMFF94s")
    ff = AllChem.MMFFGetMoleculeForceField(mol, props)
    for index in range(len(coords)):
        ff.AddFixedPoint(index)
    ff.Initialize()
    return mol, ff


def hydrogen_positions(graph, coords):
    mol, ff = pose_forcefield(graph, coords)
    ff.Minimize(maxIts=300)
    attached = defaultdict(list)
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() == 1:
            attached[atom.GetNeighbors()[0].GetIdx()].append(atom.GetIdx())
    return mol.GetConformer().GetPositions(), attached


def fit_shell(anchors):
    if not 2 <= len(anchors) <= 4:
        raise SearchInapplicable("receptor_shell", f"Found {len(anchors)} receptor donors; expected 2–4")
    fitted = vacancies(anchors)
    if len(fitted):
        if not any(abs(a @ b) < 0.55 for a, b in combinations(fitted, 2)):
            raise SearchInapplicable("receptor_shell", "Fitted octahedral vacancies are opposite")
        return np.array(sorted(map(tuple, np.round(fitted, 9)))), "octahedral_fit"
    available = directions("Co", anchors)
    if not any(abs(a @ b) < 0.55 for a, b in combinations(available, 2)):
        raise SearchInapplicable("receptor_shell", "No adjacent receptor-derived open directions")
    return available, "receptor_direction_sampling"


def tree(atoms):
    return cKDTree(np.array([atom.xyz for atom in atoms]).reshape(-1, 3))


def aryl_linked_paths(graph):
    usable = []
    for path in graph.GetSubstructMatches(CHELATE, uniquify=False):
        parent = graph.GetAtomWithIdx(path[1])
        aryl = next((atom for atom in parent.GetNeighbors() if atom.GetIsAromatic()), None)
        if aryl is None:
            continue
        bond = graph.GetBondBetweenAtoms(path[1], aryl.GetIdx())
        if bond.GetBondType() == Chem.BondType.SINGLE and not bond.IsInRing():
            usable.append(path)
    return tuple(usable)


def load_context(case_dir):
    case_dir = Path(case_dir)
    prepared = graph_and_template(case_dir)
    paths = graph_paths(prepared.graph)
    if not paths:
        raise SearchInapplicable("ligand_graph", "No eligible O,O pair in the ligand graph")
    if not AllChem.MMFFHasAllMoleculeParams(Chem.AddHs(prepared.graph)):
        raise SearchInapplicable("ligand_forcefield", "Ligand has no complete MMFF94s typing",
                                 path_atom_indices=paths)
    receptor = parse_atoms((case_dir / "receptor.pdbqt").read_bytes())
    cobalt = [a for a in receptor if a.kind.upper() == "CO"]
    if len(cobalt) != 1:
        raise SearchInapplicable("receptor_shell", "Expected one cobalt in receptor PDBQT")
    center = np.array(cobalt[0].xyz)
    nearby = [a for a in receptor if a.kind in ATOM_TYPES and
              np.linalg.norm(np.asarray(a.xyz) - center) <= 19.0]
    anchors = [a for a in nearby if a.kind in ("N", "NA", "O", "OA") and
               np.linalg.norm(np.asarray(a.xyz) - center) <= 2.60]
    contacts = tuple(dict(serial=a.serial, type=a.kind,
                          distance_A=float(np.linalg.norm(np.asarray(a.xyz) - center)))
                     for a in anchors)
    try:
        axes, shell_method = fit_shell(np.array([unit(np.asarray(a.xyz) - center) for a in anchors]))
    except SearchInapplicable as error:
        raise SearchInapplicable(error.stage, str(error), receptor_contacts=contacts,
                                 path_atom_indices=paths) from error
    if len(nearby) < 4:
        raise SearchInapplicable("receptor_shell", "Receptor field requires at least four heavy atoms")
    donors = tree(a for a in receptor if a.kind == "HD")
    polar = [a for a in nearby if ATOM_TYPES[a.kind] in ("N", "O") and donors.query(a.xyz)[0] <= 1.2]
    graph = prepared.graph
    bonds = np.array([(b.GetBeginAtomIdx(), b.GetEndAtomIdx()) for b in graph.GetBonds()])
    mol, ids, energies = embed(graph, 271279, 32)
    free = mol.GetConformer(ids[int(np.argmin(energies))]).GetPositions()
    return TransferSpace(
        graph=graph, template=prepared.template, line_indices=prepared.line_indices,
        elements=prepared.elements, paths=paths,
        permutations=graph.GetSubstructMatches(graph, uniquify=False, useChirality=True),
        center=center, anchors=np.array([unit(np.asarray(a.xyz) - center) for a in anchors]),
        vacancies=axes, pocket=tree(nearby), pocket_radii=np.array([RADII[ATOM_TYPES[a.kind]] for a in nearby]),
        ligand_radii=np.array([RADII[element] for element in prepared.elements]),
        hydrophobic=tree(a for a in nearby if a.kind in ("A", "C", "F")),
        polar_donors=tree(polar), bonds=bonds,
        reference_bonds=np.linalg.norm(free[bonds[:, 0]] - free[bonds[:, 1]], axis=1),
        free_energy=min(energies), hydrogen_lines=prepared.hydrogen_lines,
        ortho_aryl_paths=aryl_linked_paths(graph), shell_method=shell_method, receptor_contacts=contacts,
    )
