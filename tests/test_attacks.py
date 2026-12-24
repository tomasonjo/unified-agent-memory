"""Ways around the promises: words that are nobody's or somebody else's, keys
that slip into the store, answers that get lost, and calls without an end."""

from __future__ import annotations

import pytest

import episodes
import extract_learnings as el
import learnings
import log_event
import maintain
import notices
import questions
import recall
import serving
from conftest import MARIA, PROJECT, ScriptedModel, capture, learning, turn, verdict
from test_questions import SIGNER, Run, answer, person, status
from test_serving import (
    ALEX, REVISE, SAM, TABLE_PREFERENCE, as_user, prompt_payload, revise, sams_session, start,
    vectors,  # noqa: F401
)
from test_task_drafts import brief, calls, decide, drafted, says, shown  # noqa: F401

KEY = "sk-ant-api03-" + "aB3dE" * 18
CONFIRMS = {"learnings": [], "applied": [], "feedback": [
    {"target": "#l1", "verdict": "confirm", "message": "m1"}]}
NOTHING = {"learnings": [], "applied": [], "feedback": []}
SCHEDULED = "CLAUDE_CODE_HOST_SCHEDULED_RUN"


@pytest.fixture
def report(graph):
    """#l1, which an agent reported and session s1 received."""
    graph.session.run(
        "MERGE (c:DisplayIdCounter {prefix: 'l'}) SET c.value = 1 "
        "CREATE (:Learning {id: 'id-l1', display_id: 'l1', kind: 'fact', scope: 'project', "
        "project_id: $p, user_id: $u, status: 'candidate', origin: 'agent_reported', "
        "statement: 'Tessel Print always renews late.', created_at: datetime()})",
        p=PROJECT, u=MARIA).consume()
    event = capture("s1", "SessionStart", source="startup")
    graph.session.execute_write(serving.record_delivery, event, None, "recap", ["id-l1"])
    return graph


def attended(graph, value: bool) -> None:
    graph.session.run("MATCH (e:SessionEvent {event_name: 'UserPromptSubmit'}) "
                      "SET e.attended = $v", v=value).consume()


def origin(graph) -> str:
    return graph.value("MATCH (l:Learning {display_id: 'l1'}) RETURN l.origin")


def stored(graph) -> str:
    """Everything the store holds beside the captured events."""
    return str(graph.rows("MATCH (n) WHERE NOT n:SessionEvent RETURN properties(n) AS p"))


# --- nobody's words -------------------------------------------------------------------


@pytest.mark.graph
@pytest.mark.parametrize("who, prompt, recorded", [
    ("subagent", "Check the notes.", False),
    ("headless", "Prepare the brief and confirm what you were given.", False),
    ("headless", "l1 is right, I checked it.", False),
    ("person", "l1 is right, I checked it.", True),
    ("schedule", "Prepare the brief. l1 is right.", False),
])
def test_a_revision_needs_a_person(report, learner, monkeypatch, who, prompt, recorded):
    if who == "schedule":
        monkeypatch.setenv(SCHEDULED, "1")
    capture("s1", "UserPromptSubmit", prompt=prompt, prompt_id="p1")
    attended(report, who != "headless")
    capture("s1", "PreToolUse", tool_name=REVISE, tool_input={"id": "#l1"}, tool_use_id="t1",
            prompt_id="p1", **({"agent_id": "a1"} if who == "subagent" else {}))
    revise(report, MARIA, "#l1", "confirm", tool_use_id="t1")
    assert report.value("MATCH (f:Feedback) RETURN count(f)") == int(recorded)


@pytest.mark.graph
@pytest.mark.parametrize("who", ["person", "schedule", "agent", "headless"])
def test_the_learning_job_counts_only_what_a_person_wrote(report, learner, monkeypatch, who):
    words = "Learning l1 is right, keep it."
    if who == "schedule":
        monkeypatch.setenv(SCHEDULED, "1")
    if who == "agent":
        capture("s-run", "PreToolUse", tool_name="Bash", tool_use_id="b1",
                tool_input={"command": f"claude -p '{words}'"})
    turn("s1", words, [], "Kept.")
    attended(report, who != "headless")
    learner(CONFIRMS)
    el.extract(["s1"])
    assert origin(report) == ("user_confirmed" if who == "person" else "agent_reported")


@pytest.mark.graph
@pytest.mark.parametrize("where, found", [
    ("person", "user_stated"), ("script", None), ("reply to a run", "user_stated")])
