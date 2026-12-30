"""Questions of scheduled runs: asked once, answered by a person, delivered to later runs."""

from __future__ import annotations

import threading
import uuid

import pytest

import episodes
import extract_learnings
import notices
import notify
import presence
import questions
import runs
import tasks
from conftest import MARIA, PROJECT, TEST_DATABASE, capture, learning, verdict

ETHAN = "ethan@company.com"
BRIEF = {"name": "renewal-brief", "title": "weekly renewal brief", "instructions": "1. List renewals."}
SIGNER = "Should procurement at Wadebridge Group get the renewal letter for Greywell Care?"
LATE = "Should Tessel Print be on the brief although it left on September 1?"


def scheduled(day: str = "August 24, 2026") -> str:
    return (f'<scheduled-task name="renewal-brief">\nPrepare the weekly renewal brief for Ethan '
            f"Brooks as of {day}.\n</scheduled-task>")


def call(session_id: str, tool: str, prompt_id: str | None = None, **fields) -> str:
    use = f"toolu_{uuid.uuid4().hex[:12]}"
    capture(session_id, "PreToolUse", tool_name=f"mcp__memory__{tool}", tool_input={},
            tool_use_id=use, prompt_id=prompt_id, **fields)
    return use


def hook(graph, event: str, session_id: str, **fields) -> tuple[str, str]:
    handler = {"SessionStart": notify.session_start, "UserPromptSubmit": notify.prompt_submit}
    return handler[event](graph.session, {
        "session_id": session_id, "hook_event_name": event, "cwd": "/w", **fields})


class Run:
    """One scheduled run of the brief."""

    def __init__(self, graph, day: str = "August 24, 2026", prompt: str | None = None):
        self.graph, self.id = graph, uuid.uuid4().hex
        tasks.publish(graph.session, PROJECT, BRIEF)
        self.block, _ = hook(graph, "UserPromptSubmit", self.id, prompt=prompt or scheduled(day),
                             prompt_id=f"p-{self.id}")
        graph.session.execute_write(tasks.record_delivery, graph.value(
            "MATCH (e:SessionEvent {session_id: $s}) RETURN e.event_id", s=self.id),
            f"{PROJECT}:renewal-brief")

    def report(self, *asked, outcome="ok", summary="The brief is ready.", user=MARIA, **fields):
        asked = [q if isinstance(q, dict) else {"text": q} for q in asked]
        return notices.report(
            episodes.reader(self.graph.session), self.graph.session.execute_write, user=user,
            outcome=outcome, summary=summary, asked=asked,
            tool_use_id=call(self.id, "report_run"), **fields)


def person(graph, text: str, session_id: str | None = None, start: bool = True) -> str:
    """A person opens a session (or goes on in one) and writes ``text``."""
    new = session_id is None
    session_id = session_id or uuid.uuid4().hex
    if new and start:
        hook(graph, "SessionStart", session_id, source="startup")
    hook(graph, "UserPromptSubmit", session_id, prompt=text, prompt_id=uuid.uuid4().hex)
    return session_id


def answer(graph, session_id: str, ref: str, quote: str, user=MARIA, project=PROJECT, use=None,
           **fields) -> str:
    return questions.answer(
        episodes.reader(graph.session), graph.session.execute_write, user=user,
        project=project, ref=ref, quote=quote,
        tool_use_id=use or call(session_id, "answer_question"), **fields)


def status(graph, ref: str = "q1") -> str:
    return graph.value("MATCH (q:Question {display_id: $id}) RETURN q.status", id=ref)


# --- telling questions apart -------------------------------------------------------------


@pytest.mark.parametrize("new, old, how", [
    (SIGNER, SIGNER, "same"),
    (SIGNER, "Should procurement at Wadebridge Group get the letter for the renewal of Greywell Care?", "same"),
    (SIGNER, "Who at Wadebridge Group should get the renewal letter for Greywell Care?", "same"),
    (SIGNER, "Who signs for the companies of Wadebridge Group?", "alike"),
    ("Is the failed payment of Halden Foods from last month settled with their bank now?",
     "Is the failed payment of Tessel Foods from last month settled with their bank now?", "alike"),
    (SIGNER, "Is the ticket of Halden Foods closed?", None),
    ("Renew Halden Foods for 12 months?", "Renew Halden Foods for 24 months?", "alike"),
    ("Should Orchard Lane Clinics be contacted before the payment is settled?",
     "Should Orchard Lane Clinics not be contacted before the payment is settled?", "alike"),
])
def test_only_nearly_the_same_words_are_the_same_question(new, old, how):
    assert questions.compare(new, old) == how


