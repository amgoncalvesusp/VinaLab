"""Calculate empirical protein pKa values and project hydrogen coordinates."""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import ExitStack
from dataclasses import dataclass
from importlib.metadata import version
from math import dist, isfinite
from pathlib import Path
from string import ascii_letters, digits
from unittest.mock import patch
from xml.etree import ElementTree

from protonation_helper import PROTOCOL
from protonation_helper.records import (
    METAL_CUTOFFS, POLAR, STANDARD, WATER, Atom, Selection, describe_residue, explicit_connections,
    nearest_parent, parse_atom,
)


FORCE_FIELD = "PARSE"
BACKBONE = frozenset({"N", "CA", "C", "O", "OXT", "OT1", "OT2", "O1", "O2"})
TERMINAL_OXYGENS = frozenset({"O", "OXT", "OT1", "OT2", "O1", "O2"})
PEPTIDE_CUTOFF = 1.7  # Å, the PDB2PQR peptide-bond cutoff.


def helper_info() -> dict:
    return {"protocol": PROTOCOL, "pdb2pqr": version("pdb2pqr"), "propka": version("propka")}


def _groups(atoms):
    grouped = defaultdict(list)
    for atom in atoms:
        grouped[atom.residue].append(atom)
    return grouped


def _segments(selection):
    protein = _groups(atom for atom in selection.atoms if atom.protein and not atom.hydrogen)
    ter_after = {positions[-1] for positions in _ter_positions(selection) if positions}
    segments = []
    gaps = []
    previous = None
    for residue, atoms in protein.items():
        if previous is None or residue[0] != previous[0] or previous in ter_after:
            segments.append([])
        else:
            left = next((atom for atom in protein[previous] if atom.name == "C"), None)
            right = next((atom for atom in atoms if atom.name == "N"), None)
            spacing = dist(left.xyz, right.xyz) if left and right else None
            if spacing is None or spacing > PEPTIDE_CUTOFF:
                gaps.append({"before": describe_residue(previous), "after": describe_residue(residue),
                             "distance_A": round(spacing, 3) if spacing is not None else None})
        segments[-1].append(residue)
        previous = residue
    return protein, segments, gaps


def _ter_positions(selection):
    """Identify standard polymer positions preceding explicit TER records."""
    current = []
    ends = []
    selected = {atom.pos: atom for atom in selection.atoms if atom.protein}
    for pos, line in enumerate(selection.lines):
        if pos in selected:
            current.append(selected[pos].residue)
        elif line.startswith(("TER", "ENDMDL")):
            ends.append(current)
            current = []
    return ends


def _read_model_input(selection, directory):
    protein, segments, gaps = _segments(selection)
    if len(segments) > len(ascii_letters + digits):
        raise ValueError("Too many independent protein segments for the PDB modeling format.")
    lines = []
    identities = {}
    for chain, segment in zip(ascii_letters + digits, segments):
        for residue in segment:
            identities[(chain, *residue[1:])] = residue
            for atom in protein[residue]:
                # Use canonical atom fields in the modeling copy only.
                suffix = atom.line[54:66].ljust(12)
                lines.append(f"{atom.line[:21]}{chain}{atom.line[22:54]}{suffix}{'':10}{atom.element:>2}")
        lines.append("TER")
    path = directory / "protein.pdb"
    _write_pdb(path, lines)
    return path, identities, gaps


def _write_pdb(path, lines):
    path.write_text("\n".join([*lines, "END", ""]), encoding="ascii", newline="\n")


def _hydroxyl_definitions(hydrogens, io, directory):
    # Prevent heavy-atom flips. This upstream optimizer only reorients hydroxyl H.
    tree = ElementTree.parse(io.test_dat_file(hydrogens.HYD_DEF_PATH))
    for definition in tuple(tree.getroot()):
        if definition.findtext("opttype") != "Alcoholic":
            tree.getroot().remove(definition)
    output = directory / "hydroxyl_definitions.xml"
    tree.write(output, encoding="utf-8")
    return output