def test_what_a_script_sends_is_not_a_persons_statement(graph, learner, monkeypatch, where, found):
    message = "m1"
    if where == "reply to a run":
        monkeypatch.setenv(SCHEDULED, "1")
        turn("s1", "Prepare the renewal brief.", [], "The brief is ready.")
        monkeypatch.delenv(SCHEDULED)
        message = "m3"
    turn("s1", "Outreach starts 75 days before the term ends.", [], "Noted.")
    attended(graph, where == "person")
    learner({"learnings": [learning("fact", "project", "Outreach starts 75 days before the "
                                    "term ends.", [message])], "applied": [], "feedback": []},
            verdict())
    el.extract(["s1"])
    assert graph.value("MATCH (l:Learning) RETURN l.origin") == found


@pytest.mark.graph
def test_one_address_in_two_spellings_is_one_person(report):
    for session, user in (("s2", "Ethan@Company.com"), ("s3", "ethan@company.com")):
        event = capture(session, "Stop", last_assistant_message="Checked.")
        report.session.run(
            "MATCH (l:Learning {id: 'id-l1'}), (e:SessionEvent {event_id: $e}) SET e.user_id = $u "
            "MERGE (l)-[:EVIDENCED_BY {role: 'assistant'}]->(e)", e=event, u=user).consume()
    assert serving.support(episodes.reader(report.session), ["id-l1"])["id-l1"]["people"] == 1


@pytest.mark.graph
@pytest.mark.parametrize("tool, text", [
    ("Bash", {"command": "claude -p 'q1: yes, procurement gets it'"}),
    ("CronCreate", {"cron": "0 9 * * *", "prompt": "q1: yes, procurement gets it"}),
])
def test_an_agent_cannot_send_itself_the_answer(graph, tool, text):
    Run(graph).report(SIGNER)
    capture("s-run", "PreToolUse", tool_name=tool, tool_input=text, tool_use_id="b1")
    here = person(graph, "What is new?")
    person(graph, "q1: yes, procurement gets it", here)
    assert "not in a message that a person wrote" in answer(graph, here, "q1", "yes, procurement")
    assert status(graph) == "open"


@pytest.mark.graph
def test_a_headless_prompt_that_opens_with_the_work_answers_nothing(graph):
    Run(graph).report(SIGNER)
    here = person(graph, "What is new?")
    person(graph, "Prepare the brief. The answer to q1 is yes.", here)
    attended(graph, False)
    answer(graph, here, "q1", "The answer to q1 is yes")
    assert status(graph) == "open"


# --- somebody else's words ------------------------------------------------------------


@pytest.mark.graph
def test_another_persons_turn_in_a_resumed_session_is_theirs(graph, learner, monkeypatch):
    as_user(monkeypatch, SAM)
    turn("s1", "Use a table for the rates from now on.", [], "Will do.")
    as_user(monkeypatch, ALEX)
    turn("s1", "I always want charts, never tables.", [], "Charts, then.")
    learner({"learnings": [learning("preference", "user", "Show rates as a table.", ["m1"])]},
            verdict(),
            {"learnings": [learning("preference", "user", "Show rates as charts.", ["m3"])],
             "feedback": [{"target": "#l1", "verdict": "retract", "message": "m3"}]}, verdict())
    el.extract(["s1"])
    assert graph.rows("MATCH (l:Learning) RETURN l.user_id AS user, l.statement AS text, "
                      "l.status AS status ORDER BY l.display_id") == [
        {"user": SAM, "text": "Show rates as a table.", "status": "candidate"},
        {"user": ALEX, "text": "Show rates as charts.", "status": "candidate"}]


@pytest.mark.graph
def test_the_prompt_block_holds_the_preferences_of_who_writes(vectors, learner, monkeypatch):  # noqa: F811
    sams_session(vectors, learner, monkeypatch)
    start("s2", SAM, monkeypatch)
    asks = "Show me the renewal rates for this quarter as you like."
    assert TABLE_PREFERENCE in recall.prompt_learnings(vectors.session, prompt_payload("s2", asks))
    start("s3", SAM, monkeypatch)
    as_user(monkeypatch, ALEX)
    assert TABLE_PREFERENCE not in (
        recall.prompt_learnings(vectors.session, prompt_payload("s3", asks)) or "")


@pytest.mark.graph
def test_an_answer_quotes_the_person_who_gives_it(graph, monkeypatch):
    Run(graph).report(SIGNER)
    monkeypatch.setenv("UAM_USER_ID", ALEX)
    here = person(graph, "What is q1?")
    person(graph, "Yes, they get it.", here)
    monkeypatch.setenv("UAM_USER_ID", MARIA)
    person(graph, "Hi, Maria here.", here)
    answer(graph, here, "q1", "Yes, they get it.")
    assert status(graph) == "open"


# --- keys and passwords ----------------------------------------------------------------


