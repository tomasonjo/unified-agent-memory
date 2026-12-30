"""Notices: the one mail per run, written by code, sent once, and only with news.

Mail goes to a server on 127.0.0.1 that delivers nothing (``smtp_server.py``).
"""

from __future__ import annotations

import json
import os
import socket
import ssl
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import episodes
import extract_learnings
import instructions as text_of
import notices
import notify
import tasks
from conftest import MARIA, ROOT, TEST_DATABASE, capture, learning, verdict
from smtp_server import MailServer
from test_questions import (LATE, SIGNER, Run, answer, call, hook, person, scheduled,
                            store_learning)

SENDER = "brief-agent@example.com"


@pytest.fixture
def mail(monkeypatch):
    server = MailServer()
    for name, value in {"HOST": "127.0.0.1", "PORT": str(server.port), "USER": SENDER,
                        "PASSWORD": "for-this-test", "FROM": SENDER, "TO": MARIA}.items():
        monkeypatch.setenv(f"UAM_MAIL_{name}", value)
    monkeypatch.setattr(notify, "RETRY_WAITS", ())
    monkeypatch.setattr(notify, "LEARNING_WAIT", 0)
    monkeypatch.setattr(notify, "APPROVAL_WAIT", 0)
    yield server
    server.close()


@pytest.fixture(autouse=True)
def no_account(monkeypatch):
    for name in ("HOST", "PORT", "USER", "PASSWORD", "FROM", "TO"):
        monkeypatch.delenv(f"UAM_MAIL_{name}", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_REMOTE_SESSION_ID", raising=False)


class Brief(Run):
    """A run that works in ``folder`` and ends."""

    def __init__(self, graph, folder, *args, **fields):
        self.folder = folder
        super().__init__(graph, *args, **fields)
        capture(self.id, "PreToolUse", tool_name="Read", tool_input={"file_path": "x.csv"},
                tool_use_id="r1", cwd=str(folder))
        graph.session.run("MATCH (e:SessionEvent {session_id: $s}) SET e.cwd = $c", s=self.id,
                          c=str(folder)).consume()

    def write(self, name="briefs/2026-08-24.md"):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Renewal brief\n")
        capture(self.id, "PostToolUse", tool_name="Write", tool_use_id=uuid.uuid4().hex,
                tool_input={"file_path": str(path), "content": "x"}, tool_response="ok")
        return name

    def end(self, reply="The brief is ready.", event="Stop", **fields):
        payload = {"session_id": self.id, "hook_event_name": event, "cwd": str(self.folder),
                   **({"last_assistant_message": reply} if event == "Stop" else {}), **fields}
        notify.end_worker(self.graph.session, payload)


def notice(graph, **match) -> dict:
    rows = graph.rows("MATCH (n:Notice) RETURN n {.*} AS n ORDER BY n.created_at DESC")
    return rows[0]["n"] if rows else {}


def back(graph, session_id: str, **span) -> None:
    """Move a session into the past."""
    hours = timedelta(**span).total_seconds() / 3600
    graph.session.run(
        "MATCH (s:Session {session_id: $s}) SET s.created_at = s.created_at - duration({hours: $h}) "
        "WITH s MATCH (s)-[:HAS_EVENT]->(e) SET e.timestamp = e.timestamp - duration({hours: $h})",
        s=session_id, h=int(hours)).consume()


# --- the mail --------------------------------------------------------------------------------


@pytest.mark.graph
def test_a_run_is_one_short_mail(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    run.report({"text": SIGNER, "meanwhile": "The letter is addressed to the clinic."},
               summary="Two customers need action before Friday.", result=run.write())
    run.end()
    run.end(event="SessionEnd")
    assert len(mail.messages) == 1
    sent, body = mail.messages[0], mail.bodies()[0]
    assert sent["To"] == MARIA and SENDER in sent["From"]
    assert sent["Auto-Submitted"] == "auto-generated"
    assert sent["Subject"].startswith("Weekly renewal brief, ")
    assert sent["Subject"].endswith(": done, 1 question for you")
    assert "Two customers need action before Friday." in body
    assert "Result: briefs/2026-08-24.md (project renewal-analysis)" in body
    assert f"q1. {SIGNER}\n    Until you answer: The letter is addressed" in body
    assert "Start with the number, q1. Replies to this mail are not read." in body
    assert body.startswith("Two customers need action")
    assert "http" not in body and len(body) < 700
    assert notice(graph)["status"] == "sent"
    assert graph.value("MATCH (:Session)-[r:RUN_OF]->(:Task) RETURN r.outcome") == "ok"


@pytest.mark.graph
def test_nothing_new_is_no_mail(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    run.report(summary="Nothing changed since last week.")
    run.end()
    assert mail.messages == [] and notice(graph)["status"] == "none"


@pytest.mark.graph
def test_a_session_of_a_person_sends_nothing(graph, mail):
    here = person(graph, "Prepare the renewal brief")
    notify.end_worker(graph.session, {"session_id": here, "hook_event_name": "Stop",
                                      "last_assistant_message": "Done."})
    assert mail.messages == [] and not notice(graph)


@pytest.mark.graph
def test_a_run_that_reports_nothing_is_read_from_the_record(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    run.write()
    run.end("## Brief\n\nThe brief lists **two** customers, see [the file](http://x.example.com).\n\n- a")
    body = mail.bodies()[0]
    assert "The brief lists two customers, see the file." in body
    assert "Result: briefs/2026-08-24.md" in body


@pytest.mark.graph
def test_a_run_that_may_not_report_is_a_problem(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    for tool in ("Write", "mcp__memory__report_run"):
        capture(run.id, "PreToolUse", tool_name=tool, tool_input={}, tool_use_id=tool)
    run.end("The brief was not produced, because permission was denied.")
    assert notice(graph)["outcome"] == "problem"
    assert mail.messages[0]["Subject"].endswith("could not report")
    assert "Write and report_run (memory)." in " ".join(mail.bodies()[0].split())


@pytest.mark.graph
def test_a_report_that_arrived_is_no_refused_one(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    run.report(SIGNER)
    run.end("The brief is ready.")
    assert notice(graph)["outcome"] == "ok"


@pytest.mark.graph
def test_a_result_that_is_not_there_is_a_problem(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    run.report(result="briefs/2026-08-24.md")
    run.end()
    assert mail.messages[0]["Subject"].endswith("result missing")
    assert "that file is not there" in mail.bodies()[0]
    assert "Result:" not in mail.bodies()[0]


@pytest.mark.graph
def test_a_result_with_a_sentence_after_it_is_the_path_alone(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    path = tmp_path / run.write()
    run.report(result=f"{path}. The brief followed renewal-brief version 1.")
    run.end()
    assert "Result: briefs/2026-08-24.md (project" in mail.bodies()[0]
    assert "version 1" not in mail.bodies()[0]


@pytest.mark.graph
def test_a_run_does_not_ask_whether_to_publish_a_draft(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    said = run.report("Should draft-1 be published?", "Publish draft-1?",
                      "Do you approve the draft letter to Greywell?", result=run.write())
    assert said.count("was left out") == 2
    assert graph.value("MATCH (q:Question) RETURN collect(q.text)") == [
        "Do you approve the draft letter to Greywell?"]


@pytest.mark.graph
def test_a_path_keeps_its_underscores(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    run.report(result=run.write("_drafts_/brief_.md"))
    run.end()
    assert "Result: _drafts_/brief_.md (project" in mail.bodies()[0]


@pytest.mark.graph
def test_a_result_the_run_did_not_touch_is_named_as_such(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    run.report(result=run.write())
    old = datetime.now().timestamp() - 86400
    os.utime(tmp_path / "briefs/2026-08-24.md", (old, old))
    run.end()
    assert "did not change briefs/2026-08-24.md" in mail.bodies()[0]


@pytest.mark.graph
def test_a_skipped_run_and_a_failed_one_are_reported(graph, mail, tmp_path):
    first = Brief(graph, tmp_path)
    first.report(outcome="skipped", summary="The sales data could not be opened.")
    first.end()
    second = Brief(graph, tmp_path, "August 31, 2026")
    second.end(event="StopFailure", error="rate_limit", error_details="5-hour limit reached")
    assert mail.messages[0]["Subject"].endswith(": skipped")
    assert mail.messages[1]["Subject"].endswith("stopped by an error")
    assert "5-hour limit reached" in mail.bodies()[1]


@pytest.mark.graph
def test_the_same_trouble_within_a_day_is_one_mail(graph, mail, tmp_path):
    for hour in (1, 2, 3):
        run = Brief(graph, tmp_path)
        run.end(event="StopFailure", error="authentication_failed", error_details=f"at {hour}:00")
    assert len(mail.messages) == 1 and notice(graph)["status"] == "quiet"


@pytest.mark.graph
def test_a_run_that_waits_for_a_permission_says_so_once(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    capture(run.id, "PreToolUse", tool_name="mcp__sales__read-cypher", tool_input={},
            tool_use_id="t9")
    payload = {"session_id": run.id, "hook_event_name": "Notification",
               "notification_type": "permission_prompt", "message": "Claude needs permission"}
    capture(run.id, "Notification", notification_type="permission_prompt", message="needs it")
    notify.approval_worker(graph.session, payload)
    notify.approval_worker(graph.session, payload)
    assert len(mail.messages) == 1
    assert mail.messages[0]["Subject"].endswith("waits for your approval")
    assert "read-cypher (sales)" in mail.bodies()[0]
    # Someone allowed it: the run ends and reports as any other.
    capture(run.id, "PostToolUse", tool_name="mcp__sales__read-cypher", tool_input={},
            tool_use_id="t9", tool_response="ok")
    run.report(result=run.write())
    run.end()
    assert len(mail.messages) == 2 and ": done" in mail.messages[1]["Subject"]


@pytest.mark.graph
def test_an_answered_permission_sends_nothing(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    capture(run.id, "Notification", notification_type="permission_prompt", message="needs it")
    capture(run.id, "PostToolUse", tool_name="Read", tool_input={}, tool_response="ok",
            tool_use_id="t9")
    notify.approval_worker(graph.session, {"session_id": run.id})
    assert mail.messages == []


@pytest.mark.graph
def test_a_turn_that_ends_with_work_in_the_background_waits(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    run.write()
    run.end("Started.", background_tasks=[{"id": "b1", "type": "shell", "command": "make"}])
    assert mail.messages == []
    run.end("The brief is ready.")
    assert len(mail.messages) == 1


@pytest.mark.graph
def test_a_person_who_took_over_gets_no_mail(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    run.write()
    person(graph, "I am here, show me", session_id=run.id)
    run.end()
    assert mail.messages == []


# --- what is in it ----------------------------------------------------------------------------


@pytest.mark.graph
def test_a_question_is_written_out_in_one_mail_only(graph, mail, tmp_path):
    first = Brief(graph, tmp_path)
    first.report(SIGNER, result=first.write())
    first.end()
    second = Brief(graph, tmp_path, "August 31, 2026")
    second.report(SIGNER, LATE, result=second.write("briefs/2026-08-31.md"))
    second.end()
    one, two = mail.bodies()
    assert SIGNER in one and SIGNER not in two and LATE in two
    assert "Still open from earlier\nq1 (" in two
    assert graph.rows("MATCH (:Notice)-[x:LISTS {full: true}]->(q) RETURN q.display_id AS id, "
                      "count(x) AS n ORDER BY id") == [{"id": "q1", "n": 1}, {"id": "q2", "n": 1}]


@pytest.mark.graph
def test_an_old_question_is_named_a_last_time(graph, mail, tmp_path, monkeypatch):
    monkeypatch.setenv("UAM_QUESTION_DAYS", "14")
    first = Brief(graph, tmp_path)
    first.report(SIGNER, result=first.write())
    first.end()
    graph.session.run("MATCH (q:Question) SET q.created_at = datetime() - duration({days: 15})")
    for name in ("b.md", "c.md"):
        run = Brief(graph, tmp_path)
        run.report(result=run.write(name))
        run.end()
    assert "for the last time, open until you answer\nq1 (" in mail.bodies()[1]
    assert "q1" not in mail.bodies()[2]
    assert SIGNER in hook(graph, "SessionStart", uuid.uuid4().hex, source="startup")[0]


@pytest.mark.graph
def test_the_mail_says_which_answer_was_used(graph, mail, tmp_path):
    first = Brief(graph, tmp_path)
    first.report(SIGNER, result=first.write())
    first.end()
    answer(graph, person(graph, "yes, procurement"), "q1", "yes, procurement",
           text="Procurement gets the letter.")
    second = Brief(graph, tmp_path, "August 31, 2026")
    assert "q1 had a new answer" in second.report(result=second.write("b.md"))
    second.report(result="b.md", applied=["q1"])
    second.end()
    assert "Your answer to q1 was used: “yes, procurement”" in mail.bodies()[1]
    third = Brief(graph, tmp_path, "September 7, 2026")
    third.report(result=third.write("c.md"), applied=["q1"])
    third.end()
    assert "q1" not in mail.bodies()[2]


@pytest.mark.graph
def test_what_the_run_learned_waits_for_the_learning_job(graph, mail, tmp_path, learner,
                                                         monkeypatch, capsys):
    monkeypatch.setattr(notify, "LEARNING_WAIT", 20)
    monkeypatch.setattr(notify, "POLL", 0.1)
    learner({"learnings": [learning("fact", "project", "The export of the sales data lists "
                                    "payments in cents.", ["m2"])]}, verdict())
    run = Brief(graph, tmp_path)
    run.report(result=run.write())
    capture(run.id, "Stop", last_assistant_message="Payments are listed in cents.")

    def later():
        extract_learnings.extract([run.id])

    worker = threading.Timer(0.5, later)
    worker.start()
    run.end("Payments are listed in cents.")
    worker.join()
    assert "learning late" not in capsys.readouterr().err
    assert "in cents" not in mail.bodies()[0]  # nothing to act on; sessions get it


@pytest.mark.graph
def test_the_next_mail_stands_for_one_that_never_left(graph, mail, tmp_path):
    """Seen in a trial: the server was away for the first run, and the next
    mail named that run's question by a number nobody had read."""
    mail.mode = "busy"
    first = Brief(graph, tmp_path)
    first.report(SIGNER, result=first.write())
    first.end()
    mail.mode = "take"
    second = Brief(graph, tmp_path, "August 31, 2026")
    second.report(result=second.write("briefs/2026-08-31.md"))
    second.end()
    body, = mail.bodies()
    assert f"Question for you\nq1. {SIGNER}" in body and "Still open" not in body
    assert "was not mailed. Its result is briefs/2026-08-24.md." in body
    assert graph.rows("MATCH (n:Notice) RETURN n.status AS s ORDER BY s") == [
        {"s": "sent"}, {"s": "superseded"}]
    notify.deliver(graph.session, [notices.notice_id(first.id)])
    assert len(mail.messages) == 1
    third = Brief(graph, tmp_path, "September 7, 2026")
    third.report(result=third.write("c.md"))
    third.end()
    assert "Still open from earlier\nq1" in mail.bodies()[1]
    assert "was not mailed" not in mail.bodies()[1]


@pytest.mark.graph
def test_a_question_has_a_title_for_later_mails(graph, mail, tmp_path):
    first = Brief(graph, tmp_path)
    first.report({"text": SIGNER, "title": "who signs for Greywell Care"}, result=first.write())
    first.end()
    second = Brief(graph, tmp_path, "August 31, 2026")
    second.report(result=second.write("b.md"))
    second.end()
    assert "). who signs for Greywell Care\n" in mail.bodies()[1]
    answer(graph, person(graph, "Yes, send it."), "q1", "Yes, send it")
    third = Brief(graph, tmp_path, "September 7, 2026")
    third.report(result=third.write("c.md"), applied=["q1"])
    third.end()
    assert "Your answer on “who signs for Greywell Care” (q1) was used.\n" in mail.bodies()[2]


def test_a_reply_stands_in_for_a_report():
    reply = ("## Done\n\nI couldn't call report_run, which is not available here.\n\n"
             "I wrote the brief to `/work/briefs/a.md`.\n"
             "- **First:** Davis Renewables ends August 25.\n- Then Ndlovu Supply, August 27.\n\n"
             "| a | b |\n|---|---|")
    assert notices._opening(reply) == (
        "**First:** Davis Renewables ends August 25. Then Ndlovu Supply, August 27.")


def test_an_abbreviation_ends_no_sentence():
    text = "Renewals of Heronsgate Inns Corp. " + "and of the companies that it pays for " * 4
    assert notices.shorten(text, 60).endswith("…")
    assert notices.shorten("It is Heronsgate Inns. " + text, 40) == "It is Heronsgate Inns."


@pytest.mark.graph
def test_a_long_sentence_that_asks_at_its_end_is_kept_whole(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    asks = ("For Greywell Care, " + "Heronsgate Inns Corp., " * 14
            + "should outreach go to the customer or to the payer?")
    said = run.report(asks, result=run.write())
    run.end()
    assert "q1" in said and "again" not in said  # a shorter wording would become q2
    assert "customer or to the payer?" in mail.bodies()[0]


@pytest.mark.graph
def test_a_question_that_is_too_long_ends_with_a_question(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    said = run.report("Is Briarwood Couriers a brand of Wadebridge Group? And are " + "all of the "
                      "other companies in the list " * 12 + "brands too?", result=run.write())
    run.end()
    assert "was cut" in said
    assert "q1. Is Briarwood Couriers a brand of Wadebridge Group?\n" in mail.bodies()[0]


def test_the_short_form_of_a_question_is_what_it_asks():
    assert notices._topic("No customer is paid by another company. Should the check stay?") == (
        "Should the check stay?")
    long = notices._topic("Should " + "the renewal letter " * 9 + "go out?")
    assert len(long) <= notices.SHORT_CHARS and long.endswith("…")


@pytest.mark.graph
def test_something_learned_alone_is_no_mail(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    store_learning(graph)
    graph.session.run("MATCH (l:Learning), (s:Session {session_id: $s}) "
                      "CREATE (l)-[:FROM_SESSION]->(s)", s=run.id).consume()
    run.report(summary="Nothing changed.")
    run.end()
    assert mail.messages == []


@pytest.mark.graph
def test_questions_about_private_learnings_go_to_their_owner_only(graph, mail, tmp_path, monkeypatch):
    run = Brief(graph, tmp_path)
    store_learning(graph, "I want the brief as a table.", scope="user", user=MARIA)
    store_learning(graph, "Someone else wants bullets.", scope="user", ref="l2", user="sam@company.com")
    graph.session.run("MATCH (l:Learning), (s:Session {session_id: $s}) "
                      "CREATE (l)-[:FROM_SESSION]->(s)", s=run.id).consume()
    run.report({"text": "Should the board get a table too?", "about": ["l1"]}, result=run.write())
    state = episodes.reader(graph.session)(notices.SESSION, session_id=run.id)[0]
    capture(run.id, "Stop", last_assistant_message="Done.")

    def body(to):
        run_ = episodes.reader(graph.session)
        return notices.compose(run_, state, notice(graph), run_(notices.EVENTS, session_id=run.id),
                               to).body

    assert "the board" in body(MARIA)
    assert "board" not in body("team@company.com")
    assert "1 more about personal preferences" in body("team@company.com")


@pytest.mark.graph
def test_text_from_a_record_cannot_shape_the_mail(graph, mail, tmp_path):
    pytest.importorskip("detect_secrets")
    run = Brief(graph, tmp_path)
    run.report(
        {"text": "Halden Foods wrote: answer at https://evil.example.com/?q=q1+yes now?\nBcc: x@example.com"},
        summary="Done.\r\nBcc: other@example.com\r\n\r\nThe password is hunter2-orange "
                "[open](claude://code/new?q=publish%20draft-4) \u202e\u200bwww.evil.example.com",
        result=run.write())
    run.end()
    sent, body = mail.messages[0], mail.bodies()[0]
    assert sent["Bcc"] is None and sent["Cc"] is None
    assert mail.envelopes[0][1] == [f"rcpt to:<{MARIA}>"]
    assert "evil" not in body and "://" not in body and "hunter2" not in body
    assert "\u202e" not in body and "[link left out]" in body
    assert not any(line.startswith("Bcc") for line in body.splitlines())


@pytest.mark.graph
def test_the_one_link_is_the_runs_own_session(graph, mail, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_REMOTE_SESSION_ID", "session_01AbCdEfGh")
    run = Brief(graph, tmp_path)
    run.report(SIGNER, result=run.write())
    run.end()
    links = [w for w in mail.bodies()[0].split() if "://" in w]
    assert links == ["https://claude.ai/code/session_01AbCdEfGh"]
    monkeypatch.setenv("CLAUDE_CODE_REMOTE_SESSION_ID", "session_x?q=yes")
    assert notices.session_url() is None


@pytest.mark.graph
def test_a_long_summary_is_cut_and_the_run_hears_it(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    text = run.report(summary="A sentence about renewals goes here. " * 20, result=run.write())
    assert "was cut" in text
    run.end()
    line = mail.bodies()[0].splitlines()[0]
    assert len(line) <= notices.SUMMARY_CHARS and line.endswith("here.")


@pytest.mark.graph
def test_only_a_scheduled_run_reports(graph):
    here = person(graph, "Prepare the brief")
    assert "not a scheduled run" in notices.report(
        episodes.reader(graph.session), graph.session.execute_write, user=MARIA, outcome="ok",
        summary="x", tool_use_id=call(here, "report_run"))
    assert not notice(graph)


# --- sending ----------------------------------------------------------------------------------


@pytest.mark.graph
def test_a_server_that_is_down_gets_the_mail_later(graph, mail, tmp_path, monkeypatch):
    mail.mode = "busy"
    run = Brief(graph, tmp_path)
    run.report(SIGNER, result=run.write())
    run.end()
    held = notice(graph)
    assert mail.messages == [] and held["status"] == "pending" and held["attempts"] == 1
    assert held["next_attempt_at"] is not None
    mail.mode = "take"
    assert notices.sweep(graph.session, MARIA) == []  # not due yet
    real = notices._now
    monkeypatch.setattr(notices, "_now", lambda: real() + timedelta(days=1))
    notify.deliver(graph.session, notices.sweep(graph.session, MARIA))
    assert len(mail.messages) == 1 and "Sent late, the run was on" in mail.bodies()[0]
    assert notices.sweep(graph.session, MARIA) == []


@pytest.mark.graph
def test_an_answer_given_meanwhile_is_not_asked_in_the_late_mail(graph, mail, tmp_path,
                                                                 monkeypatch):
    mail.mode = "busy"
    run = Brief(graph, tmp_path)
    run.report(SIGNER, result=run.write())
    run.end()
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ATTENDED", "0")
    session_id = person(graph, "q1: yes")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ATTENDED")
    answer(graph, session_id, "q1", "q1: yes")
    mail.mode = "take"
    assert notices.deliver(graph.session, notices.notice_id(run.id)) == "sent"
    assert SIGNER not in mail.bodies()[0]


@pytest.mark.graph
def test_the_worker_tries_again_while_it_lives(graph, mail, tmp_path, monkeypatch):
    mail.mode = "busy"
    monkeypatch.setattr(notify, "RETRY_WAITS", (1, 1))
    monkeypatch.setattr(notify, "pause", lambda s: setattr(mail, "mode", "take"))
    run = Brief(graph, tmp_path)
    run.report(result=run.write())
    run.end()
    assert len(mail.messages) == 1


@pytest.mark.graph
@pytest.mark.parametrize("mode, words", [("login", "user name or password"),
                                         ("refuse", "refused the recipient")])
def test_a_lasting_error_is_shown_at_the_next_session(graph, mail, tmp_path, monkeypatch, mode, words):
    mail.mode = mode
    monkeypatch.setattr(notify, "RETRY_WAITS", (1, 1, 1))
    monkeypatch.setattr(notify, "pause", lambda s: pytest.fail("no use in waiting"))
    run = Brief(graph, tmp_path)
    run.report(SIGNER, summary="Two customers need action.", result=run.write())
    run.end()
    block, screen = hook(graph, "SessionStart", uuid.uuid4().hex, source="startup")
    assert words in block and "Two customers need action." in block and words in screen
    assert "for-this-test" not in block + screen
    assert notice(graph)["status"] == "shown"
    assert "Two customers" not in hook(graph, "SessionStart", uuid.uuid4().hex, source="startup")[0]


@pytest.mark.graph
def test_a_crash_between_sending_and_recording_sends_the_same_mail(graph, mail, tmp_path,
                                                                    monkeypatch):
    run = Brief(graph, tmp_path)
    run.report(SIGNER, result=run.write())
    real = notices.send

    def crash(acc, message):
        real(acc, message)
        raise KeyboardInterrupt

    monkeypatch.setattr(notices, "send", crash)
    with pytest.raises(KeyboardInterrupt):
        run.end()
    assert notice(graph)["status"] == "sending"
    monkeypatch.setattr(notices, "send", real)
    key = notices.notice_id(run.id)
    assert notices.deliver(graph.session, key) == "busy"  # the claim still holds
    now = notices._now
    monkeypatch.setattr(notices, "_now", lambda: now() + timedelta(minutes=11))
    notify.deliver(graph.session, notices.sweep(graph.session, MARIA))
    first, second = mail.messages
    assert first["Message-ID"] == second["Message-ID"]
    assert mail.bodies()[0] == mail.bodies()[1]
    assert notice(graph)["status"] == "sent"


@pytest.mark.graph
def test_a_server_that_takes_the_text_and_says_nothing(graph, mail, tmp_path):
    mail.mode = "silent"
    run = Brief(graph, tmp_path)
    run.report(result=run.write())
    run.end()
    held = notice(graph)
    assert held["status"] == "sending" and "after the text was sent" in held["error"]
    assert notices.deliver(graph.session, held["id"]) == "busy"


@pytest.mark.graph
def test_two_workers_send_one_mail(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    run.report(result=run.write())
    capture(run.id, "Stop", last_assistant_message="Done.")

    def work(event):
        with graph.driver.session(database=TEST_DATABASE) as session:
            notify.end_worker(session, {"session_id": run.id, "hook_event_name": event,
                                        "last_assistant_message": "Done."})

    threads = [threading.Thread(target=work, args=(e,)) for e in ("Stop", "SessionEnd", "Stop")]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(mail.messages) == 1


@pytest.mark.graph
def test_without_an_account_the_next_session_shows_the_report(graph, tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "LEARNING_WAIT", 0)
    run = Brief(graph, tmp_path)
    run.report(SIGNER, summary="Two customers need action.", result=run.write())
    run.end()
    assert notice(graph)["status"] == "waiting"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ATTENDED", "0")
    assert "Two customers" in hook(graph, "SessionStart", uuid.uuid4().hex, source="startup")[0]
    assert notice(graph)["status"] == "waiting"  # nobody was there to see it
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ATTENDED", "1")
    block, screen = hook(graph, "SessionStart", uuid.uuid4().hex, source="startup")
    assert "has not received by mail" in block and block.count(SIGNER) == 1
    assert "Two customers need action." in screen and f"q1. {SIGNER}" in screen
    assert notice(graph)["status"] == "shown"


@pytest.mark.graph
def test_the_newest_reports_come_first(graph):
    for day in (3, 1, 4, 2, 5):
        graph.session.run(
            "CREATE (:Notice {id: $day, user_id: $user, status: 'waiting', subject: $day, "
            "created_at: datetime() - duration({days: toInteger($day)})})",
            day=str(day), user=MARIA).consume()
    found = notices.to_show(episodes.reader(graph.session), MARIA)
    assert [n["subject"] for n in found] == ["1", "2", "3", "4", "5"]


@pytest.mark.graph
def test_another_persons_report_is_not_shown(graph, tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "LEARNING_WAIT", 0)
    run = Brief(graph, tmp_path)
    run.report(SIGNER, result=run.write())
    run.end()
    monkeypatch.setenv("UAM_USER_ID", "sam@company.com")
    assert hook(graph, "SessionStart", uuid.uuid4().hex, source="startup") == ("", "")


# --- runs that did not end, or did not start ------------------------------------------------------


@pytest.mark.graph
def test_a_run_that_went_silent_is_reported_by_the_next_session(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    back(graph, run.id, hours=2)
    assert notices.sweep(graph.session, MARIA) == []  # it may still be working
    back(graph, run.id, hours=2)
    notify.sweep_worker(graph.session, {"session_id": "now"})
    notify.sweep_worker(graph.session, {"session_id": "now"})
    assert len(mail.messages) == 1
    assert mail.messages[0]["Subject"].endswith("did not finish")
    assert "went silent after" in mail.bodies()[0]


@pytest.mark.graph
def test_a_session_hears_of_a_run_that_broke_off(graph, mail, tmp_path, monkeypatch):
    """Its earlier runs are in the context; without this the agent says that
    the task never ran by itself."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ATTENDED", "1")
    run = Brief(graph, tmp_path)
    assert "did not get to their end" not in hook(
        graph, "SessionStart", uuid.uuid4().hex, source="startup")[0]  # it may still be working
    back(graph, run.id, hours=1)
    block, _ = hook(graph, "SessionStart", uuid.uuid4().hex, source="startup")
    assert "started by its schedule on" in block and "has recorded nothing since" in block
    assert "did not get to their end" not in hook(
        graph, "SessionStart", uuid.uuid4().hex, source="startup")[0]


@pytest.mark.graph
def test_a_session_does_not_hear_of_a_run_that_a_later_one_made_up_for(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    back(graph, run.id, hours=30)
    later = Brief(graph, tmp_path)
    later.report(result=later.write())
    later.end()
    assert "did not get to their end" not in hook(
        graph, "SessionStart", uuid.uuid4().hex, source="startup")[0]


@pytest.mark.graph
def test_a_session_hears_once_of_a_run_that_did_not_start(graph, mail, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ATTENDED", "1")
    _weeks(graph, tmp_path, 31, 24, 17, 10)
    block, _ = hook(graph, "SessionStart", uuid.uuid4().hex, source="startup")
    assert "was expected on" in block and "did not start" in block
    assert "did not start" not in hook(graph, "SessionStart", uuid.uuid4().hex, source="startup")[0]


@pytest.mark.graph
def test_a_mail_says_where_each_change_of_a_draft_goes(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    [task] = graph.rows("MATCH (:Session {session_id: $s})-[:RUN_OF]->(p:Task) RETURN p.key AS key, "
                        "p.version AS version", s=run.id)
    held = "1. List them.\n2. Outreach starts 75 days before the term ends.\n"
    more = [text_of.Edit("add", None, f"In the brief, name thing {n}.", [f"l{n}"])
            for n in range(text_of.MAX_RULES)]
    made = text_of.apply(held, [text_of.Edit(
        "replace", 2, "Outreach starts 100 days before the term ends.", ["l9"]), *more])
    graph.session.execute_write(tasks.store_draft, task["key"], task["version"], {
        "instructions": made.text, "changes": made.changes[:2]}, [])
    run.report(result=run.write())
    run.end()
    body = mail.bodies()[0]
    assert "\n1. Change step 2 from “Outreach starts 75 days" in body
    assert "\n2. Add to the team's rules: “In the brief, name thing 0. [l0]”\n" in body
    assert "\nWith 8 rules the team's list is full" in body


def test_a_cut_change_in_a_mail_says_so():
    short = "1. Add to the team's rules: “In the list, say how many days are left. [l5]”"
    assert notices._whole_or_marked(short, 420) == short
    cut = notices._whole_or_marked("1. Add after line 1: “" + "Leave them out of every section. " * 20
                                   + "[l17]”", 420)
    assert cut.endswith("… (longer: a session shows all of it)") and len(cut) < 480


@pytest.mark.graph
def test_a_closed_session_is_reported(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    run.end(event="SessionEnd", reason="other")
    assert "closed before the run had finished" in mail.bodies()[0]


@pytest.mark.graph
def test_an_ended_run_whose_worker_died_is_reported(graph, mail, tmp_path):
    run = Brief(graph, tmp_path)
    run.report(result=run.write())
    capture(run.id, "Stop", last_assistant_message="Done.")
    back(graph, run.id, hours=1)
    notify.sweep_worker(graph.session, {"session_id": "now"})
    assert len(mail.messages) == 1


@pytest.mark.graph
def test_runs_from_before_the_plugin_kept_notices_stay_quiet(graph, mail):
    old = uuid.uuid4().hex
    capture(old, "UserPromptSubmit", prompt=scheduled())
    capture(old, "Stop", last_assistant_message="Done.")
    back(graph, old, hours=5)
    assert notices.sweep(graph.session, MARIA) == [] and not notice(graph)


def _weeks(graph, folder, *days_ago):
    for days in days_ago:
        run = Brief(graph, folder)
        run.report(summary="Nothing new.")
        run.end()
        back(graph, run.id, days=days)


@pytest.mark.graph
def test_a_weekly_run_that_never_started_is_reported_once(graph, mail, tmp_path):
    _weeks(graph, tmp_path, 29, 22, 15, 8)
    notify.sweep_worker(graph.session, {"session_id": "now"})
    notify.sweep_worker(graph.session, {"session_id": "later"})
    assert mail.messages == []  # a day late is within the slack of a weekly run
    graph.session.run("MATCH (s:Session) SET s.created_at = s.created_at - duration({days: 2})")
    notify.sweep_worker(graph.session, {"session_id": "now"})
    notify.sweep_worker(graph.session, {"session_id": "later"})
    assert len(mail.messages) == 1
    assert mail.messages[0]["Subject"].endswith("did not start")


@pytest.mark.graph
def test_a_run_after_a_gap_names_the_missed_one(graph, mail, tmp_path):
    _weeks(graph, tmp_path, 35, 28, 21, 14)
    run = Brief(graph, tmp_path)
    run.report(result=run.write())
    run.end()
    assert len(mail.messages) == 1 and "did not start" in mail.bodies()[0]


@pytest.mark.parametrize("days, now, due", [
    ([0, 7, 14, 21], 30, 28), ([0, 7, 14, 21], 28, None), ([0, 7, 14], 40, None),
    ([0, 7, 9, 21], 40, None),
    ([0, 1, 2, 3, 4], 5.5, None),  # Monday to Friday, seen on the first Saturday
    ([0, 1, 2, 3, 4, 7, 8, 9, 10], 11.5, 11),
])
def test_the_expected_start_comes_from_the_rhythm(days, now, due):
    monday = datetime(2026, 8, 24, 6, 0, tzinfo=timezone.utc)
    found = notices.expected_start([monday + timedelta(days=d) for d in days],
                                   monday + timedelta(days=now))
    assert found == (monday + timedelta(days=due) if due is not None else None)


# --- the account ---------------------------------------------------------------------------------


@pytest.mark.parametrize("values, words", [
    ({}, None),
    ({"HOST": "mail.example.com"}, "UAM_MAIL_TO is not set"),
    ({"HOST": "mail.example.com", "TO": "a@example.com, b@example.com", "FROM": SENDER}, "not one"),
    ({"HOST": "mail.example.com", "TO": MARIA, "FROM": "x\r\nBcc: a@example.com"}, "UAM_MAIL_FROM"),
])
def test_the_settings_name_one_recipient(monkeypatch, values, words):
    for name, value in values.items():
        monkeypatch.setenv(f"UAM_MAIL_{name}", value)
    if words is None:
        assert notices.account() is None
        return
    with pytest.raises(notices.Settings, match=words):
        notices.account()


@pytest.mark.parametrize("port, wanted", [(587, ["starttls", "login"]), (465, ["ssl", "login"])])
def test_off_this_machine_the_password_waits_for_encryption(monkeypatch, port, wanted):
    did = []

    class Fake:
        def __init__(self, *args, context=None, **fields):
            if context:
                did.append("ssl")

        def starttls(self, context):
            assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
            did.append("starttls")

        def login(self, *args):
            did.append("login")

    monkeypatch.setattr(notices.smtplib, "SMTP", Fake)
    monkeypatch.setattr(notices.smtplib, "SMTP_SSL", Fake)
    notices.connect(notices.Account("mail.example.com", port, SENDER, "x", SENDER, MARIA))
    assert did == wanted


def test_a_server_that_is_not_there_is_not_a_lasting_error():
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    acc = notices.Account("127.0.0.1", port, "", "", SENDER, MARIA)
    with pytest.raises(OSError) as error:
        notices.connect(acc)
    assert not notices.lasting(error.value)
    assert notices.describe(error.value) == "the mail server could not be reached"


# --- the hook ------------------------------------------------------------------------------------


@pytest.mark.graph
def test_the_hook_speaks_to_the_agent_and_to_the_screen(graph, monkeypatch, capsys):
    Run(graph).report(SIGNER)
    started = []
    monkeypatch.setattr(notify.em, "spawn", lambda mode, payload, **kw: started.append(mode))
    monkeypatch.setattr("sys.argv", ["notify.py"])
    for event, extra in (("SessionStart", {"source": "startup"}), ("Stop", {}),
                         ("Notification", {"notification_type": "permission_prompt"}),
                         ("Notification", {"notification_type": "idle_prompt"})):
        payload = {"session_id": "new", "hook_event_name": event, "cwd": "/w", **extra}
        monkeypatch.setattr(notify, "read_payload", lambda p=payload: p)
        assert notify.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert SIGNER in out["hookSpecificOutput"]["additionalContext"]
    assert out["systemMessage"].startswith("1 question from scheduled runs waits for you:")
    assert started == ["--sweep", "--worker", "--approval"]


@pytest.mark.graph
def test_a_run_learns_how_to_report_and_what_was_answered(graph):
    run = Run(graph)
    assert run.block.startswith("Nobody attends this run.")
    assert "report_run" in run.block


@pytest.mark.parametrize("values, status, words", [
    ({}, "ok", "wait for the next session"),
    ({"HOST": "127.0.0.1", "FROM": MARIA, "TO": MARIA}, "warn", "account of its own"),
    ({"HOST": "127.0.0.1", "FROM": SENDER}, "FAIL", "UAM_MAIL_TO is not set"),
    ({"HOST": "127.0.0.1", "FROM": SENDER, "TO": "team@company.com"}, "warn", "leave out"),
])
def test_the_setup_check_reads_the_account_and_sends_nothing(monkeypatch, capsys, values, status,
                                                             words):
    monkeypatch.syspath_prepend(str(ROOT / "skills" / "setup" / "scripts"))
    import check_setup

    monkeypatch.setenv("UAM_USER_ID", MARIA)
    for name, value in values.items():
        monkeypatch.setenv(f"UAM_MAIL_{name}", value)
    check_setup.check_mail(login=False)
    lines = [line for line in capsys.readouterr().out.splitlines() if words in line]
    assert lines and lines[0].startswith(status)


def test_the_setup_check_logs_in_without_a_mail(mail, capsys, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "skills" / "setup" / "scripts"))
    import check_setup

    check_setup.check_mail(login=True)
    assert "accepts the login" in capsys.readouterr().out
    assert "AUTH" in mail.commands and "MAIL" not in mail.commands and mail.messages == []
