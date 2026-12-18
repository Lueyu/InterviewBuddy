"""Legacy repository scans preserve honest coverage boundaries, never competence scores."""
from app.domains.project import static_analyzer as analyzer


def test_legacy_scans_hide_old_scores_and_do_not_invent_historical_read_counts():
    normalize = getattr(analyzer, "coverage_for_scan", None)
    assert callable(normalize), "legacy scans need an honest coverage view"
    legacy = {"matrix": [{"key": "backend", "level": 5, "findings": 9}], "stats": {"files": 9, "truncated": True}}
    coverage = normalize(legacy)
    assert coverage["history_unknown"] is True
    assert coverage["files_total"] == 9
    assert coverage["files_read"] is None
    assert coverage["files_sampled"] is None
    assert coverage["domains"] == []
    assert "matrix" not in coverage


def test_scan_api_view_does_not_serialize_legacy_ability_matrix():
    from app.api.v1.projects import _scan_view
    from app.models.project import ProjectScan

    scan = ProjectScan(id=1, stats={"matrix": [{"level": 5}], "stats": {"files": 9}})
    view = _scan_view(scan)
    assert "matrix" not in view["stats"]
    assert view["stats"]["coverage"]["files_read"] is None
