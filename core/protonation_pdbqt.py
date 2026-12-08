"""Preserve explicit protein protonation when exporting a rigid Vina receptor."""

from collections import defaultdict
from math import dist, fsum, isfinite
from pathlib import Path
from threading import Lock

from core.conversion_io import validate_prepared_pdbqt
from protonation_helper.records import (
    Atom, METAL_CUTOFFS, WATER, explicit_connections, nearest_parent, parse_atom, parse_input,
)


_CHARGE_LOCK = Lock()  # Open Babel registers one Gasteiger model instance per process.
_METALS = {"MG": "Mg", "CA": "Ca", "MN": "Mn", "FE": "Fe", "ZN": "Zn", "CU": "Cu", "CO": "Co"}
_DONOR_DISTANCES = {"N": 1.23, "O": 1.21, "S": 1.52}
_RECORD_PREFIXES = ("ATOM  ", "HETATM")
_BENZENE_CARBONS = frozenset("CG CD1 CD2 CE1 CE2 CZ".split())
_AROMATIC_CARBONS = {
    "HIS": frozenset("CG CD2 CE1".split()), "PHE": _BENZENE_CARBONS, "TYR": _BENZENE_CARBONS,
    "TRP": frozenset("CG CD1 CD2 CE2 CE3 CZ2 CZ3 CH2".split()),
}


def _site(atom: Atom) -> str:
    chain, seq, icode, residue = atom.residue
    return f"{residue} {chain.strip() or '-'}:{seq}{icode.strip()} {atom.name}"


def _validate_preserved_residues(report: dict, contacts: dict) -> None:
    for item in report.get("preserved_residues", ()):
        key = (item["chain"], item["seq"], item["icode"], item["name"])
        if set(item["reasons"]) <= {"metal_first_shell", "linked_nonprotein"} and key in contacts:
            continue
        reasons = ", ".join(item["reasons"])
        raise ValueError(f"Cannot verify the PDBQT state of {item['name']} "
                         f"{item['chain']}:{item['seq']}{item['icode'].strip()} ({reasons}). "
                         "Review the prepared PDB and protonation report.")


def _separate_ions(residues: dict) -> dict:
    ions = {}
    for atoms in residues.values():
        heavy = [atom for atom in atoms if not atom.hydrogen]
        first = atoms[0]
        if all(atom.protein for atom in atoms):
            continue
        if first.residue[-1] in WATER and len(heavy) == 1 and heavy[0].element == "O" and len(atoms) in (1, 3):
            continue
        if len(atoms) == 1 and first.element in _METALS:
            formal = first.line[78:80].strip()
            if formal in {"1+", "2+", "3+", "4+"}:
                ions[first.key] = (first, float(formal[0]), _METALS[first.element])
                continue
            raise ValueError(f"An explicit PDB formal charge is required for the ion {_site(first)}.")
        raise ValueError(f"No verified PDBQT parameterization for retained group {_site(first)}.")
    return ions


def _ion_contacts(ions: dict, atoms: tuple[Atom, ...]) -> dict:
    contacts = defaultdict(set)
    for ion, _, _ in ions.values():
        for protein in atoms:
            if (protein.protein and protein.element in _DONOR_DISTANCES
                    and dist(protein.xyz, ion.xyz) <= METAL_CUTOFFS[ion.element]):
                contacts[protein.residue].add(protein.name)
    return contacts


def _disulfides(selection):
    sulfur = {atom.key: atom for atom in selection.atoms if atom.element == "S" and atom.name == "SG"}
    for row in selection.lines:
        if row.startswith("SSBOND"):
            try:
                left = row[15], int(row[17:21]), row[21], row[11:14].strip(), "SG"
                right = row[29], int(row[31:35]), row[35:36] or " ", row[25:28].strip(), "SG"
            except (IndexError, ValueError) as exc:
                raise ValueError(f"Invalid disulfide declaration: {row.strip()}") from exc
            yield sulfur.get(left), sulfur.get(right)