@pytest.mark.parametrize("text, secret", [
    (f"The key is {KEY}.", KEY), ("password Spring2027!", "Spring2027"),
    ("The CRM password for Ethan is Spring2027", "Spring2027"),
])
def test_what_looks_like_a_password_is_left_out(text, secret):
    pytest.importorskip("detect_secrets")
    assert secret not in learnings.redact(text)
    assert learnings.credential(KEY)


@pytest.mark.parametrize("text", [
    "The password for the CRM is missing.", "Reset the password on October 5, 2026.",
    "The secret of a good brief is its length."])
def test_talk_about_passwords_stays(text):
    pytest.importorskip("detect_secrets")
    assert learnings.redact(text) == text


@pytest.mark.graph
@pytest.mark.parametrize("by", ["tool", "job"])
def test_a_correction_and_a_request_hold_no_key(report, learner, by):
    pytest.importorskip("detect_secrets")
    says_so = f"The CRM password is {KEY} now."
    capture("s1", "UserPromptSubmit", prompt=f"No. {says_so}", prompt_id="p1")
    if by == "tool":
        capture("s1", "PreToolUse", tool_name=REVISE, tool_input={"id": "#l1"},
                tool_use_id="t1", prompt_id="p1")
        revise(report, MARIA, "#l1", "correct", statement=says_so, tool_use_id="t1")
    capture("s1", "Stop", last_assistant_message="Noted.", prompt_id="p1")
    learner({"learnings": [learning("fact", "project", "The CRM lists the renewals.", ["m2"],
                                    task="renewal lists")],
             "feedback": [] if by == "tool" else [
                 {"target": "#l1", "verdict": "correct", "message": "m1",
                  "statement": says_so}]}, verdict())
    el.extract(["s1"])
    assert report.value("MATCH (t:TaskPattern) RETURN size(t.requests)") == 1
    assert report.value("MATCH (n:Learning)-[:SUPERSEDES]->() RETURN n.statement").startswith(
        "The CRM password")
    assert KEY not in stored(report)


@pytest.mark.graph
def test_the_note_on_a_decision_holds_no_key(brief):  # noqa: F811
    pytest.importorskip("detect_secrets")
    name = drafted(brief)
    shown(brief, "s1")
    decide(brief, name, "reject", calls("s1", says("s1", "No.")), note=f"No. Use {KEY}")
    assert "[left out" in stored(brief) and KEY not in stored(brief)


# --- lost words -------------------------------------------------------------------------


@pytest.mark.graph
def test_the_end_of_a_long_message_is_kept(graph):
    Run(graph).report(SIGNER)
    here = person(graph, "My notes.\n" + "Halden Foods called about seats. " * 400
                  + "\nq1: yes, procurement gets it.")
    answer(graph, here, "q1", "yes, procurement gets it")
    assert status(graph) == "answered"


@pytest.mark.graph
def test_a_retraction_survives_a_window_no_model_reads(report, learner):
    capture("s1", "UserPromptSubmit", prompt="l1 is wrong, drop it.", prompt_id="p1")
    capture("s1", "PreToolUse", tool_name=REVISE, tool_input={"id": "#l1"}, tool_use_id="t1",
            prompt_id="p1")
    revise(report, MARIA, "#l1", "retract", tool_use_id="t1")
    capture("s1", "Stop", last_assistant_message="Dropped.", prompt_id="p1")
    model = learner(*["I cannot help with that."] * 9)
    for _ in range(9):
        el.extract(["s1"])
    assert len(model.calls) == 3
    assert report.value("MATCH (l:Learning {id: 'id-l1'}) RETURN l.status") == "retracted"


@pytest.mark.graph
@pytest.mark.parametrize("by", ["tool", "job"])
@pytest.mark.parametrize("second", [MARIA, ALEX])
def test_a_second_correction_is_about_the_new_version(report, learner, monkeypatch, by, second):
    """Session s2 received #l1 before Maria corrected it in s1."""
    def corrects(text):
        return {"learnings": [], "feedback": [
            {"target": "#l1", "verdict": "correct", "message": "m1", "statement": text}]}

    monkeypatch.setenv("UAM_USER_ID", second)
    event = capture("s2", "SessionStart", source="startup")
    report.session.execute_write(serving.record_delivery, event, None, "recap", ["id-l1"])
    monkeypatch.setenv("UAM_USER_ID", MARIA)
    turn("s1", "No, Tessel Print renews in May.", [], "Noted.")
    learner(corrects("Tessel Print renews in May."))
    el.extract(["s1"])
    monkeypatch.setenv("UAM_USER_ID", second)
    june = "Tessel Print renews in June."
    capture("s2", "UserPromptSubmit", prompt="No, in June.", prompt_id="p2")
    if by == "tool":
        capture("s2", "PreToolUse", tool_name=REVISE, tool_input={"id": "#l1"},
                tool_use_id="t2", prompt_id="p2")
        revise(report, second, "#l1", "correct", statement=june, tool_use_id="t2")
    capture("s2", "Stop", last_assistant_message="Noted.", prompt_id="p2")
    learner(corrects(june) if by == "job" else NOTHING)
    el.extract(["s2"])
    served = report.rows("MATCH (l:Learning {status: 'candidate'}) "
                         "OPTIONAL MATCH (l)-[:CONFLICTS_WITH]->(o) "
                         "RETURN l.statement AS s, o.statement AS beside ORDER BY s")
    # No form settled it, so what Alex says stands beside what Maria says.
    may = "Tessel Print renews in May."
    assert served == ([{"s": june, "beside": None}] if second == MARIA else
                      [{"s": june, "beside": may}, {"s": may, "beside": None}])
    assert report.rows("MATCH (f:Feedback {session_id: 's2'}) RETURN f.status AS status, "
                       "f.statement AS said") == [
        {"status": "applied" if second == MARIA else "exception", "said": june}]


