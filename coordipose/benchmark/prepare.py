"""Prepare the preregistered receptor-centered redocking experiment."""

import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import urllib.request

import gemmi
import numpy as np
from meeko import MoleculePreparation, PDBQTWriterLegacy
from openbabel import openbabel as ob
from rdkit import Chem
from rdkit.Chem import AllChem
from rdkit.Chem.Scaffolds import MurckoScaffold


HERE = Path(__file__).resolve().parent
DONORS = {"N", "O", "S"}
CUTOFF = 2.65


def fetch(cache, name, url):
    path = cache / name
    if not path.exists():
        with urllib.request.urlopen(url, timeout=40) as response:
            path.write_bytes(response.read())
    return path


def xyz(line):
    return [float(line[start:start + 8]) for start in (30, 38, 46)]


def residues(pdb_path):
    """Resolve alternate locations by occupancy, blank/A preferred for ties."""
    grouped = {}
    for line in pdb_path.read_text().splitlines():
        if line.startswith("ENDMDL"):
            break
        if not line.startswith(("ATOM  ", "HETATM")) or line[76:78].strip() in {"H", "D"}:
            continue
        group = grouped.setdefault(line[17:27], {})
        name = line[12:16].strip()
        priority = (float(line[54:60]), line[16] == " ", line[16] == "A")
        if name not in group or priority > group[name][0]:
            group[name] = (priority, line[:16] + " " + line[17:])
    return {key: {n: v[1] for n, v in atoms.items()} for key, atoms in grouped.items()}


def choose_site(groups, ligand):
    zns = [next(iter(a.values())) for k, a in groups.items() if k[:3].strip() == "ZN"]
    sites = []
    for key, atoms in groups.items():
        if key[:3].strip() != ligand:
            continue
        for zn in zns:
            coord = np.asarray(xyz(zn))
            distance = min(np.linalg.norm(np.asarray(xyz(line)) - coord) for line in atoms.values())
            if distance <= CUTOFF:
                sites.append((key, zn, atoms))
    if not sites:
        raise ValueError("No bound ligand/Zn instance within coordination cutoff")
    # Select first deposited chain/residue; nearest Zn when crystallographic sites repeat.
    key, zn, atoms = min(sites, key=lambda s: (s[0], min(
        np.linalg.norm(np.array(xyz(a)) - xyz(s[1])) for a in s[2].values())))
    return key, zn, atoms


def site_receptor(groups, zn, directory, *, metal_element="Zn"):
    if metal_element not in {"Zn", "Co"} or zn[76:78].strip().upper() != metal_element.upper():
        raise ValueError("Metal type does not match the deposited receptor site")
    center = np.asarray(xyz(zn))
    records = []
    waters = 0
    for key, atoms in groups.items():
        first = next(iter(atoms.values()))
        cutoff = 18.0 if first.startswith("ATOM") else CUTOFF
        water = key[:3].strip() == "HOH"
        if not first.startswith("ATOM") and not water:
            continue
        if min(np.linalg.norm(np.asarray(xyz(a)) - center) for a in atoms.values()) <= cutoff:
            records.extend(atoms.values())
            waters += int(water)
    conv = ob.OBConversion()
    conv.SetInAndOutFormats("pdb", "pdbqt")
    conv.AddOption("r", ob.OBConversion.OUTOPTIONS)
    molecule = ob.OBMol()
    if not conv.ReadString(molecule, "\n".join(records) + "\nEND\n"):
        raise ValueError("Open Babel rejected protein site")
    molecule.AddPolarHydrogens()
    charge_model = ob.OBChargeModel.FindType("gasteiger")
    if not charge_model.ComputeCharges(molecule):
        raise ValueError("Open Babel Gasteiger receptor charges failed")
    text = conv.WriteString(molecule)
    lines = [line for line in text.splitlines() if line.startswith(("ATOM  ", "HETATM"))]
    if not lines:
        raise ValueError("Empty protein site")
    lines = [line[:6] + f"{i:5d}" + line[11:] for i, line in enumerate(lines, 1)]
    # Retain the divalent metal and insertion code from the deposited site.
    x, y, z = center
    name = metal_element.upper()
    lines.append(f"HETATM{len(lines)+1:5d} {name}    {name} {zn[21:27]}   "
                 f"{x:8.3f}{y:8.3f}{z:8.3f}{1:6.2f}{0:6.2f}    {2:6.3f} {metal_element}")
    (directory / "receptor.pdbqt").write_text("\n".join(lines) + "\n")
    return waters


