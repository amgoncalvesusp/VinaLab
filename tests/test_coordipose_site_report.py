import pytest

from core.result_series import receptor_site_terms


def site(index, metal, term):
    return (f"CoordiPose site index={index} metal={metal} center=1,2,3 "
            f"receptor_donors=3 term={term} axis=1,0,0")


def test_multisite_terms_record_native_choices_and_ignore_identical_repeats():
    block = [site(15, "Zn", "directional"), site(8, "Zn", "radial"),
             site(99, "Co", "vinardo"), "CoordiPose receptor site counts: Zn=2 Co=1"]
    assert receptor_site_terms(block * 2) == "Zn[8]=radial, Zn[15]=directional, Co[99]=vinardo"


def test_native_zero_is_distinct_from_legacy_or_incomplete_output():
    assert receptor_site_terms(["CoordiPose receptor site counts: Zn=0 Co=0"]) == "Zn=0, Co=0"


@pytest.mark.parametrize("lines", [
    [],
    [site(3, "Zn", "radial")],
    [site(3, "Zn", "radial"), "CoordiPose receptor site counts: Zn=2 Co=0"],
    [site(3, "Co", "radial"), site(3, "Co", "vinardo"), "CoordiPose receptor site counts: Zn=0 Co=1"],
    ["CoordiPose site index=3 metal=Zn term=unknown", "CoordiPose receptor site counts: Zn=0 Co=0"],
    ["CoordiPose receptor site counts: Zn=1 Co=0", "CoordiPose receptor site counts: Zn=0 Co=0"],
])
def test_missing_or_inconsistent_evidence_does_not_claim_a_receptor_treatment(lines):
    assert receptor_site_terms(lines) is None
