"""Offline (no-LLM) policy for the Compliance Agent: drafts the note from the rule results and asks for sign-off."""

from __future__ import annotations

from typing import Any

from app.adk.offline_model import Conversation, call


def policy(conv: Conversation) -> Any:
    f = conv.facts
    if not f:
        return "The Compliance Agent reviews held activations and order intents; nothing to review."
    if not f.get("followup"):
        if not conv.called("get_compliance_review"):
            return call("get_compliance_review", review_id=f["review_id"])
        if not conv.called("get_subject_context"):
            return call("get_subject_context", review_id=f["review_id"])
        if not conv.called("draft_decision_note"):
            failed = f.get("failed_rules") or []
            facts = "; ".join(r["detail"] for r in failed) or "No failed rule recorded."
            rules = "; ".join(f"{r['rule']} ({r['basis']})" for r in failed) or "-"
            outcome = f.get("suggested_outcome") or "REQUEST_INFO"
            why = {"REJECT": "The failed rule protects the firm or the client and nothing in the context offsets it.",
                   "APPROVE_OVERRIDE": "The breach is procedural and bounded; an override with a recorded reason is "
                                       "reasonable if the officer agrees.",
                   "REQUEST_INFO": "The officer should confirm the client's suitability or the parameter change "
                                   "with the PM before deciding."}[outcome]
            return call("draft_decision_note", review_id=f["review_id"], facts=facts, rule_applied=rules,
                        suggested_outcome=outcome, rationale=why)
    if not conv.called("propose_signoff"):
        return call("propose_signoff", review_id=f["review_id"])
    proposal = conv.last("propose_signoff")
    if isinstance(proposal, dict) and proposal.get("proposal_id") and proposal.get("status") == "DRAFT" \
            and not conv.called("request_compliance_signoff"):
        return call("request_compliance_signoff", proposal_id=proposal["proposal_id"])
    if conv.errors.get("request_compliance_signoff"):
        return "The compliance officer rejected the request; the subject stays blocked."
    result = conv.last("request_compliance_signoff")
    if isinstance(result, dict) and result.get("status") == "released":
        return f"Signed off by {result.get('signed_off_by')}: {result.get('summary')}."
    return "Sign-off could not be requested; the subject stays on hold."