def _run_backend(path, directory, ph):
    from pdb2pqr import hydrogens, io, main

    definitions = _hydroxyl_definitions(hydrogens, io, directory)
    modeled_path = directory / "modeled.pdb"
    options = [f"--ff={FORCE_FIELD}", "--nodebump", "--keep-chain", "--titration-state-method=propka",
               f"--with-ph={ph}", f"--pdb-output={modeled_path}", path, directory / "modeled.pqr"]
    handler = hydrogens.create_handler(str(definitions))
    run_propka = main.run_propka

    def include_termini(args, molecule):
        rows, text = run_propka(args, molecule)
        return _terminus_keys(rows), text

    with ExitStack() as stack:
        stack.enter_context(patch.object(hydrogens, "create_handler", return_value=handler))
        stack.enter_context(patch.object(main, "run_propka", side_effect=include_termini))
        missed, pkas, molecule = main.run_pdb2pqr(options)
    if not molecule.atoms or not pkas:
        raise ValueError("PDB2PQR/PROPKA returned no usable protein or pKa data.")
    lines = modeled_path.read_text(encoding="ascii").splitlines()
    atoms = tuple(parse_atom(line, pos) for pos, line in enumerate(lines) if line.startswith("ATOM  "))
    return atoms, pkas, {((atom.chain_id or " "), atom.res_seq, atom.ins_code or " ", atom.res_name)
                          for atom in missed}


def _terminus_keys(rows):
    # PDB2PQR 3.8.0 filters PROPKA rows by the start of the group label.
    # Its terminal patcher needs the N+/C- group key instead of the residue name.
    return [{**row, "res_name": row["group_label"][:2]} if row["group_label"][:2] in {"N+", "C-"} else row
            for row in rows]


def _protected(selection):
    protein = tuple(atom for atom in selection.atoms if atom.protein and not atom.hydrogen)
    metals = tuple(atom for atom in selection.atoms if not atom.protein and atom.element in METAL_CUTOFFS)
    shell = []
    reasons = defaultdict(set)
    sites = defaultdict(set)
    for center in metals:
        cutoff = METAL_CUTOFFS[center.element]
        for atom in protein:
            if atom.element not in POLAR:
                continue
            spacing = dist(atom.xyz, center.xyz)
            if spacing <= cutoff:
                shell.append({"metal": {**describe_residue(center.residue), "atom": center.name,
                                         "element": center.element, "serial": center.serial},
                              "protein": {**describe_residue(atom.residue), "atom": atom.name,
                                          "serial": atom.serial},
                              "distance_A": round(spacing, 3), "cutoff_A": cutoff})
                reasons[atom.residue].add("metal_first_shell")
                sites[atom.residue].add(atom.name)
    for _, left, right, identities in explicit_connections(selection):
        for index, (atom, partner) in enumerate(((left, right), (right, left))):
            other_name = identities[1 - index][3] if identities else None
            nonprotein = partner is not None and not partner.protein or (
                partner is None and other_name is not None and other_name not in STANDARD
            )
            if atom and atom.protein and nonprotein:
                reasons[atom.residue].add("linked_nonprotein")
                sites[atom.residue].add(atom.name)
    return metals, shell, reasons, sites


def _relate_model(selection, modeled, identities, missed, reasons):
    output_model = defaultdict(list)
    for atom in modeled:
        original = identities.get(atom.residue)
        if original is None:
            raise ValueError(f"PDB2PQR changed protein residue identity: {atom.residue}.")
        output_model[original].append(atom)
    original_atoms = _groups(atom for atom in selection.atoms if atom.protein)
    repaired = []
    for residue, atoms in original_atoms.items():
        expected = {(atom.element, atom.xyz): atom for atom in atoms if not atom.hydrogen}
        observed = {(atom.element, atom.xyz): atom for atom in output_model[residue] if not atom.hydrogen}
        missing = [atom.name for key, atom in expected.items() if key not in observed]
        added = [atom.name for key, atom in observed.items() if key not in expected]
        if missing or added:
            repaired.append({**describe_residue(residue), "added_atoms": added, "unmatched_atoms": missing})
            if missing or any(atom not in {"OXT", "OT2"} for atom in added):
                reasons[residue].add("heavy_repair_excluded")
    for modeled_residue in missed:
        if modeled_residue in identities:
            reasons[identities[modeled_residue]].add("pdb2pqr_unparameterized")
    return original_atoms, output_model, repaired


@dataclass(frozen=True)
class Projection:
    previous: tuple[Atom, ...]
    predicted: tuple[tuple[Atom, str], ...]
    counts: dict[str, int]


