"""The rule steps against the sample sales data. Skipped where that database is not loaded."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import memory  # noqa: F401 - puts the plugin's hooks on the path
import review
import steps

AS_OF = "2026-08-21"


@pytest.fixture(scope="module")
def state():
    from common import load_env
    load_env()
    try:
        quotes = steps.read("all_quotes")
    except Exception as error:
        pytest.skip(f"no sales data: {error}")
    state = {**review.first_input(AS_OF), "quotes": quotes}
    for step in (steps.select_due, steps.flag_payments, steps.flag_tickets, steps.check_quotes, steps.finance_rate):
        state.update(step(state))
    return state


def test_approval_rule_agrees_with_every_quote(state):
    quotes = state["quotes"]
    assert all(steps.needs_approval(q["discount_pct"], q["term_months"]) == q["approval_required"] for q in quotes)
    assert len(quotes) == 2990
    assert sum(q["discount_pct"] > 20 for q in quotes) == 115
    assert sum(q["approval_required"] for q in quotes) == 27


def test_what_the_steps_find(state):
    found = state["findings"].values()
    assert len(state["due"]) == 302
    assert sum("failed_payments" in f for f in found) == 12
    assert sum(f.get("failed_payments", 0) for f in found) == 14
    assert sum("tickets" in f for f in found) == 92
    assert sum(len(f.get("tickets", [])) for f in found) == 123
    assert sum(bool(f.get("quote", {}).get("needs_approval")) for f in found) == 4


def test_finance_rate(state):
    rate = state["finance_rate"]
    assert (rate["kept"], rate["due"], rate["percent"]) == (289, 331, 87.3)