def _check_explicit_bonds(ob, selection, indexed, ob_atoms, ions) -> None:
    indices = {source.key: index for index, source in indexed.items()}
    links = ((left, right) for _, left, right, _ in explicit_connections(selection))
    for left, right in (*links, *_disulfides(selection)):
        if left is None or right is None:
            raise ValueError("An explicit PDB connection has a missing endpoint.")
        if left.key in ions or right.key in ions:
            metal, donor = (left, right) if left.key in ions else (right, left)
            if donor.element not in _DONOR_DISTANCES or dist(metal.xyz, donor.xyz) > 3.0:
                raise ValueError(f"Cannot represent the explicit metal connection at {_site(donor)}.")
            continue
        i, j = indices[left.key], indices[right.key]
        perceived = any(neighbor.GetIdx() == j for neighbor in ob.OBAtomAtomIter(ob_atoms[i]))
        if left.residue == right.residue and perceived:
            continue
        peptide = left.protein and right.protein and {left.name, right.name} == {"C", "N"}
        disulfide = left.residue[-1] == right.residue[-1] == "CYS" and left.name == right.name == "SG"
        if not ((peptide or disulfide) and perceived):
            raise ValueError(f"No verified PDBQT parameterization for the bond {_site(left)} – {_site(right)}.")


def _read_molecule(ob, lines: tuple[str, ...], atoms: tuple[Atom, ...], ions: dict):
    ion_serials = {atom.serial for atom, _, _ in ions.values()}
    text = "\n".join(
        line for line in lines
        if line.startswith("TER") or (line.startswith(_RECORD_PREFIXES) and int(line[6:11]) not in ion_serials)
    ) + "\nEND\n"
    conversion = ob.OBConversion()
    mol = ob.OBMol()
    if not conversion.SetInFormat("pdb") or not conversion.ReadString(mol, text):
        raise ValueError("Open Babel could not interpret the protonated PDB.")
    source_atoms = tuple(atom for atom in atoms if atom.key not in ions)
    indexed = dict(enumerate(source_atoms, 1))
    ob_atoms = {atom.GetIdx(): atom for atom in ob.OBMolAtomIter(mol)}
    if len(ob_atoms) != len(indexed):
        raise ValueError("Open Babel changed the number of input atoms.")
    for index, atom in indexed.items():
        parsed = ob_atoms[index]
        element = ob.GetSymbol(parsed.GetAtomicNum()).upper()
        if (element != ("H" if atom.hydrogen else atom.element)
                or (parsed.GetX(), parsed.GetY(), parsed.GetZ()) != atom.xyz):
            raise ValueError(f"Open Babel changed the coordinates or element of {_site(atom)}.")
        parsed.SetImplicitHCount(0)
        parsed.SetFormalCharge(0)
        parsed.SetPartialCharge(0.0)
    return mol, indexed, ob_atoms


def _hydrogen_parents(ob, indexed: dict, ob_atoms: dict, residues: dict) -> dict[int, int]:
    parents = {}
    for index, source in indexed.items():
        if not source.hydrogen:
            continue
        neighbors = tuple(ob.OBAtomAtomIter(ob_atoms[index]))
        candidates = [atom for atom in residues[source.residue] if not atom.hydrogen]
        nearest = nearest_parent(source, candidates)
        if len(neighbors) != 1 or nearest is None or indexed[neighbors[0].GetIdx()] != nearest:
            raise ValueError(f"Unable to verify the hydrogen parent of {_site(source)}.")
        limit = _DONOR_DISTANCES.get(nearest.element)
        if limit is not None and dist(source.xyz, nearest.xyz) > limit:
            raise ValueError(f"Polar hydrogen {_site(source)} is too far from its parent for Vina typing.")
        if limit is None and nearest.element != "C":
            raise ValueError(f"Unsupported hydrogen parent {_site(nearest)}.")
        parents[index] = neighbors[0].GetIdx()
    return parents


