from itertools import islice

import pytest

from core.combined_search import POSTPROCESS_CPU_SECONDS, allocate_quota, trial_seeds


def test_same_search_quota_split_for_each_arm():
    remaining = 8.0 - POSTPROCESS_CPU_SECONDS
    assert allocate_quota("d2", 8.0) == {"d2": remaining}
    assert allocate_quota("graph", 8.0) == {"graph": remaining}
    assert allocate_quota("combined", 8.0) == {"d2": remaining / 2, "graph": remaining / 2}


@pytest.mark.parametrize("seconds", [float("nan"), float("inf"), 0, 1])
def test_invalid_cpu_budgets(seconds):
    with pytest.raises(ValueError, match="CPU"):
        allocate_quota("combined", seconds)


def test_seed_schedule_starts_at_requested_seed_and_has_no_duplicates():
    schedule = list(islice(trial_seeds(22037), 100))
    assert schedule[0] == 22037
    assert len(set(schedule)) == 100
    assert all(0 < seed <= 2147483647 for seed in schedule)


def test_fixed_score_excludes_different_and_outside_grid_results():
    from core.combined_search_app import parse_fixed_score

    valid = (b"CoordiPose 0.1.0-d2 (AutoDock Vina v1.2.7)\n"
             b"Scoring function : coordipose-radial\n"
             b"CoordiPose site index=21 metal=Co center=1,2,3 receptor_donors=3 term=radial axis=0,1,0\n"
             b"Estimated Free Energy of Binding   : -9.116 (kcal/mol) [=(1)+(2)+(3)-(4)]\n")
    assert parse_fixed_score(valid, (1, 2, 3)) == (-9.116, "radial")
    with pytest.raises(ValueError, match="outside"):
        parse_fixed_score(valid + b"WARNING: pose outside the grid box", (1, 2, 3))
    with pytest.raises(ValueError, match="site"):
        parse_fixed_score(valid, (0, 0, 0))


def test_fixed_score_reads_versioned_model_units():
    from core.combined_search_app import parse_fixed_score

    modern = (b"CoordiPose 0.1.1-d2 (AutoDock Vina v1.2.7)\n"
              b"Scoring function : coordipose-radial\n"
              b"CoordiPose site index=21 metal=Co center=1,2,3 receptor_donors=3 term=radial axis=0,1,0\n"
              b"CoordiPose score : -7.307 (model units)\n")
    assert parse_fixed_score(modern, (1, 2, 3)) == (-7.307, "radial")
    with pytest.raises(ValueError, match="model units"):
        parse_fixed_score(modern.replace(b"model units", b"kcal/mol"), (1, 2, 3))
    with pytest.raises(ValueError, match="version"):
        parse_fixed_score(modern.replace(b"0.1.1-d2", b"4.0.0"), (1, 2, 3))


def test_app_ranking_stops_when_budget_expires(tmp_path, monkeypatch):
    from core import combined_search_app as app
    from core.combined_budget import BudgetExhausted

    calls = []

    def stop(*args):
        calls.append(args)
        raise BudgetExhausted("cutoff")

    monkeypatch.setattr(app, "_score_pose", stop)
    rows = [dict(pose_id=key, path=f"poses/{key}.pdbqt") for key in ("a", "b", "c")]
    ranked, summary = app._rank_poses(rows, tmp_path, None, None, (0, 0, 0), lambda: False, unit="kcal/mol")
    assert len(calls) == 1
    assert not summary["complete"]
    assert [(row["pose_id"], row["status"]) for row in ranked] == [(key, "unscored") for key in ("a", "b", "c")]


def test_empty_app_ranking_respects_cancellation(tmp_path):
    from core.combined_budget import SearchCancelled
    from core.combined_search_app import _rank_poses

    with pytest.raises(SearchCancelled):
        _rank_poses([], tmp_path, None, None, (0, 0, 0), lambda: True, unit="kcal/mol")
