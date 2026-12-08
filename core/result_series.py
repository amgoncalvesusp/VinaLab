"""Group independent docking searches before comparing their pose scores."""

import re
from collections.abc import Iterable


COORDIPOSE_MODELS = {"coordipose": "CoordiPose", "coordipose-radial": "CoordiPose radial"}
_SITE_RECORD = re.compile(
    r"CoordiPose site index=([0-9]+) metal=(Zn|Co) center=\S+ receptor_donors=[0-9]+ "
    r"term=(directional|radial|vinardo)(?: axis=\S+)?"
)
_SITE_TOTALS = re.compile(r"CoordiPose receptor site counts: Zn=([0-9]+) Co=([0-9]+)")


def receptor_site_terms(lines: Iterable[str]) -> str | None:
    """Summarize complete native receptor assignments, independently of pose contacts."""
    sites: dict[int, tuple[str, str]] = {}
    totals: set[tuple[int, int]] = set()
    for line in lines:
        if match := _SITE_RECORD.fullmatch(line):
            index, metal, term = match.groups()
            entry = (metal, term)
            if sites.setdefault(int(index), entry) != entry:
                return None
        elif match := _SITE_TOTALS.fullmatch(line):
            totals.add((int(match[1]), int(match[2])))
        else:
            return None
    observed = tuple(sum(metal == element for metal, term in sites.values()) for element in ("Zn", "Co"))
    if totals != {observed}:
        return None
    if not sites:
        return "Zn=0, Co=0"
    return ", ".join(f"{metal}[{index}]={term}" for index, (metal, term) in sorted(sites.items()))


def has_coordipose_results(rows: list[dict]) -> bool:
    return any(row.get("scoring_key") in COORDIPOSE_MODELS for row in rows)


def group_pose_series(rows: list[dict]) -> dict[tuple[str, str], list[dict]]:
    """Keep separate scoring functions identifiable in mixed CoordiPose results."""
    labels = {row.get("scoring_function") or row.get("scoring_key", "") for row in rows}
    separate = len(labels) > 1 and has_coordipose_results(rows)
    grouped: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        ligand = str(row.get("ligand_name", ""))
        label = (row.get("scoring_function") or row.get("scoring_key", "")) if separate else ""
        grouped.setdefault((ligand, label), []).append(row)
    return grouped
