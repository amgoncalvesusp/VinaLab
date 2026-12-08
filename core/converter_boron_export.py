"""Write mapped arylboronic poses without perceiving their heavy-atom bonds again."""

def write_pose(lines, graph, format_name):
    from openbabel import openbabel as ob, pybel
    from rdkit import Chem

    from core.complex_export import unique_pdb_atom_names
    from core.converter_boron import retained_hydrogens

    atoms = {atom.GetAtomMapNum(): atom for atom in graph.GetAtoms()}
    aromatic = {(b.GetBeginAtom().GetAtomMapNum(), b.GetEndAtom().GetAtomMapNum())
                for b in graph.GetBonds() if b.GetIsAromatic()}
    Chem.Kekulize(graph, clearAromaticFlags=False)
    obmol = ob.OBMol()
    indices, xyz = {}, {}
    records = [line for line in lines if line.startswith(("ATOM  ", "HETATM"))]
    obmol.BeginModify()
    for line in records:
        serial = int(line[6:11])
        source = atoms.get(serial)
        target = obmol.NewAtom()
        target.SetAtomicNum(source.GetAtomicNum() if source is not None else 1)
        target.SetFormalCharge(source.GetFormalCharge() if source is not None else 0)
        point = tuple(float(line[i:i + 8]) for i in (30, 38, 46))
        target.SetVector(*point)
        indices[serial] = target.GetIdx()
        if source is not None:
            xyz[serial] = source.GetSymbol(), point
    for edge in graph.GetBonds():
        a = edge.GetBeginAtom().GetAtomMapNum()
        b = edge.GetEndAtom().GetAtomMapNum()
        obmol.AddBond(indices[a], indices[b], int(edge.GetBondTypeAsDouble()))
    h_by_parent = retained_hydrogens(lines, xyz)
    for parent, children in h_by_parent.items():
        for serial in children:
            obmol.AddBond(indices[parent], indices[serial], 1)
    obmol.EndModify()
    for serial, source in atoms.items():
        hydrogens = source.GetTotalNumHs() - len(h_by_parent.get(serial, ()))
        target = obmol.GetAtom(indices[serial])
        target.SetImplicitHCount(hydrogens)
        target.SetAromatic(source.GetIsAromatic())
    for a, b in aromatic:
        obmol.GetBond(indices[a], indices[b]).SetAromatic(True)
    obmol.SetAromaticPerceived(True)
    for line in records:
        obmol.GetAtom(indices[int(line[6:11])]).SetPartialCharge(float(line[70:76]))
    obmol.SetPartialChargesPerceived(True)
    out = pybel.Molecule(obmol).write(format_name)
    return unique_pdb_atom_names(out) if format_name == "pdb" else out
