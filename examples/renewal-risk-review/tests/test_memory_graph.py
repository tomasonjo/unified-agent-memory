"""Questions, answers, and the run's record in a memory graph. Runs only with REVIEW_TEST_DATABASE=<an empty database>."""
import os
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import memory

DATABASE = os.getenv("REVIEW_TEST_DATABASE")
pytestmark = pytest.mark.skipif(not DATABASE, reason="REVIEW_TEST_DATABASE is not set")
NOTE = {"customer_id": 7, "name": "Dunmore North", "arr_usd": 83467.8, "end_date": "2026-09-24", "note": "They sent a PO.",
        "as_of": "2026-08-21", "meanwhile": None, "term_months": 12}


@pytest.fixture
def run_id(monkeypatch):
    monkeypatch.setenv("NEO4J_DATABASE", DATABASE)
    monkeypatch.setenv("UAM_PROJECT_ID", f"review-test-{uuid.uuid4().hex[:8]}")
    monkeypatch.setenv("UAM_USER_ID", "hannah@company.com")
    from common import load_env
    load_env()
    run = f"review-{uuid.uuid4().hex[:8]}"
    memory.Recorder(run).write(("SessionStart", {"source": "startup"}))
    return run


def answer(run_id, words):
    with memory.session() as db:
        db.run("MATCH (q:Question {id: $id}) SET q.status = 'answered', q.quote = $words, q.answer = $words",
               id=f"question:{run_id}:7", words=words).consume()


def test_a_second_call_leaves_no_second_question(run_id):
    first = memory.leave_questions(run_id, "arjun@company.com", [NOTE])
    assert len(first) == 1 and first[0]["text"].startswith("Dunmore North ($83,468 a year, term ends September 24)")
    assert memory.leave_questions(run_id, "arjun@company.com", [NOTE]) == []


def test_an_answer_reaches_this_run_and_the_next(run_id):
    memory.leave_questions(run_id, "arjun@company.com", [NOTE])
    assert memory.answers(run_id, "arjun@company.com")[7]["status"] == "open"
    answer(run_id, "Offer 25% for 24 months.")
    decision = memory.decisions("arjun@company.com", [NOTE], memory.answers(run_id, "arjun@company.com"))[0]
    assert decision["status"] == "decided" and decision["offer"] == {"discount_pct": 25.0, "term_months": 24}
    assert memory.earlier_answers(run_id) == {}
    assert memory.earlier_answers("next") == {
        "7": {"day": "2026-08-21", "text": "arjun@company.com, review of 2026-08-21: Offer 25% for 24 months."}}


def test_the_drafters_stand_on_branches_of_their_own(run_id):
    recorder = memory.Recorder(run_id)
    recorder.step("select_due", {"due": []})
    recorder.drafter({"customer_id": 7, "risk": "low", "note": "They sent a PO."})
    recorder.step("collect", {"notes": []})
    with memory.session() as db:
        main = db.run("MATCH (:Session {session_id: $run})-[:FIRST_EVENT]->(first) MATCH (first)-[:NEXT*0..]->(e) "
                      "RETURN collect(coalesce(e.tool_name, e.event_name)) AS names", run=run_id).single()["names"]
        harness = db.run("MATCH (s:Session {session_id: $run}) RETURN s.harness AS h", run=run_id).single()["h"]
    assert main == ["SessionStart", "select_due", "collect"] and harness