@pytest.mark.parametrize("secret", [
    "The password is hunter2-orange", "api_key = sk-ant-REDACTED"])
def test_a_credential_does_not_stay_in_a_text(secret):
    pytest.importorskip("detect_secrets")
    text = questions.clean(f"Can you check this? {secret}", 300)
    assert "hunter2" not in text and "sk-ant" not in text
    assert text.startswith("Can you check this?")


# --- asking ------------------------------------------------------------------------------


@pytest.mark.graph
def test_an_open_question_is_not_asked_again(graph):
    assert "stored as q1" in Run(graph).report(SIGNER)
    second = Run(graph, "August 31, 2026")
    assert "still wait" in second.block and SIGNER in second.block
    assert "already waits for an answer as q1" in second.report(SIGNER)
    assert graph.value("MATCH (q:Question) RETURN count(q)") == 1


@pytest.mark.graph
def test_an_answered_question_comes_back_as_its_answer(graph):
    Run(graph).report(SIGNER)
    here = person(graph, "Yes, procurement signs for all their companies.")
    assert "q1 is answered" in answer(graph, here, "q1", "Yes, procurement signs")
    second = Run(graph, "August 31, 2026")
    assert "new since the last run" in second.block and "procurement signs" in second.block
    assert "is not asked: it is q1" in second.report(SIGNER)
    assert "procurement signs" in Run(graph, "September 7, 2026").block
    assert "new since the last run" not in Run(graph, "September 14, 2026").block


@pytest.mark.graph
def test_a_question_in_other_words_waits_until_the_run_tells_them_apart(graph):
    Run(graph).report(SIGNER)
    person_session = person(graph, "Yes, send it to procurement.")
    answer(graph, person_session, "q1", "Yes, send it to procurement")
    other = "Who signs for the companies of Wadebridge Group?"
    second = Run(graph, "August 31, 2026")
    text = second.report(other)
    assert "resembles an earlier one" in text and "send it to procurement" in text
    assert status(graph, "q2") == "held"
    second.report()  # the run took the answer
    assert status(graph, "q2") == "withdrawn"
    third = Run(graph, "September 7, 2026")
    assert "q3" in third.report({"text": other, "differs_from": ["q1"]})
    assert status(graph, "q3") == "open"


@pytest.mark.graph
def test_a_held_question_is_asked_when_the_run_ends_without_a_word(graph):
    Run(graph).report(SIGNER)
    answer(graph, person(graph, "Yes, send it."), "q1", "Yes, send it")
    second = Run(graph, "August 31, 2026")
    second.report("Who signs for the companies of Wadebridge Group?")
    graph.session.execute_write(questions.release_held, second.id)
    assert status(graph, "q2") == "open"


