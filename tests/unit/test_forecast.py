"""OpsMesh 2.0 — Opportunity Forecasting tests.

The forecast engine must be deterministic, explainable, and honest:
  - no runs -> insufficient_data (NO probability invented)
  - expected_value is always None unless real deal-size data exists
  - every probability has a rationale list an operator can audit
  - probabilities are capped below 1.0
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from opsmesh.forecast import forecast_opportunity
from opsmesh.models import (
    EvidenceItem,
    Lead,
    QualificationResult,
    ResearchResult,
    RunRecord,
    utcnow,
)
from opsmesh.state_machine import State


WS = "ws_test"


def _lead(disposition=None, age_days: int = 0, **kw) -> Lead:
    lead = Lead(
        workspace_id=WS,
        company="Acme Corp",
        contact_email="founder@acme.com",
        industry="Software",
        source="manual",
    )
    if disposition is not None:
        from opsmesh.models import LeadDisposition

        lead.disposition = LeadDisposition(disposition)
    lead.created_at = utcnow() - timedelta(days=age_days)
    for k, v in kw.items():
        setattr(lead, k, v)
    return lead


def _run(state: State = State.SENT, score: float = 0.8, evidence: int = 3) -> RunRecord:
    run = RunRecord(workspace_id=WS, lead_id="lead_1")
    run.state = state
    run.research = ResearchResult(
        summary="s",
        sufficient_for_qualification=True,
        evidence=[
            EvidenceItem(id=f"ev{i}", source="web", content="c", title="t")
            for i in range(evidence)
        ],
    )
    run.qualification = QualificationResult(
        status="QUALIFIED", score=score, reasoning="fit"
    )
    return run


def test_no_runs_is_insufficient_data():
    f = forecast_opportunity(_lead(), [])
    assert f["status"] == "insufficient_data"
    assert f["probability"] is None
    assert "no workflow results" in f["message"].lower()


def test_empty_new_run_is_still_insufficient_data():
    """A run sitting at NEW with no specialist output is not evidence."""
    from opsmesh.models import RunRecord

    empty_run = RunRecord(workspace_id=WS, lead_id="lead_1")  # state NEW, no results
    f = forecast_opportunity(_lead(), [empty_run])
    assert f["status"] == "insufficient_data"
    assert f["probability"] is None


def test_expected_value_never_invented():
    f = forecast_opportunity(_lead("contacted"), [_run()])
    assert f["status"] == "ok"
    assert f["expected_value"] is None
    assert f["expected_value_note"]  # the engine explains WHY there is no value


def test_probability_is_deterministic_and_capped():
    lead = _lead("contacted")
    runs = [_run()]
    a = forecast_opportunity(lead, runs)
    b = forecast_opportunity(lead, runs)
    assert a["probability"] == b["probability"]
    assert a["probability"] <= 0.92  # never "certain"
    assert a["probability"] >= 0.02


def test_contacted_beats_new():
    contacted = forecast_opportunity(_lead("contacted"), [_run()])
    fresh = forecast_opportunity(_lead("new"), [_run()])
    assert contacted["probability"] > fresh["probability"]


def test_failed_runs_lower_the_estimate():
    good = forecast_opportunity(_lead(), [_run()])
    with_failures = forecast_opportunity(_lead(), [_run(), _run(state=State.FAILED)])
    assert with_failures["probability"] < good["probability"]
    assert any(r["factor"] == "Failed runs" for r in with_failures["rationale"])


def test_disqualified_lead_capped():
    f = forecast_opportunity(_lead("disqualified"), [_run(score=0.9, evidence=5)])
    assert f["probability"] <= 0.05
    assert any(r["risk"] == "disqualified" for r in f["risks"])


def test_stale_lead_penalized_and_flagged():
    f = forecast_opportunity(_lead(age_days=45), [_run()])
    assert any(r["risk"] == "stale" for r in f["risks"])
    assert any("Stale" in r["factor"] for r in f["rationale"])


def test_rationale_lists_audit_factors():
    f = forecast_opportunity(_lead("contacted"), [_run()])
    factors = [r["factor"] for r in f["rationale"]]
    assert "Workflow started" in factors
    assert "Qualification score" in factors
    assert "Email confirmed sent (CONTACTED)" in factors
    # every rationale entry carries evidence text
    assert all(r["evidence"] for r in f["rationale"])


def test_low_score_flags_risk():
    f = forecast_opportunity(_lead(), [_run(score=0.3)])
    assert any(r["risk"] == "low_fit" for r in f["risks"])


def test_confidence_grows_with_data():
    low = forecast_opportunity(_lead(), [_run(evidence=1)])
    high = forecast_opportunity(_lead("contacted"), [_run(), _run(), _run(evidence=5)])
    assert high["confidence"] in ("medium", "high")
    rank = {"none": 0, "low": 1, "medium": 2, "high": 3}
    assert rank[high["confidence"]] >= rank[low["confidence"]]


def test_next_action_actionable():
    f = forecast_opportunity(_lead(), [_run(state=State.AWAITING_APPROVAL)])
    assert "Approvals" in f["next_action"]


def test_timeframe_only_with_contacted_and_labeled_low_confidence():
    no_contact = forecast_opportunity(_lead("new"), [_run()])
    assert no_contact["timeframe"] is None
    contacted = forecast_opportunity(_lead("contacted"), [_run()])
    assert contacted["timeframe"] is not None
    assert contacted["timeframe"]["confidence"] == "low"
