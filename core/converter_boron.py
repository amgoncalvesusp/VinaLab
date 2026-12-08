"""Preserve a source chemical graph for experimental noncovalent boron docking."""

from math import dist, isfinite
from pathlib import Path
import re

MARKER = "REMARK COORDIPOSE BORON "
DOMAIN = "CoordiPose aceita boro em ácidos arilborônicos trigonais neutros, Ar–B(OH)2."
ELEMENTS = {"A": "C", "OA": "O", "NA": "N", "SA": "S", "HD": "H", "HS": "H"}

_BORON_RECORDS = (
    re.compile(r"^.{31}B {1,2}\s*\d", re.MULTILINE),   # V2000 atom block
    re.compile(r"^M  V30 \d+ B ", re.MULTILINE),       # V3000 atom block
    re.compile(r"^\s*\d+\s+\S+\s+[-.\d]+\s+[-.\d]+\s+[-.\d]+\s+B(?:\.|\s)", re.MULTILINE),
)


def source_has_boron(text):
    record = text.split("$$$$", 1)[0]
    if "@<TRIPOS>MOLECULE" in record:
        record = record.split("@<TRIPOS>MOLECULE", 2)[1]
    if any(pattern.search(record) for pattern in _BORON_RECORDS):
        return True
    return any(line.startswith(("ATOM  ", "HETATM")) and line[76:78].strip() == "B"
               for line in record.splitlines())


def _check_domain(mol):
    from rdkit import Chem

    query = Chem.MolFromSmarts("[c]-[B;X3;+0]([O;H1;+0])[O;H1;+0]")
    sites = {match[1] for match in mol.GetSubstructMatches(query)}
    borons = {atom.GetIdx() for atom in mol.GetAtoms() if atom.GetAtomicNum() == 5}
    if not borons or sites != borons or len(Chem.GetMolFrags(mol)) != 1:
        raise ValueError(DOMAIN)


def _atoms(lines):
    result = {}
    serials = set()
    for line in lines:
        if line.startswith(("ATOM  ", "HETATM")):
            serial = int(line[6:11])
            if serial in serials:
                raise ValueError("CoordiPose: número de átomo repetido no PDBQT.")
            serials.add(serial)
            atype = line[77:].strip()
            if atype in {"H", "HS", "HD"}:
                continue
            xyz = tuple(float(line[start:start + 8]) for start in (30, 38, 46))
            result[serial] = (ELEMENTS.get(atype, atype), xyz)
    return result


def retained_hydrogens(lines, atoms):
    """Map retained PDBQT hydrogen serials to their bonded heavy atom."""
    hydrogens = {}
    for line in lines:
        if not line.startswith(("ATOM  ", "HETATM")) or line[77:].strip() not in {"H", "HD", "HS"}:
            continue
        xyz = tuple(float(line[start:start + 8]) for start in (30, 38, 46))
        distance, parent = min((dist(point, xyz), n) for n, (_, point) in atoms.items())
        if not isfinite(distance) or distance > 1.65:
            raise ValueError("CoordiPose: hidrogênio sem ligação identificável na pose.")
        hydrogens.setdefault(parent, []).append(int(line[6:11]))
    return hydrogens


def validated_boron_graph(path: Path):
    """Return mapped RDKit graph (map numbers are PDBQT serials), or None without B."""
    return _validated_graph(path.read_text(encoding="utf-8", errors="replace").splitlines())


def _validated_graph(lines):
    graphs = [line[len(MARKER):] for line in lines if line.startswith(MARKER)]
    has_b = any(line.startswith(("ATOM  ", "HETATM")) and line[77:].strip() == "B" for line in lines)
    if not graphs and not has_b:
        return None
    if len(graphs) != 1:
        raise ValueError("CoordiPose: forneça SDF/MOL2 com o grafo químico do boro.")
    from rdkit import Chem

    mol = Chem.MolFromSmiles(graphs[0])
    if mol is None:
        raise ValueError("CoordiPose: grafo químico de boro inválido.")
    _check_domain(mol)
    expected = {atom.GetAtomMapNum(): atom.GetSymbol() for atom in mol.GetAtoms()}
    atoms = _atoms(lines)
    actual = {serial: item[0] for serial, item in atoms.items()}
    if len(expected) != mol.GetNumAtoms() or actual != expected:
        raise ValueError("CoordiPose: elementos ou mapa atômico incompatíveis com o grafo original.")
    hydrogens = retained_hydrogens(lines, atoms)
    for atom in mol.GetAtoms():
        count = len(hydrogens.get(atom.GetAtomMapNum(), ()))
        source_count = atom.GetTotalNumHs()
        if count > source_count or (atom.GetAtomicNum() in {7, 8} and count != source_count):
            raise ValueError("CoordiPose: protonação incompatível com o grafo original.")
    return mol


