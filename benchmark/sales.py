"""The answer key: what is right, read from the sales data by the queries in queries/.

The benchmark reads the key again before every run and compares it with
queries/answers.json, the key that the flows were written for. The self-test and the
scores use that file, so they need no database.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

QUERIES = Path(__file__).parent / "queries"
OWNERS = ("Ethan Brooks", "Marcus Reid")
PERIODS = {  # name -> first day, last day, plan
    "q1": ("2026-01-01", "2026-03-31", None),
    "april": ("2026-04-01", "2026-04-30", None),
    "april_yearly": ("2026-04-01", "2026-04-30", "yearly"),
    "q2": ("2026-04-01", "2026-06-30", None),
    "july": ("2026-07-01", "2026-07-31", None),
    "q3": ("2026-07-01", "2026-08-21", None)}
NEW_RULE = "2026-07-01"  # finance's definition changed for terms that ended from this day on


def connection() -> dict:
    """SALES_URI, SALES_USERNAME, SALES_PASSWORD and SALES_DATABASE. What is not set comes
    from the plugin's own connection; the database is called `sales` unless you say so."""
    return {"uri": os.getenv("SALES_URI") or os.getenv("NEO4J_URI", "bolt://localhost:7687"),
            "username": os.getenv("SALES_USERNAME") or os.getenv("NEO4J_USERNAME", "neo4j"),
            "password": os.getenv("SALES_PASSWORD") or os.getenv("NEO4J_PASSWORD", "password"),
            "database": os.getenv("SALES_DATABASE") or "sales"}


def reader(driver, database: str):
    """A function that runs one of the query files, read only."""
    def run(name: str, **params) -> list[dict]:
        text = (QUERIES / f"{name}.cypher").read_text()
        with driver.session(database=database, default_access_mode="READ") as session:
            return session.run(text, params).data()
    return run


def answer_key(run) -> dict:
    key = {"counts": run("counts")[0],
           "customers": {owner: run("customers_of", owner=owner) for owner in OWNERS},
           "billing": run("billing_rows"), "lost": run("lost_customers"),
           "duplicates": run("crm_duplicates"), "rates": {}}
    for name, (first, last, plan) in PERIODS.items():
        period = {"from": first, "to": last}
        key["rates"][name] = {
            **run("renewal_rate", **period, plan=plan)[0],
            "bought": run("bought_customers", **period),
            "other_tool": [row["name"] for row in run("lost_to_another_tool", **period)]}
    return key


def counted_as_kept(rate: dict) -> list[str]:
    """The bought customers of a period that finance counts as kept, by the rule that held
    when their term ended."""
    return [b["bought"] for b in rate["bought"] if b["ended"] < NEW_RULE or b["moved"]]


def read_key() -> dict:
    from neo4j import GraphDatabase

    c = connection()
    with GraphDatabase.driver(c["uri"], auth=(c["username"], c["password"])) as driver:
        return answer_key(reader(driver, c["database"]))


def stored_key() -> dict:
    return json.loads((QUERIES / "answers.json").read_text())


def fingerprint(key: dict) -> str:
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:12]