def ccd_ligand(ccd, reference):
    block = gemmi.cif.read_file(str(ccd)).sole_block()
    rw = Chem.RWMol()
    names = []
    idx = {}
    for name, sym, charge in block.find("_chem_comp_atom.", ["atom_id", "type_symbol", "charge"]):
        name = gemmi.cif.as_string(name)
        if sym == "H":
            continue
        atom = Chem.Atom(sym.capitalize())
        atom.SetFormalCharge(int(charge))
        idx[name] = rw.AddAtom(atom)
        names.append(name)
    orders = {"SING": Chem.BondType.SINGLE, "DOUB": Chem.BondType.DOUBLE,
              "TRIP": Chem.BondType.TRIPLE, "AROM": Chem.BondType.AROMATIC}
    for a, b, order in block.find("_chem_comp_bond.", ["atom_id_1", "atom_id_2", "value_order"]):
        a, b = gemmi.cif.as_string(a), gemmi.cif.as_string(b)
        if a in idx and b in idx:
            rw.AddBond(idx[a], idx[b], orders[order])
    mol = rw.GetMol()
    Chem.SanitizeMol(mol)
    # Crystal geometry is used only for stereochemical identity; no bound torsions enter search.
    ref_xyz = np.array([xyz(reference[name]) for name in names])
    conf = Chem.Conformer(len(names))
    for index, p in enumerate(ref_xyz):
        conf.SetAtomPosition(index, p)
    mol.AddConformer(conf)
    Chem.AssignStereochemistryFrom3D(mol)
    mol.RemoveAllConformers()
    # A single explicit chemical-state policy for every method, independent of crystal donor.
    for smarts in ("[O;H1:1]-[C](=O)", "[N;H2:1]-[S](=O)=O", "[S;H1:1]-[#6]"):
        for match in mol.GetSubstructMatches(Chem.MolFromSmarts(smarts)):
            atom = mol.GetAtomWithIdx(match[0])
            atom.SetNumExplicitHs(atom.GetTotalNumHs() - 1)
            atom.SetNoImplicit(True)
            atom.SetFormalCharge(-1)
    Chem.SanitizeMol(mol)
    return mol, names, ref_xyz


def ligand_input(mol, directory):
    explicit = Chem.AddHs(mol)
    params = AllChem.ETKDGv3()
    params.randomSeed = 4459
    if AllChem.EmbedMolecule(explicit, params) != 0:
        raise ValueError("ETKDG failed")
    if AllChem.MMFFHasAllMoleculeParams(explicit):
        AllChem.MMFFOptimizeMolecule(explicit, maxIters=1000)
    else:
        AllChem.UFFOptimizeMolecule(explicit, maxIters=1000)
    setup, = MoleculePreparation().prepare(explicit)
    text, ok, reason = PDBQTWriterLegacy.write_string(setup, add_index_map=True)
    if not ok:
        raise ValueError(reason)
    (directory / "ligand.pdbqt").write_text(text)
    serials = {}
    for line in text.splitlines():
        if line.startswith("REMARK INDEX MAP"):
            nums = list(map(int, line.split()[3:]))
            serials.update(zip(nums[::2], nums[1::2]))
    return [serials[i + 1] for i in range(mol.GetNumAtoms())]


def automorphisms(mol):
    """Graph symmetries, allowing equivalent terminal O atoms in carboxylates."""
    matches = set(mol.GetSubstructMatches(mol, uniquify=False, useChirality=True))
    pairs = [(a, b) for _, a, b in mol.GetSubstructMatches(
        Chem.MolFromSmarts("[CX3](=[OX1])-[O-]"))]
    for a, b in pairs:
        for match in tuple(matches):
            swap = list(match)
            swap[a], swap[b] = swap[b], swap[a]
            matches.add(tuple(swap))
    return sorted(matches)


def prepare(row, cache, work):
    pdb, lig = row["pdb"], row["ligand"]
    if not re.fullmatch(r"[0-9][A-Z0-9]{3}", pdb) or not re.fullmatch(r"[A-Z0-9]{1,5}", lig):
        raise ValueError("Invalid PDB or ligand identifier")
    struct = fetch(cache, f"{pdb}.pdb", f"https://files.rcsb.org/download/{pdb}.pdb")
    ccd = fetch(cache, f"{lig}.cif", f"https://files.rcsb.org/ligands/download/{lig}.cif")
    groups = residues(struct)
    site, zn, reference = choose_site(groups, lig)
    mol, names, ref_xyz = ccd_ligand(ccd, reference)
    directory = work / pdb
    directory.mkdir(exist_ok=True)
    waters = site_receptor(groups, zn, directory)
    serials = ligand_input(mol, directory)
    center = xyz(zn)
    elements = [atom.GetSymbol() for atom in mol.GetAtoms()]
    donors = [i for i, (el, p) in enumerate(zip(elements, ref_xyz))
              if el in DONORS and np.linalg.norm(p - center) <= CUTOFF]
    if not donors:
        raise ValueError("Zn-near ligand has no eligible crystallographic donor")
    metadata = dict(row, site=site, center=center, names=names, elements=elements,
                    reference=ref_xyz.tolist(), donors=donors, serials=serials,
                    permutations=automorphisms(mol), water_count=waters,
                    scaffold=MurckoScaffold.MurckoScaffoldSmiles(mol=mol),
                    ligand_smiles=Chem.MolToSmiles(mol), source_hashes={
                        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (struct, ccd)},
                    input_hashes={p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                  for p in directory.glob("*.pdbqt") if p.name in {"ligand.pdbqt","receptor.pdbqt"}})
    (directory / "case.json").write_text(json.dumps(metadata, indent=2))
    return metadata


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    for d in (args.cache, args.work):
        d.mkdir(parents=True, exist_ok=True)
    prepared = []
    with (HERE / "panel.csv").open() as stream:
        for row in csv.DictReader(stream):
            try:
                prepared.append(prepare(row, args.cache, args.work))
            except Exception as exc:
                prepared.append(dict(row, error=str(exc)))
    external = {r["scaffold"] for r in prepared if r["partition"] == "external" and "scaffold" in r}
    for row in prepared:
        if row["partition"] == "development" and row.get("scaffold") in external:
            row["partition"] = "scaffold_overlap_excluded"
    (args.work / "manifest.json").write_text(json.dumps(prepared, indent=2))
    for row in prepared:
        print(row["pdb"], row["partition"], row.get("error", "OK"))


if __name__ == "__main__":
    main()