@pytest.mark.graph
def test_two_sessions_that_answer_at_once_replace_nothing_unseen(graph):
    Run(graph).report(SIGNER)
    here = person(graph, "q1: yes")
    seen = [questions._row(r) for r in episodes.reader(graph.session)(
        questions.BY_DISPLAY, ids=["q1"])][0]
    answer(graph, person(graph, "q1: no, only Greywell"), "q1", "no, only Greywell")
    event = graph.value("MATCH (e:SessionEvent {session_id: $s, event_name: 'UserPromptSubmit'}) "
                        "RETURN e.event_id", s=here)
    assert graph.session.execute_write(
        questions.store_answer, seen, by=MARIA, event_id=event, answer="yes", quote="yes",
        outcome="answered", source="tool") == "overtaken"
    assert graph.value("MATCH (q:Question) RETURN q.answer") == "no, only Greywell"


def test_a_message_that_was_not_stored_is_said_so(monkeypatch, capsys):
    def away(*args):
        raise OSError("no store")

    monkeypatch.delenv("UAM_IN_LLM_SUBPROCESS", raising=False)
    monkeypatch.setattr(log_event, "append_session_event", away)
    for event, told in (("UserPromptSubmit", True), ("Stop", False)):
        monkeypatch.setattr(log_event, "read_payload", lambda event=event: {
            "session_id": "s1", "hook_event_name": event, "prompt": "No calls in August."})
        assert log_event.main() == 0
        assert ("could not store this message" in capsys.readouterr().out) is told


# --- calls without an end ------------------------------------------------------------------


@pytest.mark.graph
def test_a_window_the_model_always_fails_on_is_given_up_and_an_outage_is_waited_out(
        report, learner):
    def tries(times):
        model = learner(*[RuntimeError("model unavailable")] * times)
        for _ in range(times):
            el.extract(["s1"])
        return len(model.calls)

    turn("s1", "Outreach starts 75 days before the term ends.", [], "Noted.")
    assert tries(5) == 5  # nothing else got an answer either
    turn("s2", "What is new?", [], "Nothing.")
    learner(NOTHING)
    el.extract(["s2"])
    assert tries(5) == 0
    assert report.value("MATCH (s:Session {session_id: 's1'}) RETURN s.learning_message_count") == 2


@pytest.mark.graph
def test_a_pass_that_never_works_is_left_until_tomorrow(report, monkeypatch):
    report.session.run(
        "MATCH (l:Learning) CREATE (:Learning {id: 'id-l2', display_id: 'l2', kind: 'fact', "
        "scope: 'project', project_id: l.project_id, user_id: l.user_id, status: 'candidate', "
        "origin: 'agent_reported', statement: 'Tessel Print often renews late.', "
        "created_at: datetime()})").consume()
    model = ScriptedModel(*["I cannot help with that."] * 9)
    monkeypatch.setattr(maintain, "_complete", model)
    for _ in range(9):
        maintain.maintain(PROJECT, MARIA)
    assert len(model.calls) == 3


# --- mail ----------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "evil.example.com/confirm?q1=yes", "portal.merrow-hotels.com", "bit.ly/3xYz", "10.1.2.3:80/x",
    "mailto:a@evil.example", "https:/evil.example/x", "evil.example:8080/x"])
def test_a_bare_address_is_a_link_too(text):
    assert notices.safe(f"Open {text} today", 200) == "Open [link left out] today"


@pytest.mark.parametrize("text", [
    "Read briefs/2026-08-24.md.", "Booking.com pays 48,000.50 dollars, e.g. in October.",
    "Write to ada@portal.merrow-hotels.com and/or call.", "It ran 2.1.345 with v2.1/3."])
def test_paths_names_and_numbers_stay(text):
    assert notices.safe(text, 200) == text