@pytest.mark.graph
def test_two_runs_that_end_together_ask_one_question(graph):
    runs = [Run(graph), Run(graph)]
    uses = [call(r.id, "report_run") for r in runs]

    def report(run, use):
        with graph.driver.session(database=TEST_DATABASE) as session:
            notices.report(episodes.reader(session), session.execute_write, user=MARIA,
                           outcome="ok", summary="Done.", asked=[{"text": SIGNER}],
                           tool_use_id=use)

    threads = [threading.Thread(target=report, args=pair) for pair in zip(runs, uses)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert graph.value("MATCH (q:Question) RETURN count(q)") == 1


@pytest.mark.graph
def test_a_run_asks_three_questions_at_most(graph):
    texts = ["Is Halden Foods leaving?", "Which discount applies to Tessel Print?",
             "Should invoices list every site?", "Who calls Orchard Lane Clinics?"]
    text = Run(graph).report(*texts)
    assert "Question 4 is not stored" in text
    assert graph.value("MATCH (q:Question) RETURN count(q)") == 3


# --- who may answer, and where ----------------------------------------------------------------


@pytest.mark.graph
def test_the_answer_may_come_in_the_runs_own_session(graph):
    run = Run(graph)
    run.report(SIGNER)
    capture(run.id, "Stop", last_assistant_message="Done.")
    person(graph, "yes, procurement", session_id=run.id)
    assert "is answered" in answer(graph, run.id, "q1", "yes, procurement")
    row = graph.rows("MATCH (q:Question)-[r:ANSWERED_IN]->(e) RETURN q.answered_by AS by, "
                     "r.quote AS quote, e.prompt AS prompt")[0]
    assert row == {"by": MARIA, "quote": "yes, procurement", "prompt": "yes, procurement"}


@pytest.mark.graph
def test_the_answer_may_come_in_another_project(graph, monkeypatch):
    Run(graph).report(SIGNER)
    monkeypatch.setenv("UAM_PROJECT_ID", "pricing")
    session_id = uuid.uuid4().hex
    block, screen = hook(graph, "SessionStart", session_id, source="startup")
    assert "in other projects" in block and SIGNER in block and "renewal-analysis" in screen
    person(graph, "q1: yes", session_id=session_id)
    assert "is answered" in answer(graph, session_id, "q1", "yes", project="pricing",
                                   text="Send it to procurement.")


@pytest.mark.graph
def test_a_message_from_elsewhere_answers_nothing_the_session_had_not_shown(graph):
    Run(graph).report(SIGNER)
    session_id = uuid.uuid4().hex
    block, _ = hook(graph, "UserPromptSubmit", session_id, prompt="q1 yes", prompt_id="p1")
    assert "had not shown q1 before" in block and SIGNER in block
    assert "had not shown q1" in answer(graph, session_id, "q1", "yes")
    assert status(graph) == "open"
    person(graph, "Right, that is what I mean", session_id=session_id)
    assert "is answered" in answer(graph, session_id, "q1", "Right, that is what I mean",
                                   text="Send it to procurement.")


@pytest.mark.graph
def test_a_quote_must_stand_in_what_the_person_wrote(graph):
    Run(graph).report(SIGNER)
    here = person(graph, "What is new this week?")
    assert "not in a message" in answer(graph, here, "q1", "yes, send it")
    assert status(graph) == "open"


@pytest.mark.graph
def test_a_run_and_a_subagent_cannot_answer(graph):
    first = Run(graph)
    first.report(SIGNER)
    second = Run(graph, "August 31, 2026")
    assert "did not come from a person" in answer(graph, second.id, "q1", "Prepare the weekly")
    here = person(graph, "yes")
    use = call(here, "answer_question", agent_id="a1", agent_type="general")
    assert "subagent" in answer(graph, here, "q1", "yes", use=use)
    assert "not in the captured session" in answer(graph, here, "q1", "yes", use="toolu_unknown")
    assert status(graph) == "open"


@pytest.mark.graph
def test_the_stored_prompt_of_an_untagged_run_answers_nothing(graph, monkeypatch):
    Run(graph).report(SIGNER)
    monkeypatch.setenv("CLAUDE_CODE_HOST_SCHEDULED_RUN", "1")
    run = Run(graph, prompt="Prepare the renewal-brief. q1 yes")
    assert "not in a message" in answer(graph, run.id, "q1", "yes")


@pytest.mark.graph
def test_one_message_answers_one_question_and_passes_the_other_on(graph, monkeypatch):
    monkeypatch.setenv("UAM_USER_ID", ETHAN)
    capture("hers", "UserPromptSubmit", prompt="hello")
    graph.session.run("MATCH (s:Session {session_id: 'hers'}) SET s.user_id = $m", m=MARIA)
    Run(graph).report(SIGNER, LATE, user=ETHAN)
    here = person(graph, "q1 yes, q2 ask Maria")
    text = answer(graph, here, "q1", "yes", user=ETHAN, text="Send it to procurement.")
    assert "q1 is answered" in text and "Still open: q2" in text
    assert "ask_someone_else" in answer(graph, here, "q2", "ask Maria", user=ETHAN)
    assert "could be" not in (moved := answer(graph, here, "q2", "ask Maria", user=ETHAN,
                                              outcome="ask_someone_else", to="Maria"))
    assert MARIA in moved and status(graph, "q2") == "open"
    run = episodes.reader(graph.session)
    assert not questions.open_for(run, ETHAN)
    assert "from ethan@company.com" in questions.render_session(
        questions.open_for(run, MARIA), PROJECT, MARIA)
    assert "waits for maria@company.com" in Run(graph, "August 31, 2026").block


@pytest.mark.graph
def test_a_question_goes_to_nobody_the_project_does_not_know(graph):
    Run(graph).report(SIGNER)
    here = person(graph, "ask Boris")
    text = answer(graph, here, "q1", "ask Boris", outcome="ask_someone_else", to="Boris")
    assert "not a known user" in text
    assert graph.value("MATCH (q:Question) RETURN q.for_user") == MARIA


@pytest.mark.graph
@pytest.mark.parametrize("said", ["I don't know yet", "not sure, later", "let me check with them"])
def test_an_undecided_reply_leaves_the_question_open(graph, said):
    Run(graph).report(SIGNER)
    assert "undecided" in answer(graph, person(graph, said), "q1", said)
    assert status(graph) == "open"
    assert graph.value("MATCH (q:Question) RETURN q.put_off_at IS NOT NULL")


@pytest.mark.graph
def test_someone_who_will_ask_a_colleague_has_not_put_it_off(graph, monkeypatch):
    monkeypatch.setenv("UAM_USER_ID", ETHAN)
    capture("hers", "UserPromptSubmit", prompt="hello")
    graph.session.run("MATCH (s:Session {session_id: 'hers'}) SET s.user_id = $m", m=MARIA)
    Run(graph).report(SIGNER, user=ETHAN)
    said = answer(graph, person(graph, "q1: I'll ask Maria."), "q1", "I'll ask Maria.",
                  user=ETHAN)
    assert "ask_someone_else" in said
    assert not graph.value("MATCH (q:Question) RETURN q.put_off_at IS NOT NULL")


@pytest.mark.graph
def test_an_answer_said_again_in_a_session_that_did_not_show_it(graph):
    """Seen in a trial: the agent asked the person to confirm what was stored."""
    Run(graph).report(SIGNER)
    answer(graph, person(graph, "q1: the clinic"), "q1", "q1: the clinic", text="The clinic signs.")
    later = uuid.uuid4().hex
    capture(later, "UserPromptSubmit", prompt="On q1: the clinic, as I said.")
    said = answer(graph, later, "q1", "the clinic, as I said", text="The clinic.")
    assert "has an answer already: “q1: the clinic”" in said and "The clinic signs." in said
    assert "do not ask them again" in said


@pytest.mark.graph
def test_a_question_that_was_put_off_is_left_alone(graph):
    Run(graph).report(SIGNER)
    words = "I can't settle that. Keep writing to the clinic for now."
    here = person(graph, words)
    assert "stays open" in answer(graph, here, "q1", words, outcome="later",
                                  text="Write to the clinic.")
    assert status(graph) == "open"
    block = Run(graph, "August 31, 2026").block
    assert f"They put it off (“{words}”), so leave it out" in block
    rows = questions.open_for(episodes.reader(graph.session), MARIA)
    assert questions.for_screen(rows, PROJECT) == ""
    assert "They put it off" in questions.render_session(rows, PROJECT, MARIA)
    later = person(graph, "q1: procurement")
    answer(graph, later, "q1", "procurement")
    assert status(graph) == "answered"


@pytest.mark.graph
def test_someone_elses_answer_is_a_suggestion(graph, monkeypatch):
    Run(graph).report(SIGNER)
    monkeypatch.setenv("UAM_USER_ID", ETHAN)
    session_id = person(graph, "What about q1?")
    person(graph, "I would send it to procurement", session_id=session_id)
    text = answer(graph, session_id, "q1", "I would send it to procurement", user=ETHAN)
    assert "stays open" in text and status(graph) == "open"
    monkeypatch.setenv("UAM_USER_ID", MARIA)
    block = Run(graph, "August 31, 2026").block
    assert "ethan@company.com suggested" in block and "still wait" in block


@pytest.mark.graph
def test_a_later_answer_replaces_the_first_and_both_stay_on_record(graph):
    Run(graph).report(SIGNER)
    here = person(graph, "yes, procurement")
    answer(graph, here, "q1", "yes, procurement")
    assert "already has this answer" in answer(graph, here, "q1", "yes, procurement")
    person(graph, "sorry, no: finance signs", session_id=here)
    assert "has an answer already" in answer(graph, here, "q1", "finance signs")
    assert "replaces the earlier answer" in answer(graph, here, "q1", "finance signs",
                                                   replaces=True)
    assert graph.rows("MATCH (:Question)-[r:ANSWERED_IN]->() RETURN r.status AS s ORDER BY s") == [
        {"s": "current"}, {"s": "replaced"}]


# --- whose words a later run receives -----------------------------------------------------------


LEAD = "How many days before a term ends does renewal outreach start?"
SAID = "Our outreach starts 75 days before the term ends."
ADDED = "Renewal outreach starts 75 days before the term ends, for all customers."


@pytest.mark.graph
def test_a_later_run_receives_the_persons_words_without_what_the_agent_added(graph):
    """Seen in the benchmark: "for all customers" was the agent's, and the
    next run dropped a customer's stored exception because of it."""
    Run(graph).report(LEAD)
    here = person(graph, SAID)
    told = answer(graph, here, "q1", SAID, text=ADDED)
    assert SAID in told and "for all customers" not in told
    second = Run(graph, "August 31, 2026")
    assert f"“{SAID}”" in second.block and "for all customers" not in second.block
    assert "for all customers" not in second.report(LEAD)  # asked again, answered in their words
    again = person(graph, "What did I say on q1?")
    listed = questions.listing(episodes.reader(graph.session), graph.session.execute_write,
                               user=MARIA, project=PROJECT, answered=True,
                               tool_use_id=call(again, "list_questions"))
    assert SAID in listed and "for all customers" not in listed
    assert "for all customers" not in answer(graph, again, "q1", "What did I say on q1?")


@pytest.mark.graph
@pytest.mark.parametrize("words", [
    "yes", "The second one.", "q1: yes, do that",
    "yes, keep it like that. Nothing to correct now, the next run should use it."])
def test_a_short_answer_keeps_a_reading_that_is_marked_as_the_agents(graph, words):
    Run(graph).report(SIGNER)
    answer(graph, person(graph, words), "q1", words, text="Procurement gets the letter.")
    block = Run(graph, "August 31, 2026").block
    assert SIGNER in block and f"“{words}”" in block
    assert "an agent's reading of these words: Procurement gets the letter." in block


@pytest.mark.graph
def test_words_that_say_the_answer_stand_alone(graph):
    Run(graph).report(SIGNER)
    words = "The procurement team of the group signs for its clinics."
    answer(graph, person(graph, words), "q1", words, text=words[:-1] + ", for every group.")
    block = Run(graph, "August 31, 2026").block
    assert f"“{words}”" in block and "for every group" not in block


@pytest.mark.graph
def test_a_change_keeps_what_the_person_said_before_beside_it(graph):
    Run(graph).report(LEAD)
    here = person(graph, SAID)
    answer(graph, here, "q1", SAID)
    change = "For customers above 40,000 dollars make it 100 days."
    person(graph, change, session_id=here)
    answer(graph, here, "q1", change, replaces=True, text="100 days above 40,000 dollars, else 75.")
    block = Run(graph, "August 31, 2026").block
    assert f"“{change}”" in block and f"before that: “{SAID}”" in block
    assert "else 75" not in block


@pytest.mark.graph
def test_a_long_quote_is_not_cut_in_silence(graph):
    Run(graph).report(LEAD)
    words = " ".join(["75 days, and for every site of the clinics in the north a week more."] * 12)
    text = answer(graph, person(graph, words), "q1", words)
    assert "longer than" in text and status(graph) == "open"
    whole = words[:500].rsplit(" ", 1)[0]
    answer(graph, person(graph, whole), "q1", whole)
    assert whole in Run(graph, "August 31, 2026").block


@pytest.mark.graph
def test_putting_a_question_off_leaves_what_the_run_did_as_it_was(graph):
    """Seen in the benchmark: "I don't know." replaced what the run had done
    by the agent's sentence that nothing was decided."""
    Run(graph).report({"text": SIGNER, "meanwhile": "Wrote to the clinic."})
    answer(graph, person(graph, "I don't know."), "q1", "I don't know.", outcome="later",
           text="The user does not know who gets the letter; undecided.")
    block = Run(graph, "August 31, 2026").block
    assert "Until it is answered: Wrote to the clinic." in block and "undecided" not in block


@pytest.mark.graph
def test_the_learning_job_reads_the_persons_words_as_the_recorded_answer(graph, learner):
    Run(graph).report(LEAD)
    here = person(graph, SAID)
    answer(graph, here, "q1", SAID, text=ADDED)
    capture(here, "Stop", last_assistant_message="Noted.")
    model = learner({"learnings": [], "answers": []})
    extract_learnings.extract([here])
    asked = model.calls[0][1]["content"].split("Questions in this session")[1]
    assert SAID in asked and "for all customers" not in asked


# --- a question about one date ------------------------------------------------------------------


KITCHENS = {"text": "Kowalski Kitchens is left out of the list of September 7. Should it count in "
                    "the closing number of that list?",
            "meanwhile": "Left it out of the count.", "only_for": "2026-09-07"}


def today(monkeypatch, day: str) -> None:
    monkeypatch.setattr(questions, "today", lambda: day, raising=False)


@pytest.mark.graph
def test_a_question_about_one_date_reaches_no_run_after_it(graph, monkeypatch):
    today(monkeypatch, "2026-09-07")
    Run(graph, "September 7, 2026").report(KITCHENS)
    assert "Kowalski" in Run(graph, "September 7, 2026").block  # a second try on the day
    today(monkeypatch, "2026-09-08")
    run = episodes.reader(graph.session)
    assert [q["display_id"] for q in questions.open_for(run, MARIA)] == ["q1"]
    today(monkeypatch, "2026-09-14")
    later = Run(graph, "September 14, 2026")
    assert "Kowalski" not in later.block and "still wait" not in later.block
    assert status(graph) == "passed" and not questions.open_for(run, MARIA)
    # The next list has a question of its own, and nothing holds it back.
    assert "is stored as q2" in later.report(
        {"text": KITCHENS["text"].replace("September 7", "September 14")})


@pytest.mark.graph
def test_an_answer_after_the_date_is_still_taken(graph, monkeypatch):
    today(monkeypatch, "2026-09-07")
    Run(graph, "September 7, 2026").report(KITCHENS)
    here = person(graph, "Good morning.")
    today(monkeypatch, "2026-09-14")
    Run(graph, "September 14, 2026")
    person(graph, "q1: count it, from now on in every list", session_id=here)
    assert "is answered" in answer(graph, here, "q1", "count it, from now on in every list")
    block = Run(graph, "September 21, 2026").block
    assert "from now on in every list" in block and "asked about 2026-09-07 alone" in block


@pytest.mark.graph
def test_a_question_that_matters_after_the_date_stays(graph, monkeypatch):
    today(monkeypatch, "2026-09-07")
    Run(graph).report(
        {"text": "Should Kowalski Kitchens stay off the list from now on?"},
        {**KITCHENS, "text": "Does Tessel Print count on September 21?", "only_for": "2026-09-21"},
        {"text": "Who calls Orchard Lane Clinics?", "only_for": "soon"})
    today(monkeypatch, "2026-09-14")
    block = Run(graph, "September 14, 2026").block
    assert "from now on?" in block and "Tessel Print" in block and "Orchard Lane" in block
    today(monkeypatch, "2026-09-22")
    block = Run(graph, "September 22, 2026").block
    assert "from now on?" in block and "Tessel Print" not in block and "Orchard Lane" in block


@pytest.mark.graph
def test_a_conflict_between_learnings_does_not_pass_with_a_date(graph, monkeypatch):
    today(monkeypatch, "2026-09-07")
    Run(graph)
    store_learning(graph)
    store_learning(graph, "Renewal letters for Greywell Care go to procurement.", ref="l2")
    graph.session.run("MATCH (a:Learning {id: 'l1'}), (b:Learning {id: 'l2'}) "
                      "CREATE (b)-[:CONFLICTS_WITH]->(a)").consume()
    Run(graph).report({"text": SIGNER, "about": ["l1"], "only_for": "2026-09-07"})
    today(monkeypatch, "2026-09-14")
    assert SIGNER in Run(graph, "September 14, 2026").block


@pytest.mark.graph
def test_a_run_is_told_that_a_request_for_its_date_is_decided(graph):
    block = Run(graph).block
    assert "only_for" in block and "do not ask whether you should" in block


# --- learnings ---------------------------------------------------------------------------------


STATEMENT = "Renewal letters for Greywell Care go to the clinic manager."


def store_learning(graph, statement=STATEMENT, scope="project", ref="l1", user=ETHAN):
    graph.session.run(
        "MERGE (p:Project {id: $project}) CREATE (l:Learning {id: $ref, display_id: $ref, "
        "statement: $s, scope: $scope, status: 'candidate', kind: 'rule', user_id: $user, "
        "project_id: $project, origin: 'user_stated', created_at: datetime()}) "
        "CREATE (l)-[:IN_PROJECT]->(p)", project=PROJECT, ref=ref, s=statement, scope=scope,
        user=user).consume()


@pytest.mark.graph
def test_an_answer_against_a_learning_says_which_one_to_revise(graph):
    Run(graph)
    store_learning(graph)
    Run(graph).report({"text": SIGNER, "about": ["#l1"]})
    text = answer(graph, person(graph, "procurement, always"), "q1", "procurement, always")
    assert "#l1" in text and "revise_learning" in text
    assert graph.value("MATCH (l:Learning)-[:INJECTED_AT]->(e:SessionEvent "
                       "{event_name: 'SessionStart'}) RETURN count(l)") == 1


@pytest.mark.graph
def test_a_private_learnings_question_stays_with_its_owner(graph, monkeypatch):
    Run(graph)
    store_learning(graph, "I want the brief as a table.", scope="user", user=MARIA)
    Run(graph).report({"text": "Should the brief be a table for the board too?", "about": ["l1"]})
    monkeypatch.setenv("UAM_USER_ID", ETHAN)
    session_id = uuid.uuid4().hex
    block, _ = hook(graph, "UserPromptSubmit", session_id, prompt="what is q1?")
    assert "board" not in block
    assert "No question q1" in answer(graph, session_id, "q1", "what is q1?", user=ETHAN)


@pytest.mark.graph
def test_a_project_question_does_not_quote_a_private_learning(graph, monkeypatch):
    Run(graph)
    store_learning(graph)
    store_learning(graph, "I skip Greywell Care.", scope="user", ref="l2", user=MARIA)
    graph.session.run("MATCH (a:Learning {id: 'l1'}), (b:Learning {id: 'l2'}) "
                      "CREATE (b)-[:CONFLICTS_WITH]->(a)").consume()
    Run(graph).report({"text": SIGNER, "about": ["l1"]})
    monkeypatch.setenv("UAM_USER_ID", ETHAN)
    block, _ = hook(graph, "UserPromptSubmit", uuid.uuid4().hex, prompt="what is q1?")
    assert "clinic manager" in block and "I skip" not in block


@pytest.mark.graph
@pytest.mark.parametrize("scope, told", [("project", True), ("user", False)])
def test_an_answer_gives_way_to_what_a_person_said_later(graph, scope, told):
    Run(graph)
    store_learning(graph)
    Run(graph).report({"text": SIGNER, "about": ["l1"]})
    answer(graph, person(graph, "publish draft-2"), "q1", "publish draft-2",
           text="No, the letters go to the clinic manager.")
    assert "Changed since then" not in Run(graph).block
    store_learning(graph, "Renewal letters for Greywell Care go to procurement.", ref="l2",
                   scope=scope)
    graph.session.run("MATCH (a:Learning {id: 'l1'}), (b:Learning {id: 'l2'}) "
                      "CREATE (b)-[:CONFLICTS_WITH {reason: $r, recorded_at: datetime()}]->(a)",
                      r=questions.serving.DIFFERS).consume()
    assert ("Changed since then: #l2 “Renewal letters for Greywell Care go to procurement.” "
            "Follow this one." in Run(graph).block) == told


@pytest.mark.graph
def test_a_settled_conflict_is_no_longer_asked_about(graph):
    Run(graph)
    store_learning(graph)
    store_learning(graph, "Renewal letters for Greywell Care go to procurement.", ref="l2")
    graph.session.run("MATCH (a:Learning {id: 'l1'}), (b:Learning {id: 'l2'}) "
                      "CREATE (b)-[:CONFLICTS_WITH]->(a)").consume()
    Run(graph).report({"text": SIGNER, "about": ["l1"]})
    assert graph.value("MATCH (q:Question)-[:ABOUT]->(l) RETURN count(l)") == 2
    questions.settle(graph.session, PROJECT)
    assert status(graph) == "open"
    graph.session.run("MATCH (l:Learning {id: 'l1'}) SET l.status = 'archived'").consume()
    questions.settle(graph.session, PROJECT)
    assert status(graph) == "settled"


@pytest.mark.graph
def test_the_learning_job_records_an_answer_the_agent_did_not_pass_on(graph, learner):
    Run(graph).report(SIGNER, LATE)
    here = person(graph, "Procurement signs for all of them. For the rest, let me think.")
    capture(here, "Stop", last_assistant_message="Noted.")
    model = learner(
        {"learnings": [learning("fact", "project", "Procurement at Wadebridge Group signs "
                                "renewals for its companies.", ["m1"])],
         "answers": [
            {"question": "q1", "message": "m1", "quote": "Procurement signs for all of them",
             "answer": "Procurement at Wadebridge Group gets the letter."},
            {"question": "q2", "message": "m1", "quote": "let me think", "answer": "Later."}]},
        verdict())
    extract_learnings.extract([here])
    assert "Questions in this session" in model.calls[0][1]["content"]
    assert status(graph) == "answered" and status(graph, "q2") == "open"
    assert graph.value("MATCH (:Question)-[r:ANSWERED_IN]->() RETURN r.source") == "extraction"
    assert graph.value("MATCH (l:Learning) RETURN l.origin") == "user_stated"


@pytest.mark.graph
def test_a_reply_that_answers_and_states_more_keeps_both(graph, learner):
    Run(graph).report(SIGNER)
    here = person(graph, "Yes, procurement gets it. And payments in the export are in cents.")
    answer(graph, here, "q1", "Yes, procurement gets it", text="Procurement gets it.")
    capture(here, "Stop", last_assistant_message="Noted.")
    learner({"learnings": [
        learning("procedure", "project", "The renewal letter for Greywell Care goes to procurement "
                 "at Wadebridge Group.", ["m1"]),
        learning("fact", "project", "Payments in the sales export are in cents.", ["m1"])],
        "answers": []}, verdict(), verdict())
    extract_learnings.extract([here])
    assert status(graph) == "answered"
    assert graph.value("MATCH (l:Learning) RETURN count(l)") == 2


@pytest.mark.graph
def test_a_run_cannot_repeat_a_waiting_question_by_calling_it_another(graph):
    """Seen in a trial: "ask Maria", and the next run asked the same words
    again with differs_from."""
    capture("hers", "UserPromptSubmit", prompt="hello")
    graph.session.run("MATCH (s:Session {session_id: 'hers'}) SET s.user_id = $m", m=ETHAN)
    Run(graph).report(SIGNER)
    answer(graph, person(graph, "ask Ethan"), "q1", "ask Ethan", outcome="ask_someone_else",
           to="Ethan")
    second = Run(graph, "August 31, 2026")
    said = second.report({"text": SIGNER, "differs_from": ["q1"]})
    assert "already waits for an answer as q1" in said and f"for {ETHAN}" in said
    again = answer(graph, person(graph, "for q1, ask Ethan"), "q1", "ask Ethan",
                   outcome="ask_someone_else", to="Ethan")
    assert f"waits for {ETHAN} already" in again
    assert graph.value("MATCH (q:Question) RETURN count(q)") == 1


@pytest.mark.graph
def test_the_learning_job_leaves_a_recorded_answer_alone(graph, learner):
    Run(graph).report(SIGNER)
    here = person(graph, "yes, procurement")
    answer(graph, here, "q1", "yes, procurement", text="Procurement gets it.")
    capture(here, "Stop", last_assistant_message="Noted.")
    model = learner({"learnings": [], "answers": [
        {"question": "q1", "message": "m1", "quote": "yes", "answer": "Something else."}]})
    extract_learnings.extract([here])
    assert "already recorded: “yes, procurement”" in model.calls[0][1]["content"]
    assert graph.value("MATCH (q:Question) RETURN q.answer") == "Procurement gets it."


# --- what a session is shown ------------------------------------------------------------------


@pytest.mark.graph
def test_ten_open_questions_fit_a_session_start(graph):
    run = Run(graph)
    for number in range(10):
        graph.session.run(
            "MATCH (s:Session {session_id: $s}) CREATE (s)-[:ASKED]->(:Question {id: $id, "
            "display_id: $id, project_id: $p, for_user: $m, asked_for: $m, scope: 'project', "
            "text: $t, meanwhile: 'It is on the list.', status: 'open', "
            "created_at: datetime() - duration({days: $n})})", s=run.id, id=f"q{number + 1}",
            p=PROJECT, m=MARIA, n=number, t=f"Is customer number {number + 1} leaving?").consume()
    block, screen = hook(graph, "SessionStart", uuid.uuid4().hex, source="startup")
    assert all(f"q{n} " in block for n in range(1, 11)) and len(block) < 2600
    assert block.count("Until it is answered") == questions.SESSION_ROWS
    assert screen.startswith("10 questions")


@pytest.mark.graph
def test_a_scheduled_session_is_not_asked(graph, monkeypatch):
    Run(graph).report(SIGNER)
    monkeypatch.setenv("CLAUDE_CODE_HOST_SCHEDULED_RUN", "1")
    assert hook(graph, "SessionStart", uuid.uuid4().hex, source="startup") == ("", "")


@pytest.mark.graph
def test_a_person_doing_the_task_by_hand_gets_the_answers_too(graph, monkeypatch):
    Run(graph).report(SIGNER)
    answer(graph, person(graph, "yes, procurement"), "q1", "yes, procurement")
    asks = "Prepare the renewal brief"
    # In a chat they come with the instructions, once the agent fetches them.
    monkeypatch.setattr(presence, "attended", lambda: True)
    chat = person(graph, asks)
    assert hook(graph, "UserPromptSubmit", uuid.uuid4().hex, prompt=asks) == ("", "")
    block = runs.instructions(episodes.reader(graph.session), graph.session.execute_write, user=MARIA,
                              project=PROJECT, name="renewal-brief", tool_use_id=call(chat, "run_task"))
    assert "yes, procurement" in block and "report_run" not in block
    monkeypatch.setattr(presence, "attended", lambda: False)
    assert hook(graph, "UserPromptSubmit", uuid.uuid4().hex, prompt=asks) == ("", "")
    block, _ = hook(graph, "UserPromptSubmit", uuid.uuid4().hex, prompt="Task: renewal-brief")
    assert "yes, procurement" in block and "report_run" not in block
    assert "new since the last run" in Run(graph, "August 31, 2026").block


@pytest.mark.graph
def test_list_questions_counts_as_showing(graph):
    Run(graph).report(SIGNER)
    here = person(graph, "What did the runs ask?", start=False)
    text = questions.listing(episodes.reader(graph.session), graph.session.execute_write,
                             user=MARIA, project=PROJECT, tool_use_id=call(here, "list_questions"))
    assert SIGNER in text
    person(graph, "yes please", session_id=here)
    assert "is answered" in answer(graph, here, "q1", "yes please")