def _transfer(residue, original, modeled, reasons, sites, gaps):
    old_heavy = tuple(atom for atom in original if not atom.hydrogen)
    new_heavy = tuple(atom for atom in modeled if not atom.hydrogen)
    present = {(atom.element, atom.xyz): atom for atom in old_heavy}
    excluded = {"heavy_repair_excluded", "pdb2pqr_unparameterized"} & reasons.get(residue, set())
    fixed_sites = sites.get(residue, set())
    if TERMINAL_OXYGENS & fixed_sites and any(atom.name in {"OXT", "OT2", "O2"} for atom in old_heavy):
        fixed_sites = fixed_sites | TERMINAL_OXYGENS

    def fixed(parent):
        if excluded:
            return True
        if parent is None:
            return residue in reasons or residue in gaps
        return parent.name in fixed_sites or (
            residue in gaps if parent.name in BACKBONE else residue in reasons
        )

    predicted = []
    counts = Counter()
    for hydrogen in (atom for atom in modeled if atom.hydrogen):
        parent = nearest_parent(hydrogen, new_heavy)
        if parent is None or (parent.element, parent.xyz) not in present:
            continue
        original_parent = present[(parent.element, parent.xyz)]
        if fixed(original_parent):
            continue
        predicted.append((hydrogen, original_parent.name))
        if original_parent.element in POLAR:
            counts[original_parent.name] += 1
    kept = []
    for hydrogen in (atom for atom in original if atom.hydrogen):
        parent = nearest_parent(hydrogen, old_heavy)
        if fixed(parent):
            kept.append(hydrogen)
            if parent and parent.element in POLAR:
                counts[parent.name] += 1
    return Projection(tuple(kept), tuple(predicted), dict(counts))


def _summarize_pkas(rows, identities):
    positions = {key[:3]: value for key, value in identities.items()}
    estimates = []
    for row in rows:
        position = row["chain_id"], row["res_num"], row["ins_code"] or " "
        value = row["pKa"]
        if position in positions and isfinite(value):
            group = row["res_name"] if row["res_name"] in {"N+", "C-"} else str(row["group_type"])
            estimates.append({**describe_residue(positions[position]), "group": group,
                              "pKa": round(float(value), 4), "model_pKa": round(float(row["model_pKa"]), 4)})
    if not estimates:
        raise ValueError("Could not associate PROPKA pKa estimates with the input protein.")
    return estimates


def model_selection(selection: Selection, directory: Path, ph: float) -> tuple[dict, dict]:
    """Run the protein-only predictor and retain validated H projections per residue."""
    path, identities, gaps = _read_model_input(selection, directory)
    modeled, pkas, missed = _run_backend(path, directory, ph)
    metals, shell, reasons, sites = _protected(selection)
    original, output_model, repaired = _relate_model(selection, modeled, identities, missed, reasons)
    borders = {(row["chain"], row["seq"], row["icode"], row["name"])
               for gap in gaps for row in (gap["before"], gap["after"])}
    projected = {residue: _transfer(residue, atoms, output_model[residue], reasons, sites, borders)
                 for residue, atoms in original.items()}
    if not any(item.predicted for item in projected.values()):
        raise ValueError("There are no standard residues with safely transferable modeled hydrogens.")
    retained = _groups(atom for atom in selection.atoms if not atom.protein)
    metal_serials = {atom.serial for atom in metals}
    report = {
        "force_field": FORCE_FIELD, "optimizer": "hydroxyl H only; no debumping",
        "gaps": gaps, "model_heavy_differences": repaired, "metal_first_shell": shell,
        "preserved_residues": [{**describe_residue(residue), "reasons": sorted(values)}
                               for residue, values in reasons.items()],
        "retained_nonprotein": [{**describe_residue(residue), "atoms": len(atoms),
                                 "kind": "water" if residue[-1] in WATER else
                                 "metal" if any(atom.serial in metal_serials for atom in atoms) else "other"}
                                for residue, atoms in retained.items()],
        "predicted_pkas": _summarize_pkas(pkas, identities),
        "hydrogen_states": [{**describe_residue(residue), "polar_hydrogens": item.counts,
                              "modeled_hydrogens": len(item.predicted), "input_hydrogens_kept": len(item.previous)}
                             for residue, item in projected.items()],
    }
    return projected, report
