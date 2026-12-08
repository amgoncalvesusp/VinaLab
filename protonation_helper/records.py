"""PDB fixed-column selection and geometry for protein protonation."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from math import dist, isfinite
from typing import Collection


STANDARD = frozenset("ALA ARG ASN ASP CYS GLN GLU GLY HIS ILE LEU LYS MET PHE PRO SER THR TRP TYR VAL".split())
WATER = frozenset({"HOH", "WAT", "DOD", "H2O"})
METAL_CUTOFFS = {"CA": 3.0, "NA": 3.0, "K": 3.4, **dict.fromkeys(
    "MG MN FE CO NI CU ZN CD HG MO W V CR SR BA AL AG PT AU PB RU RH PD U GD YB TB".split(), 2.8,
)}
POLAR = frozenset({"N", "O", "S", "SE"})


@dataclass(frozen=True)
class Atom:
    line: str
    pos: int
    serial: int
    element: str
    xyz: tuple[float, float, float]

    @property
    def name(self) -> str:
        return self.line[12:16].strip()

    @property
    def residue(self) -> tuple[str, int, str, str]:
        return self.line[21], int(self.line[22:26]), self.line[26], self.line[17:20].strip()

    @property
    def key(self) -> tuple[str, int, str, str, str]:
        return (*self.residue, self.name)

    @property
    def hydrogen(self) -> bool:
        return self.element in {"H", "D"}

    @property
    def protein(self) -> bool:
        return self.line.startswith("ATOM  ") and self.residue[-1] in STANDARD

    @property
    def altloc(self) -> str:
        return self.line[16]


def describe_residue(key) -> dict:
    chain, seq, icode, name = key[:4]
    return {"chain": chain, "seq": seq, "icode": icode, "name": name}


def parse_atom(line: str, pos: int = 0) -> Atom:
    """Read fixed coordinates and reject malformed or unrepresentable atoms."""
    try:
        serial = int(line[6:11])
        int(line[22:26])
        xyz = tuple(float(line[i:i + 8]) for i in (30, 38, 46))
    except (ValueError, IndexError) as exc:
        raise ValueError(f"Invalid PDB atom record on line {pos + 1}.") from exc
    if any(not isfinite(coordinate) for coordinate in xyz):
        raise ValueError(f"Non-finite PDB atom coordinates on line {pos + 1}.")
    if not line[12:16].strip() or not line[17:20].strip() or not 1 <= serial <= 99999:
        raise ValueError(f"Missing or invalid PDB atom identity on line {pos + 1}.")
    element = line[76:78].strip().upper()
    if not element:
        letters = "".join(letter for letter in line[12:16].upper() if letter.isalpha())
        if not letters:
            raise ValueError(f"Missing PDB atom element on line {pos + 1}.")
        protein = line.startswith("ATOM  ") and line[17:20] in STANDARD
        element = letters[0] if protein or line[12] == " " or line[12].isdigit() else letters[:2]
    if not element.isascii() or not element.isalpha() or len(element) > 2:
        raise ValueError(f"Invalid PDB atom element on line {pos + 1}.")
    return Atom(line, pos, serial, element, xyz)


@dataclass(frozen=True)
class Selection:
    lines: tuple[str, ...]
    atoms: tuple[Atom, ...]
    altlocs: tuple[dict, ...]
    model_count: int
    removed_chain: int
    removed_hetero: int


def _occupancy(atom: Atom) -> float:
    try:
        occupancy = float(atom.line[54:60].strip() or "1")
        if not isfinite(occupancy) or not 0 <= occupancy <= 1:
            raise ValueError
    except ValueError as exc:
        raise ValueError(f"Invalid alternate-location occupancy on line {atom.pos + 1}.") from exc
    return occupancy


def _resolve_altlocs(atoms: tuple[Atom, ...]) -> tuple[tuple[Atom, ...], tuple[dict, ...]]:
    by_position = defaultdict(list)
    for atom in atoms:
        by_position[(atom.line[:6], *atom.residue[:3])].append(atom)
    selected = []
    decisions = []
    for rows in by_position.values():
        # Consider residue name together with altloc for alternate residue identities.
        alternatives = defaultdict(list)
        for atom in rows:
            if atom.altloc != " ":
                alternatives[(atom.altloc, atom.residue[-1])].append(atom)
        if not alternatives:
            selected.extend(rows)
            continue
        ranked = sorted(alternatives, key=lambda variant: (
            -sum(map(_occupancy, alternatives[variant])) / len(alternatives[variant]),
            variant[0] != "A", variant,
        ))
        conformer, resname = ranked[0]
        selected_atoms = alternatives[ranked[0]]
        variant_names = {atom.name for atom in selected_atoms}
        shared = [atom for atom in rows if atom.altloc == " " and atom.residue[-1] == resname
                  and atom.name not in variant_names]
        selected.extend((*shared, *(replace(atom, line=atom.line[:16] + " " + atom.line[17:])
                                    for atom in selected_atoms)))
        decisions.append({**describe_residue(selected_atoms[0].residue), "selected": conformer,
                          "alternatives": [f"{name}:{altloc}" for altloc, name in ranked]})
    return tuple(sorted(selected, key=lambda atom: atom.pos)), tuple(decisions)


def parse_input(text: str, *, chain: str | None = None, strip_hetero: bool = False,
                keep_residues: Collection[str] = ()) -> Selection:
    """Filter the first model and resolve alternate conformations per residue."""
    lines = tuple(text.splitlines())
    starts = [pos for pos, row in enumerate(lines) if row.startswith("MODEL ")]
    start = starts[0] + 1 if starts else 0
    end = next((pos for pos in range(start, len(lines)) if lines[pos].startswith("ENDMDL")), len(lines))
    if starts and end >= (starts[1] if len(starts) > 1 else len(lines)):
        raise ValueError("The first PDB MODEL is missing its ENDMDL record.")
    removed_chain = removed_hetero = 0
    atoms = []
    allowed = {name.upper() for name in keep_residues}
    for pos in range(start, end):
        line = lines[pos]
        if not line.startswith(("ATOM  ", "HETATM")):
            continue
        if chain is not None and line[21:22] != chain:
            removed_chain += 1
        elif strip_hetero and line.startswith("HETATM") and line[17:20].strip().upper() not in allowed:
            removed_hetero += 1
        else:
            atoms.append(parse_atom(line, pos))
    selected, decisions = _resolve_altlocs(tuple(atoms))
    if not any(atom.protein and not atom.hydrogen for atom in selected):
        raise ValueError("The selection has no standard protein heavy atoms.")
    if len({atom.serial for atom in selected}) != len(selected) or len({atom.key for atom in selected}) != len(selected):
        raise ValueError("The selected PDB has duplicate atom identities or serials.")
    return Selection(lines, selected, decisions, len(starts) or 1, removed_chain, removed_hetero)


def nearest_parent(hydrogen: Atom, heavy_atoms: Collection[Atom]) -> Atom | None:
    """Find an existing covalently close heavy parent within the same residue."""
    distances = sorted((dist(hydrogen.xyz, atom.xyz), atom.name, atom) for atom in heavy_atoms)
    if not distances or not 0.6 <= distances[0][0] <= 1.55:
        return None
    return distances[0][2]


def _atom_link_key(line, offset):
    return (line[offset + 9], int(line[offset + 10:offset + 14]), line[offset + 14],
            line[offset + 5:offset + 8].strip(), line[offset:offset + 4].strip())


def explicit_connections(selection: Selection):
    """Yield in-file atom connections, including links with a filtered endpoint."""
    atoms = {atom.serial: atom for atom in selection.atoms}
    by_key = {atom.key: atom for atom in atoms.values()}
    for row in selection.lines:
        try:
            if row.startswith("LINK  "):
                left, right = (_atom_link_key(row, offset) for offset in (12, 42))
                atoms_at_link = by_key.get(left), by_key.get(right)
                if any(atom is not None and row[offset] != " " and selection.lines[atom.pos][16] != row[offset]
                       for atom, offset in zip(atoms_at_link, (16, 46))):
                    continue
                yield row, *atoms_at_link, (left, right)
            elif row.startswith("CONECT"):
                refs = [int(row[i:i + 5]) for i in range(6, len(row.rstrip()), 5)]
                for serial in refs[1:]:
                    yield row, atoms.get(refs[0]), atoms.get(serial), ()
        except (IndexError, ValueError) as exc:
            raise ValueError(f"Invalid PDB connectivity record: {row.strip()}") from exc
