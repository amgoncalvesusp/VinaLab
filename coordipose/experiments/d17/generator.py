"""Place the prepared 3BQ5 thiolate using the receptor and global parent only."""

from itertools import product

import numpy as np
from coordipose.experiments.d4.native.rank import atoms
from coordipose.experiments.d5.guided.generate import _render
from scipy.spatial.distance import cdist

# Zero-based PDBQT line offsets in the frozen, neutral HCS topology.
CA, CB, CG, S = 0, 4, 5, 6
SYMBOLS = ("C", "N", "H", "H", "C", "C", "S", "C", "O", "O")
HEAVY = (0, 1, 4, 5, 6, 7, 8, 9)
VDW = {"C": 1.70, "N": 1.55, "O": 1.52, "S": 1.80}
TORSIONS = (-120, 0, 120)


def unit(v):
    norm = np.linalg.norm(v)
    if not np.isfinite(norm) or norm < 1e-8:
        raise ValueError("Degenerate rotation or coordination axis")
    return v / norm


def frame(axis, radial):
    x = unit(axis)
    y = unit(radial - x * (radial @ x))
    return np.array([x, y, np.cross(x, y)])


def receptor_fields(receptor, center):
    records = tuple(atoms(receptor))
    if sum(el == "Zn" and np.linalg.norm(p - center) < 1e-5 for _, el, p in records) != 1:
        raise ValueError("Expected a unique matching rigid Zn center")
    shell = sorted(
        (
            (float(np.linalg.norm(p - center)), i, p)
            for i, el, p in records
            if el in ("N", "O", "S") and np.linalg.norm(p - center) <= 2.85
        ),
        key=lambda r: (r[0], r[1]),
    )
    if len(shell) != 3:
        raise ValueError("Expected three protein donors near zinc")
    directions = [unit(p - center) for _, _, p in shell]
    vacancy = frame(-np.sum(directions, axis=0), directions[0])
    # No H or metal enters this inexpensive heavy-atom overlap calculation.
    protein = [(p, VDW[el]) for _, el, p in records if el in VDW]
    xyz, radii = zip(*protein, strict=True)
    cutoffs = 0.85 * (np.array([VDW[SYMBOLS[i]] for i in HEAVY])[:, None] + np.array(radii))
    return vacancy, [serial for _, serial, _ in shell], np.array(xyz), cutoffs


def schedule(seed, parent_index):
    rng = np.random.Generator(np.random.PCG64(np.random.SeedSequence([seed, parent_index])))
    pair_choices = np.tile(list(product(TORSIONS, repeat=2)), (4, 1))
    azimuth, roll = [10 * (rng.permutation(36) + rng.random(36)) for _ in range(2)]
    return np.column_stack((rng.permutation(pair_choices), azimuth, roll))


def twist(xyz, left, right, indices, angle):
    """Rotate the amine-side fragment about the oriented C–C bond."""
    axis = unit(xyz[right] - xyz[left])
    rel = xyz[list(indices)] - xyz[left]
    angle = np.deg2rad(angle)
    pos = (
        rel * np.cos(angle)
        + np.cross(axis, rel) * np.sin(angle)
        + np.outer(rel @ axis, axis) * (1 - np.cos(angle))
        + xyz[left]
    )
    replacements = dict(zip(indices, pos, strict=True))
    return np.array([replacements.get(i, p) for i, p in enumerate(xyz)])


def candidate(parent_xyz, center, vacancy, settings):
    ca_cb, cb_cg, azimuth, roll = settings
    first = twist(parent_xyz, CA, CB, (1, 2, 3, 7, 8, 9), ca_cb)
    xyz = twist(first, CB, CG, (0, 1, 2, 3, 7, 8, 9), cb_cg)
    local = frame(xyz[CG] - xyz[S], xyz[CB] - xyz[CG])
    out, tangential, normal = vacancy
    theta, phi, psi = np.deg2rad((105.0, azimuth, roll))
    radial = np.cos(phi) * tangential + np.sin(phi) * normal
    cg_direction = -np.cos(theta) * out + np.sin(theta) * radial
    x, y, z = frame(cg_direction, -out)
    target = np.array([x, np.cos(psi) * y + np.sin(psi) * z, -np.sin(psi) * y + np.cos(psi) * z])
    return (xyz - xyz[S]) @ local.T @ target + center + 2.25 * out


def separation(earlier, later):
    # The terminal carboxylate oxygens are equivalent for the diversity test.
    a = np.round(earlier[list(HEAVY)], 3)
    b = np.round(later[list(HEAVY)], 3)
    return min(
        float(np.sqrt(np.mean(np.sum((a - t) ** 2, axis=1))))
        for t in (b, b[[0, 1, 2, 3, 4, 5, 7, 6]])
    )


def screened(parent, receptor, center, seed, parent_index):
    """Return all 36 receptor-only designs and their prescreen scores in draw order."""
    center = np.asarray(center, dtype=float)
    records = tuple(atoms(parent))
    if tuple((i, el) for i, el, _ in records) != tuple(enumerate(SYMBOLS, 1)):
        raise ValueError("Expected the frozen, neutral HCS atom map")
    xyz = np.array([p for _, _, p in records])
    vacancy, donors, pocket, cutoffs = receptor_fields(receptor, center)
    draws = schedule(seed, parent_index)
    candidates = [candidate(xyz, center, vacancy, d) for d in draws]
    scores = [
        float(np.square(np.maximum(cutoffs - cdist(p[list(HEAVY)], pocket), 0.0)).sum())
        for p in candidates
    ]
    details = [
        {
            "draw_index": i,
            "designs_screened": len(draws),
            "torsion_ca_cb": draws[i, 0],
            "torsion_cb_cg": draws[i, 1],
            "azimuth_deg": draws[i, 2],
            "roll_deg": draws[i, 3],
            "steric_overlap": scores[i],
            "donor_serials": donors,
            "vacancy_direction": vacancy[0].tolist(),
        }
        for i in range(len(draws))
    ]
    stale = (b"REMARK VINA RESULT:", b"REMARK INTER", b"REMARK INTRA:", b"REMARK UNBOUND:")
    template = b"\n".join(
        line for line in parent.splitlines() if line and not line.startswith(stale)
    )
    return [_render(template, xyz) for xyz in candidates], details


def propose(parent, receptor, center, seed, parent_index):
    bodies, details = screened(parent, receptor, center, seed, parent_index)
    ordered = sorted(range(len(details)), key=lambda i: (details[i]["steric_overlap"], i))
    best = ordered[0]
    first = np.array([p for _, _, p in atoms(bodies[best])])
    for idx in ordered[1:]:
        later = np.array([p for _, _, p in atoms(bodies[idx])])
        distance = separation(first, later)
        if distance >= 1.0:
            return [bodies[best], bodies[idx]], [
                {**details[best], "separation_A": 0.0},
                {**details[idx], "separation_A": distance},
            ]
    raise ValueError("No second distinct anchored proposal")
