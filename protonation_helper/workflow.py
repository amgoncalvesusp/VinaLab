"""Apply a validated hydrogen projection to a selected input structure."""

from collections import defaultdict
from hashlib import sha256
from pathlib import Path

from protonation_helper import PDB_MARKER, PROTOCOL
from protonation_helper.model import _write_pdb, helper_info, model_selection
from protonation_helper.records import explicit_connections, parse_atom, parse_input


def _hydrogen_rows(selected, projected):
    remaining = iter(sorted(set(range(1, 100000)) - {atom.serial for atom in selected.atoms}))
    output = defaultdict(list)
    for residue, projection in projected.items():
        chain, seq, icode, name = residue
        for hydrogen, _ in projection.predicted:
            serial = next(remaining, None)
            if serial is None:
                raise ValueError("The prepared atoms exceed the fixed-column PDB serial range.")
            row = (f"ATOM  {serial:5d} {hydrogen.line[12:16]} {name:3s} {chain}{seq:4d}{icode}   "
                   f"{hydrogen.line[30:54]}  1.00  0.00           H  ")
            output[residue].append(row)
    return output


def _write_projection(selected, projected, output_path, ph):
    added = _hydrogen_rows(selected, projected)
    original_hydrogens = {atom.serial for projection in projected.values() for atom in projection.previous}
    keep = {atom.pos: atom for atom in selected.atoms
            if not atom.protein or not atom.hydrogen or atom.serial in original_hydrogens}
    last = {atom.residue: atom.pos for atom in keep.values() if atom.protein}
    retained_serials = {atom.serial for atom in keep.values()}
    rows = [f"{PDB_MARKER} PH {ph:g}", "REMARK 950 SEE ADJACENT .protonation.json FOR MODEL AND LIMITATIONS"]
    protein_open = False
    for pos, line in enumerate(selected.lines):
        if pos in keep:
            atom = keep[pos]
            rows.append(atom.line)
            if atom.protein:
                protein_open = True
                if last[atom.residue] == pos:
                    rows.extend(added[atom.residue])
        elif protein_open and line.startswith(("TER", "ENDMDL")):
            rows.append("TER")
            protein_open = False
    rows.extend(_retained_connections(selected, retained_serials))
    _validate_projection(selected, rows)
    _write_pdb(output_path, rows)


def _retained_connections(selected, retained_serials):
    disulfides = _retained_disulfides(selected)
    links = []
    bonds = defaultdict(list)
    for row, left, right, _ in explicit_connections(selected):
        if left is None or right is None or not {left.serial, right.serial} <= retained_serials:
            continue
        if row.startswith("LINK"):
            # Output has selected conformers only, so clear the LINK alternate flags.
            links.append(row[:16] + " " + row[17:46] + " " + row[47:])
        else:
            bonds[left.serial].append(right.serial)
    conect = [f"CONECT{source:5d}" + "".join(f"{target:5d}" for target in targets[offset:offset + 4])
              for source, targets in bonds.items() for offset in range(0, len(targets), 4)]
    return disulfides + links + conect


def _retained_disulfides(selected):
    available = {atom.key for atom in selected.atoms if atom.name == "SG"}
    kept = []
    for row in selected.lines:
        if not row.startswith("SSBOND"):
            continue
        try:
            left = row[15], int(row[17:21]), row[21], row[11:14].strip(), "SG"
            right = row[29], int(row[31:35]), row[35:36] or " ", row[25:28].strip(), "SG"
        except (IndexError, ValueError) as exc:
            raise ValueError(f"Invalid PDB disulfide record: {row.strip()}") from exc
        if left in available and right in available:
            kept.append(row)
    return kept


def _validate_projection(selected, rows):
    actual = [parse_atom(row, pos) for pos, row in enumerate(rows) if row.startswith(("ATOM  ", "HETATM"))]
    observed = {atom.key: atom.line for atom in actual if not atom.protein or not atom.hydrogen}
    expected = {atom.key: atom.line for atom in selected.atoms if not atom.protein or not atom.hydrogen}
    if observed != expected:
        raise ValueError("The prepared structure changed or lost retained heavy/nonprotein atom records.")
    if len({atom.serial for atom in actual}) != len(actual) or len({atom.key for atom in actual}) != len(actual):
        raise ValueError("The prepared structure contains duplicate atom identities or serial numbers.")


def _warnings(selected, report):
    messages = [(
        "Empirical protein-only pKa estimates select one hydrogen configuration at this pH. "
        "Retained metals, waters, cofactors and other unmodeled residues are outside the calculation.",
        "As estimativas empíricas de pKa da proteína indicam uma configuração de hidrogênios neste pH. "
        "Metais, águas, cofatores e outros resíduos preservados ficam fora do cálculo.",
    )]
    if selected.model_count > 1:
        messages.append(("The first PDB model was selected.", "O primeiro modelo do PDB foi selecionado."))
    if selected.altlocs:
        messages.append(("Alternate locations were selected per residue by mean occupancy, with A preferred in ties.",
                         "As conformações alternativas foram escolhidas por ocupação média por resíduo, com preferência por A em empates."))
    if report["gaps"]:
        messages.append(("Backbone gaps were detected. Input backbone hydrogens at gap edges were preserved.",
                         "Foram detectadas lacunas na cadeia principal. Os hidrogênios originais da cadeia principal foram conservados nas bordas."))
    if report["model_heavy_differences"]:
        messages.append(("PDB2PQR repaired or could not match heavy atoms in its calculation. Output heavy atoms are unchanged.",
                         "O PDB2PQR reconstruiu ou não reconheceu átomos pesados durante o cálculo. Os átomos pesados da saída foram preservados."))
    if report["preserved_residues"]:
        messages.append(("Protected side chains and coordination atoms retain their input hydrogen state. Review the listed sites before docking.",
                         "As cadeias laterais e os átomos de coordenação protegidos conservam o estado de hidrogenação da entrada. Revise os sítios listados antes do docking."))
    return messages


def protonate(source: Path, output: Path, directory: Path, ph: float, *,
              chain=None, strip_hetero=False, keep_residues=()) -> dict:
    """Compute and write one prepared PDB and return its detailed receipt."""
    contents = source.read_bytes()
    # PDB atom records are ASCII. Discard source headers at publication.
    selected = parse_input(contents.decode("utf-8", errors="replace"), chain=chain,
                           strip_hetero=strip_hetero, keep_residues=keep_residues)
    projected, report = model_selection(selected, directory, ph)
    _write_projection(selected, projected, output, ph)
    messages = _warnings(selected, report)
    info = helper_info()
    return {
        "protocol": PROTOCOL, "ph": ph, "method": "PDB2PQR/PROPKA",
        "tools": {name: info[name] for name in ("pdb2pqr", "propka")},
        "input_sha256": sha256(contents).hexdigest(), "output_sha256": sha256(output.read_bytes()).hexdigest(),
        "chain": chain, "strip_hetero": strip_hetero, "keep_residues": sorted(keep_residues),
        "model_count": selected.model_count, "model_selected": 1, "altlocs": selected.altlocs,
        "removed_chain_atoms": selected.removed_chain, "removed_hetero_atoms": selected.removed_hetero,
        "retained_heavy_atoms": sum(not atom.hydrogen for atom in selected.atoms),
        "warnings": [en for en, _ in messages], "warnings_pt": [pt for _, pt in messages],
        **report,
    }
