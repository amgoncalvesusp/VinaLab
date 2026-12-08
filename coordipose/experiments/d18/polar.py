"""Rank fixed D17 starting geometries by steric overlap and two polar contacts."""

import math
from dataclasses import asdict, dataclass
from functools import lru_cache

import numpy as np
from coordipose.experiments.d17 import generator
from scipy.spatial import cKDTree


@dataclass(frozen=True)
class Atom:
    serial: int
    kind: str
    xyz: tuple[float, float, float]


@dataclass(frozen=True)
class Protein:
    acceptors: tuple
    donors: tuple


@dataclass(frozen=True)
class Contact:
    receptor_serial: int
    ligand_serial: int
    hydrogen_serial: int
    ligand_role: str
    distance_A: float
    angle_deg: float
    quality: float


def parse_atoms(body):
    return tuple(
        Atom(
            int(line[6:11]),
            line.split()[-1].decode("ascii"),
            tuple(float(line[i : i + 8]) for i in (30, 38, 46)),
        )
        for line in body.splitlines()
        if line.startswith((b"ATOM  ", b"HETATM"))
    )


@lru_cache(maxsize=4)
def protein(body, excluded):
    atoms = parse_atoms(body)
    heavy = [a for a in atoms if a.kind in ("N", "NA", "O", "OA")]
    if not heavy:
        raise ValueError("Expected polar protein atoms")
    tree = cKDTree([a.xyz for a in heavy])
    bonds = []
    for h in (a for a in atoms if a.kind == "HD"):
        choices = (
            (math.dist(h.xyz, heavy[i].xyz), heavy[i].serial, heavy[i])
            for i in tree.query_ball_point(h.xyz, 1.25)
        )
        bonded = min((p for p in choices if p[0] >= 0.65), key=lambda p: p[:2], default=None)
        if bonded and bonded[1] not in excluded:
            bonds.append((bonded[2], h))
    return Protein(
        tuple(a for a in heavy if a.kind in ("NA", "OA") and a.serial not in excluded), tuple(bonds)
    )


def hbond(donor, hydrogen, acceptor):
    distance = math.dist(donor, acceptor)
    if distance > 4.0:
        return None
    dh = tuple(x - y for x, y in zip(donor, hydrogen, strict=True))
    ah = tuple(x - y for x, y in zip(acceptor, hydrogen, strict=True))
    divisor = math.hypot(*dh) * math.hypot(*ah)
    if divisor == 0:
        return None
    cosine = max(-1.0, min(1.0, sum(x * y for x, y in zip(dh, ah, strict=True)) / divisor))
    if cosine > -0.5 + 1e-12:
        return None
    quality = math.exp(-0.5 * ((distance - 2.9) / 0.45) ** 2) * cosine**2
    return quality, distance, math.degrees(math.acos(cosine))


def contacts(ligand, site):
    n, h1, h2, o1, o2 = (ligand[i] for i in (1, 2, 3, 8, 9))
    if [a.kind for a in (n, h1, h2, o1, o2)] != ["NA", "HD", "HD", "OA", "OA"]:
        raise ValueError("Expected the frozen neutral HCS polar atom types")
    for acc in site.acceptors:
        for h in (h1, h2):
            result = hbond(n.xyz, h.xyz, acc.xyz)
            if result:
                quality, distance, angle = result
                yield Contact(acc.serial, n.serial, h.serial, "donor", distance, angle, quality)
    for donor, h in site.donors:
        for acc in (n, o1, o2):
            result = hbond(donor.xyz, h.xyz, acc.xyz)
            if result:
                quality, distance, angle = result
                yield Contact(
                    donor.serial, acc.serial, h.serial, "acceptor", distance, angle, quality
                )


def assign(amine, carboxylate):
    """Choose the best pair of bonds, allowing each protein heavy atom one role."""
    candidates = (
        (a, b)
        for a in [*amine, None]
        for b in [*carboxylate, None]
        if not (a and b and a.receptor_serial == b.receptor_serial)
    )
    return max(candidates, key=lambda pair: sum(c.quality for c in pair if c))


def score_one(body, detail, site):
    bonds = list(contacts(parse_atoms(body), site))
    a, b = assign(
        [c for c in bonds if c.ligand_serial == 2], [c for c in bonds if c.ligand_serial in (9, 10)]
    )
    qa, qb = (c.quality if c else 0.0 for c in (a, b))
    return {
        **detail,
        "amine_quality": qa,
        "carboxylate_quality": qb,
        "amine_contact": asdict(a) if a else None,
        "carboxylate_contact": asdict(b) if b else None,
        "polar_cost": detail["steric_overlap"] - (qa + qb),
    }


def scored(parent, receptor, center, seed, parent_index):
    bodies, details = generator.screened(parent, receptor, center, seed, parent_index)
    site = protein(receptor, tuple(details[0]["donor_serials"]))
    return bodies, [score_one(b, d, site) for b, d in zip(bodies, details, strict=True)]


def select(bodies, details):
    ordered = sorted(
        range(len(details)),
        key=lambda i: (round(details[i]["polar_cost"], 12), details[i]["draw_index"]),
    )
    best = ordered[0]
    first = np.array([p for _, _, p in generator.atoms(bodies[best])])
    for idx in ordered[1:]:
        later = np.array([p for _, _, p in generator.atoms(bodies[idx])])
        separation = generator.separation(first, later)
        if separation >= 1:
            return [bodies[best], bodies[idx]], [
                {**details[best], "separation_A": 0.0},
                {**details[idx], "separation_A": separation},
            ]
    raise ValueError("No second distinct anchored proposal")


def propose(parent, receptor, center, seed, parent_index):
    return select(*scored(parent, receptor, center, seed, parent_index))
