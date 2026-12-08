"""Single predeclared, coordination-gated credit for the Vina Fe–N overlap."""
import numpy as np

from coordipose.experiments.heme_axial.scoring.axial import axial_delta


# AutoDock Vina 1.2.7, atom_constants.h (XS_TYPE_Met_D, XS_TYPE_N_A)
# and vina.h (repulsion and rotatable-bond weights).
METAL_RADIUS_A = 1.2
ACCEPTOR_N_RADIUS_A = 1.8
VINA_REPULSION_WEIGHT = 0.840245
Q86_TORSION_SCALE = 1.0 / (1.0 + 5 * 0.05846)


def adjusted_delta(xyz, atom_types, site, cfg, torsion_scale):
    """Return the unchanged axial term, one additional credit, and donor index.

    Approximate the unsmoothed single-pair repulsion in the Vina score units.
    Cap the credit at the frozen ideal-distance repulsion so compressed contacts
    retain their extra steric cost. The frozen axial Gaussian weights both
    distance and tilt, and already excludes receptor-occupied faces.
    """
    if not 0.0 < torsion_scale <= 1.0:
        raise ValueError("Torsion scale must be finite and in (0, 1].")
    coords = np.asarray(xyz, dtype=float)
    old, donor = axial_delta(coords, atom_types, site, cfg)
    if donor is None:
        return old, 0.0, None
    distance = np.linalg.norm(coords[donor] - site.fe)
    radius = METAL_RADIUS_A + ACCEPTOR_N_RADIUS_A
    overlap = max(0.0, radius - distance)
    ideal_overlap = max(0.0, radius - cfg["optimal_distance_A"])
    gated_fraction = -old / cfg["well_depth_kcal_mol"]
    extra = -torsion_scale * VINA_REPULSION_WEIGHT * min(overlap, ideal_overlap)**2 * gated_fraction
    return old, float(extra), donor
