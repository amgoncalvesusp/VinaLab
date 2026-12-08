"""Ligand donors assigned from heavy-atom connectivity, bond orders and charges."""

from rdkit import Chem


def _query(smarts):
    return Chem.MolFromSmarts(smarts)


WEAK_GROUPS = (
    _query("[OX1+0]=[CX3]([#6,#1])[NX3,OX2H0]"),
    _query("[OX2H1+0]-[CX4]"),
)
STRONG_GROUPS = (
    _query("[O,N,S;-1]"),
    _query("[nH0+0]"),
    _query("[NX3;H0,H1,H2,H3;+0;!$(N-[C,S,P]=[O,N,S]);!$(N-O)]"),
    _query("[SX2H1+0]"),
)
CARBOXYLATE = _query("[O-]-[CX3]=[OX1]")
OTHER_DONORS = (
    _query("[O;+0,-1]"),
    _query("[S;X1,X2;+0,-1]"),
    _query("[NX1+0]#[C]"),
    _query("[NX2+0]=[C]"),
)


def donor_classes(mol):
    classes = {}
    for name, patterns in (
        ("other", OTHER_DONORS),
        ("weak", WEAK_GROUPS),
        ("strong", STRONG_GROUPS),
    ):
        for pattern in patterns:
            for match in mol.GetSubstructMatches(pattern):
                classes[match[0]] = name
    for first, _, second in mol.GetSubstructMatches(CARBOXYLATE):
        classes[first] = classes[second] = "strong"
    return classes


def competing_pairs(mol, classes):
    """Short chelating paths and chemically unclassified pairs keep the base score."""
    weak = [i for i, group in classes.items() if group == "weak"]
    strong = [i for i, group in classes.items() if group == "strong"]
    pairs = []
    for w in weak:
        for s in strong:
            path = Chem.GetShortestPath(mol, w, s)
            # Preserve local chelates through six-membered coordination rings.
            if len(path) > 5:
                pairs.append((w, s))
    return tuple(pairs)
