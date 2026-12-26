"""The rule steps of the review. Each one runs a query of queries/ against the sales data and
applies a rule that the team has settled. None of them calls a model or reads a ticket's text."""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path

QUERIES = Path(__file__).parent / "queries"
# The learnings each step was written from. `review.py deploy` links them in the memory graph.
COMPILED_FROM = {
    "select_due": ["l1", "l2"],
    "check_quotes": ["l3"],
    "check_offers": ["l3"],
    "finance_rate": ["l4"],
}
_driver = None


class PolicyMismatch(Exception):
    """The quoting system and the rule in this file disagree."""


class NothingFound(Exception):
    """A query that always finds rows found none, so the query or the data is broken."""


def read(name: str, **params) -> list[dict]:
    """Runs one query file, read only. The settings are those of the benchmark: SALES_URI and so on."""
    global _driver
    if _driver is None:
        from neo4j import GraphDatabase
        _driver = GraphDatabase.driver(
            os.getenv("SALES_URI") or os.getenv("NEO4J_URI", "bolt://localhost:7687"),
            auth=(os.getenv("SALES_USERNAME") or os.getenv("NEO4J_USERNAME", "neo4j"),
                  os.getenv("SALES_PASSWORD") or os.getenv("NEO4J_PASSWORD", "password")),
            notifications_min_severity="OFF")
    text = (QUERIES / f"{name}.cypher").read_text()
    with _driver.session(database=os.getenv("SALES_DATABASE") or "sales",
                         default_access_mode="READ") as session:
        return session.run(text, params).data()


def ids(state: dict) -> list[int]:
    return [customer["customer_id"] for customer in state["due"]]


def add(state: dict, found: dict[int, dict]) -> dict:
    """The findings so far, with one step's findings added. Keys are strings, as the saved state has them."""
    findings = {key: dict(value) for key, value in state.get("findings", {}).items()}
    for customer_id, new in found.items():
        findings.setdefault(str(customer_id), {}).update(new)
    return {"findings": findings}


def select_due(state: dict) -> dict:
    due = read("select_due", start=state["window_start"], end=state["window_end"])
    if not due:
        raise NothingFound("no customer has a term that ends in the window")
    return {"due": due}


def flag_payments(state: dict) -> dict:
    rows = read("flag_payments", customer_ids=ids(state), as_of=state["as_of"])
    if not sum(row["payments"] for row in rows):
        raise NothingFound("no customer in the review has any payment")
    return add(state, {row["customer_id"]: {"failed_payments": row["failed"], "failure_reasons": row["reasons"],
                                            "newest_payment": row["newest"]}
                       for row in rows if row["failed"]})


def flag_tickets(state: dict) -> dict:
    found: dict[int, dict] = {}
    for row in read("flag_tickets", customer_ids=ids(state), as_of=state["as_of"]):
        findings = found.setdefault(row["customer_id"], {"tickets": []})
        findings["tickets"].append(row["ticket_id"])
        findings["newest_ticket"] = row["created"]    # the query returns them by date
    return add(state, found)


def needs_approval(discount_pct: float, term_months: int) -> bool:
    return term_months > 12 and discount_pct > 20


def check_quote(quote: dict) -> dict:
    required = needs_approval(quote["discount_pct"], quote["term_months"])
    if required != quote["approval_required"]:
        raise PolicyMismatch(quote["quote_id"])
    return {"needs_approval": required, "approved_by": quote["approved_by"]}


def check_quotes(state: dict) -> dict:
    found = {}
    for quote in read("open_quotes", customer_ids=ids(state)):
        checked = check_quote(quote) if quote["quote_id"] else {}
        found[quote["customer_id"]] = {"quote": {
            key: quote[key] for key in ("quote_id", "stage", "next_step", "discount_pct", "term_months")} | checked}
    return add(state, found)


NEW_RULE = "2026-07-01"


def finance_rate(state: dict) -> dict:
    """Renewed terms, and the bought customers that finance counts as kept: any before July 1, 2026, and
    since then those whose seats show in the buyer's next term."""
    as_of = date.fromisoformat(state["as_of"])
    start = date(as_of.year, 3 * ((as_of.month - 1) // 3) + 1, 1)
    period = {"from": start.isoformat(), "to": state["as_of"]}
    rate = read("renewal_rate", **period, plan=None)[0]
    moved = [row["bought"] for row in read("bought_customers", **period) if row["ended"] < NEW_RULE or row["moved"]]
    kept = rate["renewed"] + len(moved)
    return {"finance_rate": {**period, "due": rate["due"], "kept": kept, "bought": moved,
                             "percent": round(100 * kept / rate["due"], 1)}}


def check_offers(state: dict) -> dict:
    """Applies the approval rule to every offer that an owner proposed."""
    offers = []
    for decision in state.get("decisions", []):
        if decision.get("offer"):
            offer = decision["offer"]
            offers.append({**offer, "customer_id": decision["customer_id"], "name": decision["name"],
                           "owner": decision["owner"],
                           "needs_approval": needs_approval(offer["discount_pct"], offer["term_months"])})
    return {"offers": offers}