def export_mapped_boron(text: str, format_name: str) -> str | None:
    """Use the annotated source bond orders to export a single CoordiPose pose."""
    if MARKER not in text or format_name not in {"pdb", "mol2"}:
        return None
    from core.converter_boron_export import write_pose

    lines = text.replace("\x00", "").splitlines()
    return write_pose(lines, _validated_graph(lines), format_name)


def _fallback_charges(mol, atoms, lines):
    """Use source-state RDKit charges; Open Babel can silently zero all boron charges."""
    from rdkit import Chem
    from rdkit.Chem import AllChem

    explicit = Chem.AddHs(Chem.RemoveHs(mol))
    AllChem.ComputeGasteigerCharges(explicit, throwOnParamFailure=True)
    hydrogens = retained_hydrogens(lines, atoms)
    charges = {}
    for atom in explicit.GetAtoms():
        serial = atom.GetAtomMapNum()
        if atom.GetAtomicNum() == 1:
            continue
        charges[serial] = atom.GetDoubleProp("_GasteigerCharge")
        hcharges = [h.GetDoubleProp("_GasteigerCharge") for h in atom.GetNeighbors() if h.GetAtomicNum() == 1]
        captured = hydrogens.get(serial, [])
        if captured or atom.GetAtomicNum() in {7, 8}:
            if len(captured) != len(hcharges):
                raise ValueError("CoordiPose: estado de protonação alterado no fallback.")
            charges.update(zip(captured, hcharges))
        else:
            charges[serial] += sum(hcharges)
    if not all(isfinite(q) for q in charges.values()):
        raise ValueError("CoordiPose: carga parcial não finita no fallback.")
    return [line[:70] + f"{charges[int(line[6:11])]:6.3f}" + line[76:]
            if line.startswith(("ATOM  ", "HETATM")) else line for line in lines]


def _source_molecule(source, input_format, text):
    from rdkit import Chem

    if input_format == "sdf":
        mol = Chem.MolFromMolBlock(text.split("$$$$", 1)[0], removeHs=False)
    elif input_format == "mol2":
        mol = Chem.MolFromMol2Block(text, removeHs=False)
    else:
        raise ValueError("CoordiPose: use SDF ou MOL2 para preservar a conectividade e a carga formal do boro.")
    if mol is None:
        raise ValueError(f"CoordiPose: grafo de boro ilegível em {source.name}.")
    _check_domain(mol)
    return mol


def attach_source_boron_graph(source: Path, staged: Path):
    """Annotate converted B ligands, rejecting atom substitutions and ambiguous mappings."""
    from core.converter import FileConverter

    lines = staged.read_text(encoding="utf-8").splitlines()
    text = source.read_text(encoding="utf-8-sig", errors="replace")
    # Inspect only the converted record. A library can contain unrelated B compounds later.
    if not source_has_boron(text) and not any(line.startswith(("ATOM  ", "HETATM")) and line[77:].strip() == "B" for line in lines):
        return
    if any(line.startswith(MARKER) for line in lines):
        validated_boron_graph(staged)
        return
    from rdkit import Chem

    mol = _source_molecule(source, FileConverter._detect_format(source), text)
    atoms = _atoms(lines)
    indices = {}
    for line in lines:
        if line.startswith("REMARK INDEX MAP "):
            items = [int(i) for i in line.split()[3:]]
            indices.update(zip(items[::2], items[1::2]))
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() == 1:
            continue
        serial = indices.get(atom.GetIdx() + 1)
        if not indices:
            if not mol.GetNumConformers() or not mol.GetConformer().Is3D():
                raise ValueError("CoordiPose: o fallback requer coordenadas 3D de origem.")
            xyz = tuple(mol.GetConformer().GetAtomPosition(atom.GetIdx()))
            candidates = [n for n, (element, point) in atoms.items()
                          if element == atom.GetSymbol() and dist(point, xyz) <= 0.002]
            if len(candidates) != 1:
                raise ValueError("CoordiPose: correspondência atômica ambígua após fallback.")
            serial = candidates[0]
        if serial not in atoms or atoms[serial][0] != atom.GetSymbol():
            raise ValueError("CoordiPose: elemento alterado na preparação.")
        atom.SetAtomMapNum(serial)
    if not indices:
        lines = _fallback_charges(mol, atoms, lines)
    graph = Chem.MolToSmiles(Chem.RemoveHs(mol))
    staged.write_text(MARKER + graph + "\n" + "\n".join(lines) + "\n", encoding="utf-8")
    validated_boron_graph(staged)