def _initial_types(indexed: dict, ob_atoms: dict) -> dict[int, str]:
    kinds = {}
    for index, source in indexed.items():
        atom = ob_atoms[index]
        element = source.element
        if source.hydrogen:
            continue
        if element == "C":
            # A charged imidazole can defeat PDB bond-order perception in Open Babel.
            aromatic = source.name in _AROMATIC_CARBONS.get(source.residue[-1], ())
            if aromatic:
                atom.SetHyb(2)
            kinds[index] = "A" if aromatic else "C"
        elif element == "N":
            kinds[index] = "N"
        elif element == "O":
            kinds[index] = "OA"
        elif element == "S":
            kinds[index] = "SA" if atom.IsHbondAcceptor() else "S"
        else:
            raise ValueError(f"Unsupported protein element at {_site(source)}.")
    return kinds


def _acid(oxygens: tuple[int, int], counts: dict, kinds: dict, seeds: dict) -> None:
    total = sum(counts[index] for index in oxygens)
    if total > 1:
        raise ValueError("An acid group has more than one explicit hydroxyl hydrogen.")
    if total == 0:
        for index in oxygens:
            seeds[index] = -0.5  # Delocalized carboxylate, as in Open Babel's Gasteiger initialization.
    else:
        kinds[next(index for index in oxygens if counts[index])] = "O"


def _base(index: int, total: int, neutral_count: int, kinds: dict, seeds: dict) -> None:
    if total == neutral_count + 1:
        seeds[index] = 1.0
    elif total == neutral_count:
        kinds[index] = "NA"
    else:
        raise ValueError(f"Expected {neutral_count} or {neutral_count + 1} hydrogens on the amine.")


def _declared_charge(atom: Atom) -> int:
    text = atom.line[78:80].strip()
    if not text:
        return 0
    if len(text) != 2 or not text[0].isdigit() or text[1] not in "+-":
        raise ValueError(f"Invalid formal charge at {_site(atom)}.")
    return int(text[0]) * (-1 if text[1] == "-" else 1)


def _protected_acid(oxygens: tuple[int, int], counts: dict, bonds: dict) -> None:
    protons = sum(counts[index] for index in oxygens)
    declared = sum(_declared_charge(bonds[index][0]) for index in oxygens)
    if protons == 0 and declared != -1:
        raise ValueError("Missing hydroxyl H or declared carboxylate charge in a metal-contact residue.")
    if protons and declared:
        raise ValueError("Declared carboxylate charge conflicts with its explicit hydroxyl H.")


