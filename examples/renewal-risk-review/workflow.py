"""The review as a LangGraph workflow: which steps there are, what they share, and what runs next."""
from __future__ import annotations

import operator
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy, Send, interrupt
from neo4j.exceptions import ServiceUnavailable

import memory
import steps
from drafter import ModelUnavailable, draft_note


class ReviewState(TypedDict, total=False):
    run_id: str
    as_of: str
    window_start: str
    window_end: str
    due: list[dict]
    findings: dict[str, dict]
    finance_rate: dict
    learnings: list[dict]
    earlier: dict[str, dict]
    notes: Annotated[list[dict], operator.add]
    decisions: Annotated[list[dict], operator.add]
    offers: list[dict]
    report: str


OUTAGES = RetryPolicy(max_attempts=3, initial_interval=5.0, retry_on=(ServiceUnavailable, ModelUnavailable))


def read_memory(state: ReviewState) -> dict:
    compiled = [ref for refs in steps.COMPILED_FROM.values() for ref in refs]
    return {"learnings": memory.search(exclude=compiled), "earlier": memory.earlier_answers(state["run_id"])}


def to_drafters(state: ReviewState) -> list[Send] | str:
    """One drafter for each customer with tickets to read."""
    sends = []
    for customer in state["due"]:
        findings = state["findings"].get(str(customer["customer_id"]), {})
        if findings.get("tickets"):
            sends.append(Send("draft_note", {
                "as_of": state["as_of"], "customer": customer, "findings": findings,
                "learnings": state["learnings"], "earlier": state["earlier"].get(str(customer["customer_id"]), {}).get("text")}))
    return sends or "collect"


def collect(state: ReviewState) -> dict:
    """Runs once, after the last drafter. A failed payment without a ticket needs no reading."""
    drafted = {note["customer_id"] for note in state.get("notes", [])}
    notes = []
    for customer in state["due"]:
        findings = state["findings"].get(str(customer["customer_id"]), {})
        if findings.get("failed_payments") and customer["customer_id"] not in drafted:
            count = findings["failed_payments"]
            notes.append({**customer, "risk": "payment", "reasons": [], "claims": [],
                          "note": f"{count} failed payment{'s' if count > 1 else ''} in the last 90 days "
                                  f"({', '.join(findings['failure_reasons'])}), and no ticket about it."})
    return {"notes": notes}


def answered_before(findings: dict, earlier: dict | None) -> bool:
    """The owner answered in an earlier review, and every ticket and failed payment is older than that review."""
    newest = max(findings.get("newest_ticket") or "", findings.get("newest_payment") or "")
    return bool(earlier) and newest < earlier["day"]


def needs_decision(note: dict, findings: dict) -> bool:
    """A failed payment alone goes to the account executive. Without one, it stands in the report."""
    if note["risk"] in ("medium", "high", "unread") or note["claims"]:
        return True
    return bool(findings.get("failed_payments") and note["owner"])


def to_owners(state: ReviewState) -> list[Send] | str:
    """One review for each owner who has something to decide. The report lists the other notes."""
    by_owner: dict[str, list[dict]] = {}
    for note in state["notes"]:
        findings = state["findings"].get(str(note["customer_id"]), {})
        earlier = state["earlier"].get(str(note["customer_id"]))
        if not needs_decision(note, findings) or answered_before(findings, earlier):
            continue
        known = []
        if findings.get("failed_payments"):
            known.append(f"{findings['failed_payments']} failed payment(s) in the last 90 days.")
        if note["claims"]:
            named = ", ".join(sorted({claim["ticket"] for claim in note["claims"]}))
            known.append(f"{named} states something about a discount, a price, or an approval, or addresses an AI. "
                         "No record confirms it.")
        by_owner.setdefault(note["owner"] or memory.REVOPS, []).append({
            **note, "as_of": state["as_of"], "meanwhile": " ".join(known) or None,
            "term_months": (findings.get("quote") or {}).get("term_months")})
    return [Send("review", {"owner": owner, "notes": notes})
            for owner, notes in sorted(by_owner.items())] or "check_offers"


def review(task: dict) -> dict:
    """Waits until the owner has decided. Nothing may stand before the interrupt: it would run again."""
    return {"decisions": interrupt({"owner": task["owner"], "notes": task["notes"]})}


def write_report(state: ReviewState) -> dict:
    import report
    return {"report": report.write(state, memory.changed_rules(steps.COMPILED_FROM))}


def build() -> StateGraph:
    builder = StateGraph(ReviewState)
    for name, step in (("select_due", steps.select_due), ("flag_payments", steps.flag_payments),
                       ("flag_tickets", steps.flag_tickets), ("check_quotes", steps.check_quotes),
                       ("finance_rate", steps.finance_rate), ("read_memory", read_memory),
                       ("draft_note", draft_note), ("collect", collect), ("review", review),
                       ("check_offers", steps.check_offers), ("write_report", write_report)):
        builder.add_node(name, step, retry_policy=OUTAGES,
                         metadata={"compiled_from": steps.COMPILED_FROM.get(name, [])})
    builder.add_edge(START, "select_due")
    builder.add_edge("select_due", "flag_payments")
    builder.add_edge("flag_payments", "flag_tickets")
    builder.add_edge("flag_tickets", "check_quotes")
    builder.add_edge("check_quotes", "finance_rate")
    builder.add_edge("finance_rate", "read_memory")
    builder.add_conditional_edges("read_memory", to_drafters, ["draft_note", "collect"])
    builder.add_edge("draft_note", "collect")
    builder.add_conditional_edges("collect", to_owners, ["review", "check_offers"])
    builder.add_edge("review", "check_offers")
    builder.add_edge("check_offers", "write_report")
    builder.add_edge("write_report", END)
    return builder
