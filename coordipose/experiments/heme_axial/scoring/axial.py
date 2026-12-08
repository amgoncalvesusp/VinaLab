"""Fixed geometry feature and reference-only evaluation for the heme axial pilot."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

import numpy as np


PROFILE = Path(__file__).with_name("profile.json")
PROFILE_SHA = "01d5ad5b7d9b09fe914521d9dcc35d3ec1643cf85383b852b93ff716f2661f08"


def load_profile():
    data = PROFILE.read_bytes()
    # Git can check out CRLF on Windows. Freeze the content with LF newlines.
    if hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest() != PROFILE_SHA:
        raise ValueError("Axial profile differs from predeclared configuration")
    return json.loads(data)


@dataclass(frozen=True)
class Site:
    fe: np.ndarray
    normal: np.ndarray
    blocked_faces: frozenset[int]


def polar_geometry(points, fe, normal):
    vectors = points - fe
    lengths = np.linalg.norm(vectors, axis=1)
    projection = vectors @ normal
    cosine = np.divide(abs(projection), lengths, out=np.zeros_like(lengths), where=lengths > 0)
    angle = np.rad2deg(np.arccos(np.clip(cosine, 0., 1.)))
    return lengths, angle, np.sign(projection).astype(int)


def site_geometry(fe, ring, neighbors, cfg):
    ring = np.asarray(ring, dtype=float)
    fe = np.asarray(fe, dtype=float)
    if ring.shape != (4, 3) or not np.isfinite(ring).all() or not np.isfinite(fe).all():
        raise ValueError("Four porphyrin nitrogen coordinates and a finite iron center required")
    _, singular_values, axes = np.linalg.svd(ring - ring.mean(axis=0))
    if singular_values[1] < 1e-6:
        raise ValueError("Porphyrin nitrogens do not define a plane")
    normal = axes[-1]
    candidates = [row["xyz"] for row in neighbors if row["element"].upper() in cfg["occupant_elements"]]
    lengths, angle, face = polar_geometry(np.asarray(candidates, dtype=float).reshape(-1, 3), fe, normal)
    occupied = (lengths <= cfg["occupied_site_max_A"]) & (angle <= cfg["occupied_site_cone_deg"])
    return Site(fe, normal, frozenset(face[occupied]))


def axial_delta(xyz, atom_types, site, cfg):
    """No crystal donor, reference coordinates, or ligand-derived face enter scoring."""
    lengths, angles, faces = polar_geometry(np.asarray(xyz, dtype=float), site.fe, site.normal)
    eligible = (np.asarray(atom_types) == cfg["nitrogen_type"]) & ~np.isin(faces, list(site.blocked_faces))
    indices = np.flatnonzero(eligible & (lengths > 0))
    if not len(indices):
        return 0.0, None
    radial = (lengths[indices] - cfg["optimal_distance_A"]) / cfg["distance_width_A"]
    tilt = angles[indices] / cfg["angle_width_deg"]
    delta = -cfg["well_depth_kcal_mol"] * np.exp(-0.5 * (radial**2 + tilt**2))
    winner = int(delta.argmin())
    return float(delta[winner]), int(indices[winner])


def evaluate_pose(xyz, reference, perms, donor, atom_types, site, cfg):
    """One graph automorphism must account for both pose and native donor identity."""
    xyz = np.asarray(xyz, dtype=float)
    reference = np.asarray(reference, dtype=float)
    perms = np.asarray(perms, dtype=int)
    rmsds = np.sqrt(np.sum((xyz[perms] - reference) ** 2, axis=2).mean(axis=1))
    lengths, angles, faces = polar_geometry(xyz, site.fe, site.normal)
    _, _, native_faces = polar_geometry(reference[[donor]], site.fe, site.normal)
    equiv = perms[:, donor]
    contacts = ((lengths[equiv] >= cfg["contact_min_A"]) & (lengths[equiv] <= cfg["contact_max_A"])
                & (angles[equiv] <= cfg["contact_max_angle_deg"]) & (faces[equiv] == native_faces[0])
                & ~np.isin(faces[equiv], list(site.blocked_faces))
                & (np.asarray(atom_types)[equiv] == cfg["nitrogen_type"]))
    in_pose = rmsds <= cfg["pose_max_rmsd_A"]
    eligible_maps = np.flatnonzero(contacts) if contacts.any() else np.arange(len(perms))
    chosen_map = int(eligible_maps[rmsds[eligible_maps].argmin()])
    atom = int(equiv[chosen_map])
    return {"rmsd_A": float(rmsds.min()), "pose": bool(in_pose.any()), "contact": bool(contacts.any()),
            "joint": bool((in_pose & contacts).any()), "mapped_donor_index": atom,
            "mapped_donor_distance_A": float(lengths[atom]), "mapped_donor_tilt_deg": float(angles[atom])}