def _site_states(name: str, sites: dict, counts: dict, kinds: dict, seeds: dict, bonds: dict, protected: set) -> None:
    nitrogen = sites["N"]
    if not any(atom.name == "C" and atom.residue != bonds[nitrogen][0].residue
               for atom in bonds[nitrogen][1:]):
        _base(nitrogen, counts[nitrogen], 1 if name == "PRO" else 2, kinds, seeds)
    elif counts[nitrogen] != (0 if name == "PRO" else 1):
        raise ValueError("Unresolved backbone amide hydrogen count.")
    if "OXT" in sites:
        oxygens = (sites["O"], sites["OXT"])
        if protected & {"O", "OXT"}:
            _protected_acid(oxygens, counts, bonds)
        _acid(oxygens, counts, kinds, seeds)
    elif not any(atom.name == "N" and atom.residue != bonds[sites["C"]][0].residue
                 for atom in bonds[sites["C"]][1:]):
        raise ValueError("Unresolved C terminus. No OXT or following peptide bond.")
    if name in {"ASP", "GLU"}:
        names = ("OD1", "OD2") if name == "ASP" else ("OE1", "OE2")
        oxygens = (sites[names[0]], sites[names[1]])
        if protected:
            _protected_acid(oxygens, counts, bonds)
        _acid(oxygens, counts, kinds, seeds)
    elif name == "HIS":
        ring = (sites["ND1"], sites["NE2"])
        hydrogens = tuple(counts[index] for index in ring)
        if hydrogens not in {(1, 0), (0, 1), (1, 1)}:
            raise ValueError("Cannot verify the histidine tautomer from the explicit ring hydrogens.")
        for index in ring:
            kinds[index] = "N" if counts[index] else "NA"
            if sum(hydrogens) == 2:
                seeds[index] = 0.5
    elif name == "LYS":
        index = sites["NZ"]
        _base(index, counts[index], 2, kinds, seeds)
    elif name == "ARG":
        ring = (sites["NE"], sites["NH1"], sites["NH2"])
        deficits = tuple(limit - counts[index] for limit, index in zip((1, 2, 2), ring))
        if deficits == (0, 0, 0):
            seeds[sites["CZ"]] = 1.0
        elif min(deficits) == 0 and sum(deficits) == 1:
            kinds[ring[deficits.index(1)]] = "NA"
        else:
            raise ValueError("Cannot verify the arginine guanidinium hydrogen count.")
    elif name in {"CYS", "TYR"}:
        index = sites["SG" if name == "CYS" else "OH"]
        disulfide = name == "CYS" and any(atom.element == "S" for atom in bonds[index][1:])
        if not disulfide and counts[index] == 0:
            if protected and _declared_charge(bonds[index][0]) != -1:
                raise ValueError("Missing polar H or declared anionic charge in a metal-contact residue.")
            seeds[index] = -1.0
    elif name in {"SER", "THR"}:
        index = sites["OG" if name == "SER" else "OG1"]
        if counts[index] == 0:
            if not protected or _declared_charge(bonds[index][0]) != -1:
                raise ValueError("Missing hydroxyl H or declared anionic charge.")
            seeds[index] = -1.0
    elif name in {"ASN", "GLN", "TRP"}:
        nitrogen, count = {"ASN": ("ND2", 2), "GLN": ("NE2", 2), "TRP": ("NE1", 1)}[name]
        if counts[sites[nitrogen]] != count:
            raise ValueError("Missing explicit polar hydrogens on the side-chain nitrogen.")


def _typing_and_seeds(ob, indexed: dict, ob_atoms: dict, parents: dict, contacts: dict) -> tuple[dict, dict]:
    sites = defaultdict(dict)
    counts = defaultdict(int)
    for index in parents.values():
        counts[index] += 1
    kinds = _initial_types(indexed, ob_atoms)
    bonds = {}
    for index, atom in indexed.items():
        if atom.protein and not atom.hydrogen:
            sites[atom.residue][atom.name] = index
            bonds[index] = (atom, *(indexed[neighbor.GetIdx()] for neighbor in ob.OBAtomAtomIter(ob_atoms[index])))
    seeds: dict[int, float] = {}
    for residue, atoms in sites.items():
        try:
            _site_states(residue[-1], atoms, counts, kinds, seeds, bonds, contacts.get(residue, set()))
        except (KeyError, ValueError) as exc:
            first = indexed[next(iter(atoms.values()))]
            raise ValueError(f"Cannot verify protonation at {_site(first)}: {exc}") from exc
    return kinds, seeds


def _charges(ob, mol, ob_atoms: dict, seeds: dict) -> dict[int, float]:
    for index, charge in seeds.items():
        atom = ob_atoms[index]
        if charge.is_integer():
            atom.SetFormalCharge(int(charge))
        atom.SetPartialCharge(charge)
    with _CHARGE_LOCK:
        model = ob.OBChargeModel.FindType("gasteiger")
        if model is None or not model.ComputeCharges(mol):
            raise ValueError("Open Babel could not assign Gasteiger charges to this protonation state.")
        charges = {index: atom.GetPartialCharge() for index, atom in ob_atoms.items()}
    if any(not isfinite(q) or abs(q) >= 10 for q in charges.values()):
        raise ValueError("Open Babel produced non-finite or unrepresentable partial charges.")
    if abs(fsum(charges.values()) - fsum(seeds.values())) > 1e-6:
        raise ValueError("Open Babel did not conserve the formal charge of the protonation state.")
    return charges


