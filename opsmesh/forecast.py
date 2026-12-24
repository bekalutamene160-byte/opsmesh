"""OPSMESH Opportunity Forecasting — explainable, evidence-based, deterministic.

Why this exists (product):
  A business owner looking at 40 leads cannot tell which ones deserve their
  attention today. This module turns the evidence the platform already
  produced (qualification score, research evidence, run outcomes, lead age)
  into a per-lead conversion estimate with a *readable rationale*.

Design rules (the directive: "never invent financial figures or present
unsupported predictions as facts"):
  1. DETERMINISTIC, transparent weighted rules. Every number is reproducible
     from the inputs, and every contribution is listed in the rationale so an
     operator can audit the estimate line by line.
  2. INSUFFICIENT DATA IS A FIRST-CLASS RESULT. A lead with no runs returns
     status="insufficient_data" and NO probability — not a made-up default.
  3. expected_value is None unless the lead carries actual deal-size data.
     OpsMesh does not currently capture budget fields, so the engine says so
     explicitly instead of fabricating a dollar figure.
  4. Probabilities are capped at 0.92 — a forecast is never "certain".
  5. Confidence is derived from data volume (runs + evidence + qualification),
     not asserted.

The output schema is a plain dict (JSON-ready for the API).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Optional

from opsmesh.models import Lead, LeadDisposition, RunRecord, utcnow

# --- Tunable model weights (kept module-level for testability) -----------

W_BASE = 0.20                     # any lead with a run starts here
W_QUALIFICATION = 0.35             # + qualification score (0..1) * weight
W_EVIDENCE_PER_ITEM = 0.02        # + up to 5 evidence items
W_EVIDENCE_CAP = 0.10
W_CONTACTED_BONUS = 0.15          # disposition CONTACTED (email confirmed sent)
P_FAILED_RUN = 0.03               # - per failed run
P_STALE_DAYS = 30                  # - lead older than this with no CONTACTED
P_STALE = 0.05
P_MIN = 0.02                       # clamp floor
P_MAX = 0.92                       # clamp ceiling — never "certain"

DISPOSITION_CAPS = {
    LeadDisposition.DISQUALIFIED: 0.05,
    LeadDisposition.REJECTED: 0.10,
    LeadDisposition.STOPPED: 0.10,
    LeadDisposition.APPROVAL_EXPIRED: 0.15,
    LeadDisposition.FAILED: 0.15,
}

STALE_DAYS = 30


def _clamp(p: float) -> float:
    return max(P_MIN, min(P_MAX, p))


def forecast_opportunity(lead: Lead, runs: list[RunRecord]) -> dict:
    """Compute the opportunity forecast for one lead.

    Args:
        lead: the lead record (disposition, created_at, score).
        runs: ALL runs for this lead (any states).

    Returns a JSON-ready dict. See module docstring for the honesty rules.
    """
    if lead is None:
        return {"status": "error", "message": "No lead record."}

    # A run that has not produced any specialist output yet (state NEW, no
    # research/qualification/draft) is NOT evidence — treat it as no data.
    runs_with_signal = [
        r for r in runs if (r.research or r.qualification or r.draft) is not None
    ]
    if not runs or not runs_with_signal:
        return {
            "status": "insufficient_data",
            "lead_id": lead.id,
            "message": (
                "No workflow results recorded for this lead yet — a conversion "
                "estimate requires at least completed research/qualification."
            ),
            "probability": None,
            "confidence": "none",
        }

    runs_sorted = sorted(runs, key=lambda r: r.updated_at, reverse=True)
    latest = runs_sorted[0]

    contributions: list[dict] = []  # {factor, impact, evidence}

    # --- Base ---
    p = W_BASE
    contributions.append(
        {"factor": "Workflow started", "impact": +W_BASE, "evidence": f"{len(runs)} run(s) recorded"}
    )

    # --- Qualification score (latest run that has one) ---
    latest_q = None
    for r in runs_sorted:
        if r.qualification is not None:
            latest_q = r.qualification
            break
    if latest_q is not None and latest_q.score is not None:
        contribution = round(float(latest_q.score) * W_QUALIFICATION, 4)
        p += contribution
        contributions.append(
            {
                "factor": "Qualification score",
                "impact": +contribution,
                "evidence": (
                    f"{latest_q.status}, score {int(round(float(latest_q.score) * 100))}/100"
                ),
            }
        )

    # --- Research evidence volume ---
    evidence_n = 0
    for r in runs_sorted:
        if r.research is not None and r.research.evidence:
            evidence_n = len(r.research.evidence)
            break
    if evidence_n:
        contribution = min(evidence_n * W_EVIDENCE_PER_ITEM, W_EVIDENCE_CAP)
        contribution = round(contribution, 4)
        p += contribution
        contributions.append(
            {"factor": "Research evidence", "impact": +contribution, "evidence": f"{evidence_n} sources"}
        )

    # --- Disposition ---
    if lead.disposition == LeadDisposition.CONTACTED:
        p += W_CONTACTED_BONUS
        contributions.append(
            {
                "factor": "Email confirmed sent (CONTACTED)",
                "impact": +W_CONTACTED_BONUS,
                "evidence": "Provider confirmed the outreach email was sent",
            }
        )

    # --- Penalties ---
    failed_n = sum(1 for r in runs if str(getattr(r.state, "value", r.state)) == "failed")
    if failed_n:
        penalty = failed_n * P_FAILED_RUN
        p -= penalty
        contributions.append(
            {"factor": "Failed runs", "impact": -penalty, "evidence": f"{failed_n} failed run(s)"}
        )

    age_days = (utcnow() - lead.created_at).days
    if age_days > STALE_DAYS and lead.disposition != LeadDisposition.CONTACTED:
        p -= P_STALE
        contributions.append(
            {
                "factor": "Stale (no contact)",
                "impact": -P_STALE,
                "evidence": f"Lead is {age_days} days old with no confirmed contact",
            }
        )

    # --- Clamp + disposition caps ---
    p = _clamp(p)
    capped = DISPOSITION_CAPS.get(lead.disposition)
    if capped is not None and p > capped:
        p = capped
        contributions.append(
            {
                "factor": f"Disposition cap ({lead.disposition.value})",
                "impact": 0.0,
                "evidence": f"Estimate capped at {capped:.2f} by lead disposition",
            }
        )

    # --- Confidence from data volume ---
    data_points = len(runs) + (2 if latest_q is not None else 0) + (1 if evidence_n else 0)
    if data_points >= 5 and evidence_n >= 3:
        confidence = "high"
    elif data_points >= 2:
        confidence = "medium"
    else:
        confidence = "low"

    # --- Risk indicators (each tied to a concrete signal) ---
    risks: list[dict] = []
    if failed_n:
        risks.append({"risk": "failed_runs", "detail": f"{failed_n} run(s) failed for this lead"})
    if latest_q is not None and float(latest_q.score) < 0.4:
        risks.append(
            {
                "risk": "low_fit",
                "detail": f"Qualification score {int(round(float(latest_q.score) * 100))}/100 — weak ICP fit",
            }
        )
    for r in runs_sorted:
        state = str(getattr(r.state, "value", r.state))
        if state == "rejected":
            risks.append({"risk": "human_rejected", "detail": "A previous outreach draft was rejected at the approval gate"})
            break
    if age_days > STALE_DAYS and lead.disposition != LeadDisposition.CONTACTED:
        risks.append({"risk": "stale", "detail": f"No confirmed contact in {age_days} days"})
    if lead.disposition == LeadDisposition.DISQUALIFIED:
        risks.append({"risk": "disqualified", "detail": "Lead is currently disqualified"})

    # --- Recommended next action (rule-based, explainable) ---
    state = str(getattr(latest.state, "value", latest.state))
    if lead.disposition == LeadDisposition.CONTACTED:
        next_action = "Follow up within 7 days — outreach was sent and no reply tracking exists yet."
    elif state in ("awaiting_approval", "awaiting_evidence_review"):
        next_action = "A decision is waiting on you in the Approvals inbox — this is blocking the pipeline."
    elif state == "failed":
        next_action = "Inspect the run failure in Agent Operations, then retry as a new run."
    elif latest_q is not None and latest_q.status == "DISQUALIFIED":
        next_action = "Low priority — disqualified by evidence. Revisit only if new information arrives."
    elif latest_q is not None and latest_q.status == "NEEDS_REVIEW":
        next_action = "Qualification flagged for review — confirm the evidence before investing more."
    else:
        next_action = "Run is progressing; no operator action required right now."

    # --- Timeframe: only when there is engagement evidence, labeled ---
    timeframe = None
    if lead.disposition == LeadDisposition.CONTACTED:
        timeframe = {
            "estimate": "weeks-to-months",
            "basis": "outreach sent; no reply data yet",
            "confidence": "low",
        }

    return {
        "status": "ok",
        "lead_id": lead.id,
        "probability": round(p, 2),
        "confidence": confidence,
        "expected_value": None,
        "expected_value_note": (
            "OpsMesh has not captured deal-size or budget data for this lead — "
            "value estimation is intentionally omitted rather than invented."
        ),
        "risks": risks,
        "next_action": next_action,
        "timeframe": timeframe,
        "rationale": contributions,
        "generated_from": {
            "runs": len(runs),
            "evidence_sources": evidence_n,
            "latest_state": state,
            "disposition": lead.disposition.value if hasattr(lead.disposition, "value") else str(lead.disposition),
        },
    }


__all__ = ["forecast_opportunity"]