def _validate_output(path: Path, expected: dict, formal_charge: float) -> float:
    validate_prepared_pdbqt(path, "receptor")
    printed = {}
    for row in path.read_text(encoding="ascii").splitlines():
        if row.startswith(_RECORD_PREFIXES):
            atom = parse_atom(row[:66] + " " * 10 + " C")
            if atom.key in printed or atom.key not in expected:
                raise ValueError(f"Unexpected or duplicate atom in PDBQT: {_site(atom)}.")
            source, charge, kind = expected[atom.key]
            if atom.xyz != source.xyz or atom.line[:6] != source.line[:6] or row[77:].strip() != kind:
                raise ValueError(f"PDBQT changed the coordinates, molecule record, or type of {_site(atom)}.")
            printed[atom.key] = float(row[70:76])
            if abs(printed[atom.key] - charge) > 0.0005 + 1e-8:
                raise ValueError(f"PDBQT changed the assigned charge of {_site(atom)}.")
    if printed.keys() != expected.keys():
        raise ValueError("PDBQT lost heavy atoms or polar hydrogens.")
    net_charge = fsum(printed.values())
    if abs(net_charge - formal_charge) > len(printed) * 0.0005 + 1e-6:
        raise ValueError("PDBQT does not conserve charge within fixed-column rounding precision.")
    return net_charge


def write_protonation_preserving_pdbqt(source: Path, target: Path, *, report: dict) -> dict:
    """Write a staged rigid receptor, with polar H kept and carbon H merged."""
    selection = parse_input(source.read_text(encoding="utf-8"))
    if selection.model_count != 1 or selection.altlocs:
        raise ValueError("Expected one prepared model without alternate conformations.")
    residues = defaultdict(list)
    for atom in selection.atoms:
        residues[atom.residue].append(atom)
    ions = _separate_ions(residues)
    contacts = _ion_contacts(ions, selection.atoms)
    _validate_preserved_residues(report, contacts)
    from openbabel import openbabel as ob

    mol, indexed, ob_atoms = _read_molecule(ob, selection.lines, selection.atoms, ions)
    _check_explicit_bonds(ob, selection, indexed, ob_atoms, ions)
    parents = _hydrogen_parents(ob, indexed, ob_atoms, residues)
    kinds, seeds = _typing_and_seeds(ob, indexed, ob_atoms, parents, contacts)
    charges = _charges(ob, mol, ob_atoms, seeds)
    for hydrogen, parent in parents.items():
        if indexed[parent].element == "C":
            charges[parent] += charges[hydrogen]
        else:
            kinds[hydrogen] = "HD"
    expected = {indexed[index].key: (indexed[index], charges[index], kind) for index, kind in kinds.items()}
    expected.update(ions)
    formal_charge = fsum(seeds.values()) + fsum(q for _, q, _ in ions.values())
    rows = [f"{atom.line[:66]:66s}    {charge:6.3f} {kind}" for atom, charge, kind in
            sorted(expected.values(), key=lambda item: item[0].pos)]
    target.write_text("\n".join(rows) + "\n", encoding="ascii")
    net_charge = _validate_output(target, expected, formal_charge)
    return {
        "engine": "Open Babel Gasteiger with explicit protonation states",
        "openbabel_version": ob.OBReleaseVersion(),
        "total_formal_charge": int(formal_charge),
        "total_pdbqt_charge": round(net_charge, 3),
        "heavy_atoms": len(expected) - sum(kind == "HD" for kind in kinds.values()),
        "polar_hydrogens": sum(kind == "HD" for kind in kinds.values()),
        "metal_ions_as_fixed_point_charges": len(ions),
        "validated_metal_contact_residues": len(contacts),
        "metal_model": "Fixed point charges; coordination polarization is outside this model." if ions else None,
    }
