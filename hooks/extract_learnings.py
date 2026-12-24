#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10,<3.15"
# dependencies = [
#   "neo4j>=5.26.0",
#   "litellm>=1.0",
#   "fastembed>=0.4",
#   "detect-secrets>=1.5",
# ]
# ///
"""Learning extraction: draw what should carry forward from finished work.

Wired in hooks/hooks.json on ``Stop`` and ``SessionEnd``, beside capture
and the episode job, and on ``SessionStart`` (startup) as a sweep. The
hook starts a detached worker and returns, as ``extract_memory.py`` does.
The worker is a process of its own with a prompt of its own, so a failed
or slow run for one kind of memory does not hold up the other.

The worker reads the session's events that no completed learning run has
processed, up to the latest ``Stop`` or ``SessionEnd``. When the run for
one turn failed, the next run therefore reads that turn again together
with the new one. It then:

1. Prepares the window (``learnings.prepare_window``): messages with ids
   and authors, failed tool calls paired with the retries that fixed them,
   and the names of the tools the window called. The prompt adds the
   standing instructions the session started with and the agent's last
   message before the window. A window in which no person took part gets a
   model call only when a failed call was fixed in it, and only a pitfall
   that cites such a call is kept.
2. Makes one call to the background model (``hooks/llm.py``), which
   returns the learnings the window supports, each citing ids from the
   window.
3. Passes each learning through the learning gate: the rule checks in
   code, then one more model call that asks whether the statement is safe
   to serve and how it relates to the fifteen closest stored learnings.
4. Writes the result in one transaction: the learnings, their evidence
   and provenance links, and an ``ExtractionRun`` with ``job: 'learning'``
   linked to every event of the window.

After a session's windows, the job brings the profile of the session's
owner up to date (``profiles.refresh_for_session``) when their own
learnings changed.

Only a completed run marks its events as processed. A failed model call
or unreadable output is recorded as a failed run without edges, and the
window waits for the next trigger: the job makes one extraction call per
window. An input over budget or a truncated response splits the window.

Run by hand, ``--session ID`` processes one session in the foreground.
Worker output goes to ``~/.unified-agent-memory/logs/learn.log``. The log
and the run record name a dropped learning by its position and the rule
that dropped it, never by its text, which may be the credential that
caused the drop.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

HOOK_DIR = Path(__file__).resolve().parent
if str(HOOK_DIR) not in sys.path:
    sys.path.insert(0, str(HOOK_DIR))

import episodes  # noqa: E402
import extract_memory as em  # noqa: E402
import feedback  # noqa: E402
import learnings  # noqa: E402
import presence  # noqa: E402
import profiles  # noqa: E402
import questions  # noqa: E402
import serving  # noqa: E402
from common import (  # noqa: E402
    append_event,
    graph_driver,
    in_llm_subprocess,
    load_env,
    neo4j_config,
    project_id,
    prompt_origin,
    read_payload,
    user_id,
)

JOB = "learning"
CLOSING_EVENTS = em.CLOSING_EVENTS
LEASE_SECONDS = 600

# The whole extraction input, instructions included, as for the episode job.
INPUT_CHARS = 30_000
MESSAGE_FLOOR = 1_500
STANDING_CHARS = 6_000
OUTPUT_TOKENS = 8_000
JUDGE_TOKENS = 1_000

SWEEP_DAYS = 7
SWEEP_SESSIONS = 5

BUNDLED_PROMPT = HOOK_DIR / "default_system_prompt.md"


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"{stamp} [learn] {message}", file=sys.stderr, flush=True)


# --- queries ------------------------------------------------------------------

# The episode job's lease statements, on properties of this job's own, so
# neither worker waits for the other.
LEASE = em.LEASE.replace("extraction_lease", "learning_lease")
RELEASE = em.RELEASE.replace("extraction_lease", "learning_lease")

# Everything no completed learning run has processed, up to the latest
# closing event: a turn whose run failed is read again with the next one.
PENDING_WINDOW = """
MATCH (:Session {session_id: $session_id})-[:FIRST_EVENT]->(first:SessionEvent)
MATCH path = (first)-[:NEXT*0..]->(e:SessionEvent)
WHERE NOT EXISTS {
    (:ExtractionRun {status: 'completed', job: 'learning'})-[:PROCESSED_EVENT]->(e)
}
WITH e ORDER BY length(path)
WITH collect(e) AS pending
WITH pending, [i IN range(0, size(pending) - 1)
               WHERE pending[i].event_name IN $closing][-1] AS cut
WHERE cut IS NOT NULL
UNWIND pending[0..cut + 1] AS e
RETURN e {.event_id, .event_name, .timestamp, .prompt, .prompt_id,
          .prompt_origin, .last_assistant_message, .message_id, .index,
          .delta, .tool_name, .tool_input, .tool_error, .tool_use_id,
          .is_interrupt, .user_id, .attended} AS e
"""

SESSION_CONTEXT = """
MATCH (s:Session {session_id: $session_id})
OPTIONAL MATCH (s)-[:HAS_SUMMARY]->(sum:SessionSummary)
RETURN s.project_id AS project, s.user_id AS owner,
       coalesce(s.scheduled, false) AS scheduled,
       sum {.version, .headline, .request, .progress, .outcome} AS summary,
       coalesce(s.learning_message_count, 0) AS messages,
       coalesce(s.learning_failure_count, 0) AS failures
"""

# The standing instructions the session started with: the SystemPrompt its
# latest injecting SessionStart links to. A session that got the bundled
# prompt has no link.
STANDING_INSTRUCTIONS = """
MATCH (:Session {session_id: $session_id})-[:HAS_EVENT]->(e:SessionEvent)
WHERE e.event_name = 'SessionStart' AND e.prompt_name IS NOT NULL
WITH e ORDER BY e.timestamp DESC LIMIT 1
OPTIONAL MATCH (e)-[:INJECTED_PROMPT]->(p:SystemPrompt)
RETURN p.content AS content, e.prompt_source AS source
"""

LOCK_AND_CHECK = """
MATCH (s:Session {session_id: $session_id})
SET s._uam_lock = true
RETURN coalesce(s.learning_lease_owner = $owner
                AND s.learning_lease_until > datetime(), false) AS leased
"""

# The session keeps how many messages and failed calls its completed
# learning runs have numbered, so ids continue across windows.
FINISH = """
MATCH (s:Session {session_id: $session_id})
SET s.learning_message_count = $messages,
    s.learning_failure_count = $failures
REMOVE s._uam_lock
"""

UNREADABLE = """
MATCH (r:ExtractionRun {session_id: $session_id, window_key: $key, status: 'failed'})
WHERE r.job = 'learning' AND r.error STARTS WITH 'invalid output'
RETURN count(r) AS runs
"""

SWEEP_CANDIDATES = """
MATCH (:User {user_id: $user})-[:HAS_SESSION]->(s:Session)
      <-[:HAS_SESSION]-(:Project {id: $project})
WHERE s.session_id <> $current
  AND (s.learning_lease_until IS NULL OR s.learning_lease_until < datetime())
MATCH (s)-[:LATEST_EVENT]->(last:SessionEvent)
WHERE last.timestamp >= datetime() - duration({days: $days})
  AND EXISTS {
    MATCH (s)-[:HAS_EVENT]->(e:SessionEvent)
    WHERE e.event_name IN $closing
      AND NOT EXISTS {
        (:ExtractionRun {status: 'completed', job: 'learning'})-[:PROCESSED_EVENT]->(e)
      }
  }
RETURN s.session_id AS session_id
ORDER BY last.timestamp DESC
LIMIT $limit
"""


# --- the model and the embeddings -----------------------------------------------


def _complete(messages, max_tokens: int) -> str:
    from llm import llm_complete

    return llm_complete(messages, max_tokens=max_tokens)


def _embed(texts: list[str]) -> list | None:
    """One vector per text, or None when embeddings are off or failed."""
    return em._embeddings(texts)


def bundled_prompt() -> str | None:
    try:
        return BUNDLED_PROMPT.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


# --- the worker ---------------------------------------------------------------


@dataclass
class Context:
    project: str
    owner: str
    summary: dict | None
    standing: str | None
    messages: int
    failures: int
    scheduled: bool = False


@dataclass
class Gated:
    """A window's learnings after the gate, with the feedback and the
    ``applied`` links the same output carried."""

    decisions: list
    dropped: list[dict]
    tasks: dict[int, dict]
    returned: int
    feedback: list = None
    applied: list = None
    answers: list = None  # to questions the session was shown


@dataclass
class Stored:
    """The learnings the window's output may name."""

    received: list[dict]
    own: list[dict]
    recorded: list[dict]

    def by_display(self, rows) -> dict:
        return {str(row["display_id"]).lower(): row for row in rows if row.get("display_id")}


# What the window's first message may answer. The stored session summary
# used to stand here. It says that the question was answered, and with it
# the model overlooked one in six rules a person stated beside a question.
BEFORE = """
MATCH (first:SessionEvent {event_id: $first})
MATCH (e:SessionEvent {session_id: $session_id, event_name: 'Stop'})
WHERE e.timestamp < first.timestamp AND e.last_assistant_message IS NOT NULL
RETURN e.last_assistant_message AS text ORDER BY e.timestamp DESC LIMIT 1
"""
BEFORE_CHARS = 1_500

APPLY_LINKS = """
UNWIND $links AS link
MATCH (l:Learning {id: link.learning})
MATCH (e:SessionEvent {event_id: link.event_id})
MERGE (l)-[:APPLIED_AT]->(e)
"""


class Failed(RuntimeError):
    """The run cannot complete; its window stays for the next trigger."""


class Worker:
    """Extracts learnings from one session's ready windows while it holds
    the lease."""

    def __init__(self, db, session_id: str):
        self.db = db
        self.session_id = session_id
        self.owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self.model = em._completion_model()
        self.committed = 0

    # lease -------------------------------------------------------------------

    def acquire(self) -> bool:
        rows = em._write(self.db, LEASE, session_id=self.session_id, owner=self.owner,
                         seconds=LEASE_SECONDS)
        return bool(rows and rows[0]["free"])

    def release(self) -> None:
        try:
            em._write(self.db, RELEASE, session_id=self.session_id, owner=self.owner)
        except Exception as exc:
            log(f"session={self.session_id} lease release failed: {exc}")

    # selection ---------------------------------------------------------------

    def pending_window(self) -> list[dict]:
        rows = em._rows(self.db, PENDING_WINDOW, session_id=self.session_id,
                        closing=list(CLOSING_EVENTS))
        events = [row["e"] for row in rows]
        shown = [e for e in events
                 if e["event_name"] == em.DISPLAY_EVENT and e.get("prompt_id")]
        if shown:
            finals = {
                row["prompt_id"]: row["texts"]
                for row in em._rows(self.db, em.FINAL_RESPONSES,
                                    session_id=self.session_id,
                                    prompt_ids=sorted({e["prompt_id"] for e in shown}))
            }
            for e in shown:
                e["final_responses"] = finals.get(e["prompt_id"], [])
        return events

    def ensure_anchors(self) -> None:
        rows = em._rows(self.db, em.SESSION_ANCHORS, session_id=self.session_id)
        if not rows or (rows[0]["project"] and rows[0]["owner"]):
            return
        em._write(
            self.db, em.BACKFILL_ANCHORS, session_id=self.session_id,
            project=rows[0]["project"] or project_id(rows[0]["cwd"]),
            owner=rows[0]["owner"] or user_id(),
        )

    def context(self) -> Context:
        row = em._rows(self.db, SESSION_CONTEXT, session_id=self.session_id)[0]
        standing = None
        prompts = em._rows(self.db, STANDING_INSTRUCTIONS, session_id=self.session_id)
        if prompts:
            standing = prompts[0]["content"]
            if not standing and prompts[0]["source"] == "bundled":
                standing = bundled_prompt()
        return Context(
            project=row["project"], owner=row["owner"] or "unknown",
            summary=row["summary"], standing=standing,
            messages=row["messages"], failures=row["failures"], scheduled=row["scheduled"],
        )

    def writers(self, window: list[dict], context: Context) -> int | None:
        """Who wrote the window's prompts. A session can be resumed by another
        person, whose words are theirs: ``context.owner`` becomes the writer,
        and the position is returned where the next writer starts. A prompt
        that a schedule, a script, or an agent's tool call submitted is marked
        as that, whatever tag it came with. A later prompt in a scheduled
        session is a person's reply, although the harness calls the session
        unattended."""
        run, writer = episodes.reader(self.db), None
        for index, e in enumerate(window):
            if (e["event_name"] != "UserPromptSubmit" or not e.get("prompt")
                    or (e.get("prompt_origin") or prompt_origin(e["prompt"])) != "user"):
                continue
            user = e.get("user_id") or context.owner
            if writer and user != writer:
                return index
            writer = context.owner = user
            first = context.scheduled and not context.messages and not any(
                p["event_name"] == "UserPromptSubmit" for p in window[:index])
            script = e.get("attended") is False and not context.scheduled
            if first or script or presence.agent_wrote(run, user, {**e, "at": e["timestamp"]}):
                e["prompt_origin"] = "scheduled-task"
        return None

    # the loop ----------------------------------------------------------------

    def run(self) -> None:
        if not self.acquire():
            log(f"session={self.session_id} lease held elsewhere; leaving it")
            return
        try:
            self.ensure_anchors()
            while self._loop():
                # Released, then checked again, as in the episode worker: a
                # window that became ready while this one was finishing is
                # picked up here or by its own trigger.
                self.release()
                if not self.pending_window() or not self.acquire():
                    return
        finally:
            self.release()

    def _loop(self) -> bool:
        """Process windows until none is ready; True when it ran dry."""
        cut: tuple[str, int] | None = None
        while True:
            if not self.acquire():
                log(f"session={self.session_id} lease lost; stopping")
                return False
            window = self.pending_window()
            if not window:
                return True
            if cut and cut[0] == window[0]["event_id"]:
                window = window[: cut[1]]
            else:
                cut = None
            key = em.window_key(window)
            outcome = self.process(window, key)
            log(f"session={self.session_id} window={key} events={len(window)} "
                f"outcome={outcome.kind} {outcome.detail}".rstrip())
            if outcome.kind in ("committed", "lifecycle"):
                cut = None
                self.committed += 1
            elif outcome.kind == "split" and len(window) > 1:
                cut = (window[0]["event_id"], outcome.at or em.split_point(window))
            else:
                # A failed call, unreadable output, or a stale result. The
                # window stays unprocessed and the next trigger reads it.
                return False

    def stored(self, window: list[dict], context: Context) -> Stored:
        run = episodes.reader(self.db)
        until = episodes._native(window[-1].get("timestamp"))
        received = run(learnings.RECEIVED, session_id=self.session_id,
                       until=(until or datetime.now(timezone.utc)).isoformat())
        own = run(learnings.OWN_USER_LEARNINGS, owner=context.owner, served=serving.SERVED)
        recorded = run(learnings.RECORDED_FEEDBACK, session_id=self.session_id,
                       event_ids=[e["event_id"] for e in window])
        received = learnings.with_survivors(run, feedback.with_people(run, received))
        received = [{**row, "now": feedback.successor(run, row)} for row in received]
        return Stored(received, own, recorded)

    def before(self, window: list[dict]) -> str | None:
        """The agent's last message before the window, which a person's
        "yes" or "the second one" at its start answers."""
        rows = em._rows(self.db, BEFORE, session_id=self.session_id,
                        first=window[0]["event_id"])
        return em._cut(rows[0]["text"], BEFORE_CHARS) if rows else None

    def process(self, window: list[dict], key: str) -> em.Outcome:
        context = self.context()
        other = self.writers(window, context)
        if other:
            return em.Outcome("split", "another person writes from here", other)
        prepared = learnings.prepare_window(
            window, context.owner, context.messages, context.failures)
        if not prepared.items:
            # Nothing a learning could cite, so no call is made. The run
            # still marks the events processed.
            try:
                self.commit(window, key, context, prepared, Gated([], [], {}, 0),
                            model=None, input_chars=0)
            except em.Stale as exc:
                return em.Outcome("stale", str(exc))
            return em.Outcome("lifecycle")
        stored = self.stored(window, context)
        attended = learnings.attended(prepared)
        before = self.before(window)
        fixed = learnings.fixed_failures(prepared)
        if not attended and not fixed:
            # A run nobody took part in, where no failed call was fixed.
            # What it found out about the project was mostly what memory had
            # given it, or a question it left open, so no call is made. The
            # learnings its messages name were followed all the same.
            received = stored.by_display(stored.received)
            refs = prepared.refs()
            gated = Gated([], [], {}, 0)
            gated.applied = learnings.applied_links(
                learnings.named_links(refs, received), refs, received)
            try:
                self.commit(window, key, context, prepared, gated, model=None, input_chars=0)
            except em.Stale as exc:
                return em.Outcome("stale", str(exc))
            return em.Outcome("lifecycle", "no person, no fixed failure")
        standing = em._cut(context.standing, STANDING_CHARS) if context.standing else None
        waiting = questions.for_window(
            episodes.reader(self.db), self.session_id, context.owner,
            [e["event_id"] for e in window])
        extra = "\n\n" + questions.window_part(waiting, prepared.refs(), context.project) \
            if waiting else ""
        instructions = learnings.EXTRACTION_INSTRUCTIONS + (
            questions.WINDOW_INSTRUCTIONS if waiting else "")
        lists = dict(received=stored.received, own=stored.own, recorded=stored.recorded)
        frame = learnings.extraction_input(
            context.project, context.owner, standing, before, "", prepared.tools,
            **lists)
        budget = INPUT_CHARS - len(instructions) - len(frame) - len(extra) - 400
        text = learnings.fit_window(prepared, budget, MESSAGE_FLOOR)
        if text is None:
            return em.Outcome("split", "input over budget", em.split_point(window, budget))
        prompt = learnings.extraction_input(
            context.project, context.owner, standing, before, text,
            prepared.tools, **lists) + extra
        messages = [
            {"role": "system", "content": instructions},
            {"role": "user", "content": prompt},
        ]
        input_chars = len(instructions) + len(prompt)
        started = time.monotonic()
        try:
            answer = _complete(messages, OUTPUT_TOKENS)
        except Exception as exc:
            self.record(key, window, "failed", f"model call failed: {exc}", input_chars)
            return em.Outcome("failed", f"model call failed: {exc}")
        try:
            output = em.parse_response(answer)
            raw = output.get("learnings")
            if not isinstance(raw, list):
                raise em.Invalid("learnings must be a list")
        except em.Truncated as exc:
            self.record(key, window, "truncated", str(exc), input_chars)
            return em.Outcome("split", str(exc))
        except em.Invalid as exc:
            self.record(key, window, "failed", f"invalid output: {exc}", input_chars)
            if em._rows(self.db, UNREADABLE, session_id=self.session_id,
                        key=key)[0]["runs"] < em.MAX_FAILURES:
                return em.Outcome("invalid", str(exc))
            # Given up: the feedback that waits for this writer still applies.
            output, raw = {}, []
        refs = prepared.refs()
        received = stored.by_display(stored.received)
        checked = feedback.check(
            output.get("feedback"), refs, received, stored.by_display(stored.own),
            {row["id"] for row in stored.recorded}, context.owner, self.session_id,
            context.project)
        # Every run of a cron's `claude -p` would confirm what its prompt repeats.
        headless = {e["event_id"] for e in window if e.get("attended") is False}
        checked.items = [i for i in checked.items
                         if i.verdict != "confirm" or i.from_event not in headless]
        said: dict[str, set[str]] = {}
        for event, learning in [(row["event"], row["id"]) for row in stored.recorded] + [
                (item.from_event, item.learning) for item in checked.items if item.from_event]:
            said.setdefault(event, set()).add(learning)
        try:
            gated = self.gate(raw, prepared, context, said,
                              only=None if attended else fixed)
        except Failed as exc:
            self.record(key, window, "failed", str(exc), input_chars)
            return em.Outcome("failed", str(exc))
        gated.feedback = checked.items
        gated.dropped += [{**d, "by": "feedback"} for d in checked.dropped]
        gated.applied = learnings.applied_links(output.get("applied"), refs, received)
        gated.answers = questions.check_answers(
            output.get("answers"), waiting, refs, episodes.reader(self.db), self.session_id,
            context.owner)
        try:
            written = self.commit(window, key, context, prepared, gated,
                                  model=self.model, input_chars=input_chars)
        except em.Stale as exc:
            return em.Outcome("stale", str(exc))
        return em.Outcome(
            "committed",
            f"returned={gated.returned} stored={written.stored} "
            f"restated={written.restated} dropped={len(gated.dropped)} "
            f"input_chars={input_chars} seconds={time.monotonic() - started:.1f}",
        )

    # the gate ----------------------------------------------------------------

    def gate(self, raw: list, prepared: learnings.Window, context: Context,
             feedback_events: dict[str, set[str]] | None = None,
             only: set[str] | None = None) -> Gated:
        """Each proposed learning through the rule checks, then the safety
        and consistency check.

        A message that gave feedback on a stored learning may state other
        things as well. A learning that cites it is compared with that
        stored learning and dropped only when it restates or contradicts
        it, because that part is handled as feedback.
        ``only`` holds the failed calls a learning has to cite, in a window
        where no person took part.
        A failed judge call fails the run, since nothing is stored
        unchecked. An answer the code cannot read drops that one learning.
        """
        refs = prepared.refs()
        proposals, dropped, targets = [], [], {}
        for position, item in enumerate(raw, start=1):
            try:
                proposal, rule = learnings.rule_checks(item, position, refs, prepared.tools)
            except Exception as exc:
                raise Failed(f"rule checks failed: {exc!r}") from exc
            if proposal and only is not None and not (
                    proposal.kind == "pitfall" and only & {i.ref for i in proposal.evidence}):
                proposal, rule = None, "unattended"
            if proposal:
                proposals.append(proposal)
                targets[position] = learnings.feedback_targets(item, refs, feedback_events or {})
            else:
                dropped.append({"position": position, "by": "rule", "reason": rule})
        vectors = _embed([p.statement for p in proposals]) if proposals else None
        run = episodes.reader(self.db)
        decisions = []
        for index, proposal in enumerate(proposals):
            if not self.acquire():
                raise Failed("the lease passed to another worker during the gate")
            proposal.embedding = vectors[index] if vectors else None
            stored = learnings.closest(run, proposal.statement, proposal.embedding,
                                       context.project, context.owner)
            about = targets[proposal.position]
            stored = learnings.with_targets(run, stored, about)
            messages = [
                {"role": "system", "content": learnings.JUDGE_INSTRUCTIONS},
                {"role": "user", "content": learnings.judge_input(proposal, stored, about)},
            ]
            try:
                answer = _complete(messages, JUDGE_TOKENS)
            except Exception as exc:
                raise Failed(f"safety and consistency call failed: {exc}") from exc
            try:
                verdict = learnings.parse_verdict(em.parse_response(answer))
            except ValueError:
                dropped.append({"position": proposal.position, "by": "judge",
                                "reason": "unreadable"})
                continue
            named = next((r["id"] for r in stored if r["display_id"] == verdict.target), None)
            if verdict.safe and verdict.relation != "new" and named in about:
                dropped.append({"position": proposal.position, "by": "judge",
                                "reason": "feedback_message"})
                continue
            decision = learnings.decide(proposal, verdict, stored, context.owner)
            if decision.action == "drop":
                dropped.append({"position": proposal.position, "by": "judge",
                                "reason": "unsafe"})
            decisions.append(decision)
        named = [d for d in decisions if d.action != "drop" and d.proposal.task]
        tasks = {}
        if named:
            resolver = learnings.TaskResolver(run, _embed)
            tasks = {d.proposal.position: resolver.resolve(d.proposal.task) for d in named}
            request = (context.summary or {}).get("request") or next(
                (item.text for item in prepared.items if item.role == "user"), None)
            for pattern in {id(p): p for p in tasks.values()}.values():
                learnings.add_request(pattern, request, _embed)
        return Gated(decisions, dropped, tasks, len(raw))

    # writes ------------------------------------------------------------------

    def record(self, key: str, window: list[dict], status: str, error: str,
               input_chars: int) -> None:
        """A failed or truncated run: diagnostics only, no edges."""
        props = {
            "id": f"lrun:{self.session_id}:{key}:{status}:{uuid.uuid4().hex[:8]}",
            "job": JOB,
            "status": status,
            "session_id": self.session_id,
            "window_key": key,
            "llm_model": self.model,
            "event_count": len(window),
            "input_chars": input_chars,
            "error": error[:2000],
        }
        try:
            em._write(self.db, em.RECORD_RUN, props=props)
        except Exception as exc:
            log(f"session={self.session_id} could not record the {status} run: {exc}")

    def commit(self, window, key, context: Context, prepared: learnings.Window,
               gated: Gated, model, input_chars: int) -> learnings.Written:
        run_id = f"lrun:{self.session_id}:{key}"
        run_props = {
            "id": run_id,
            "job": JOB,
            "status": "completed",
            "session_id": self.session_id,
            "window_key": key,
            "llm_model": model,
            "event_count": len(window),
            "input_chars": input_chars,
            "input_summary_version": (context.summary or {}).get("version"),
            "messages_through": prepared.messages,
            "failures_through": prepared.failures,
            "learnings_returned": gated.returned,
            "learnings_dropped": len(gated.dropped),
            "dropped_json": json.dumps(gated.dropped) if gated.dropped else None,
        }
        run_props = {k: v for k, v in run_props.items() if v is not None}
        event_ids = [e["event_id"] for e in window]
        # Corrections waiting for this writer, and their new statements'
        # embeddings, computed before the transaction.
        pending = em._rows(self.db, feedback.ACCEPTED, session_id=self.session_id)
        statements = [(row["f"]["id"], row["f"]["statement"]) for row in pending
                      if row["f"]["verdict"] == "correct" and row["f"].get("statement")]
        statements += [(item.id, item.statement) for item in gated.feedback or []
                       if item.verdict == "correct" and item.status == "accepted"]
        vectors = _embed([text for _, text in statements]) if statements else None
        embeddings = {key: vectors[i] for i, (key, _) in enumerate(statements)} if vectors else {}

        def work(tx):
            head = tx.run(LOCK_AND_CHECK, session_id=self.session_id,
                          owner=self.owner).single()
            if not head or not head["leased"]:
                raise em.Stale("the lease expired or passed to another worker")
            if tx.run(em.ALREADY_PROCESSED, event_ids=event_ids,
                      job=JOB).single()["processed"]:
                raise em.Stale("part of the window was processed meanwhile")
            tx.run(em.CREATE_RUN, props=run_props, event_ids=event_ids).consume()

            def display_numbers(count: int) -> range:
                last = tx.run(em.NEXT_DISPLAY_IDS, prefix="l", count=count).single()["last"]
                return range(last - count + 1, last + 1)

            written = learnings.write(
                tx, gated.decisions, run_id, self.session_id, key, context.project,
                context.owner, gated.tasks, display_numbers)
            for item in gated.feedback or []:
                feedback.record(tx, item)
            for item in gated.answers or []:
                questions.store_answer(
                    tx, item["q"], by=context.owner, event_id=item["event_id"],
                    answer=item["answer"], quote=item["quote"], outcome="answered",
                    source="extraction")
            if gated.applied:
                tx.run(APPLY_LINKS, links=gated.applied).consume()
            rows = [record.data() for record in
                    tx.run(feedback.ACCEPTED, session_id=self.session_id)]
            if rows:
                applied = feedback.apply(tx, rows, run_id, display_numbers, embeddings)
                tx.run("MATCH (r:ExtractionRun {id: $run_id}) "
                       "SET r.feedback_applied = $count, r.versions = $versions",
                       run_id=run_id, count=len(rows), versions=applied.versions).consume()
            tx.run(
                "MATCH (r:ExtractionRun {id: $run_id}) "
                "SET r.learnings_stored = $stored, r.learnings_restated = $restated",
                run_id=run_id, stored=written.stored, restated=written.restated,
            ).consume()
            tx.run(FINISH, session_id=self.session_id, messages=prepared.messages,
                   failures=prepared.failures).consume()
            return written

        return self.db.execute_write(work)


def _prepare_schema(db) -> None:
    from llm import embeddings_ready

    episodes.ensure_episode_schema(db)
    learnings.ensure_learning_schema(db, embeddings_ready())


def extract(session_ids: list[str]) -> None:
    database = neo4j_config()[3]
    with graph_driver(connection_timeout=5.0, max_retry_time=15.0) as driver:
        with driver.session(database=database) as db:
            _prepare_schema(db)
            for session_id in session_ids:
                try:
                    Worker(db, session_id).run()
                except Exception as exc:
                    log(f"session={session_id} worker error: {exc!r}")
                profiles.refresh_for_session(db, session_id)


def sweep_sessions(payload: dict) -> list[str]:
    """This user's recent sessions in the project that still hold a closing
    event no completed learning run has processed, and no live lease."""
    database = neo4j_config()[3]
    with graph_driver(connection_timeout=5.0) as driver:
        with driver.session(database=database) as db:
            rows = em._rows(
                db, SWEEP_CANDIDATES, user=user_id(),
                project=project_id(payload.get("cwd")),
                current=str(payload.get("session_id") or ""),
                days=SWEEP_DAYS, closing=list(CLOSING_EVENTS), limit=SWEEP_SESSIONS,
            )
    return [row["session_id"] for row in rows]


# --- entry points ---------------------------------------------------------------


def run_worker(payload: dict) -> None:
    """Append the closing event, then extract from the session's ready
    windows. The episode worker appends the same event; the content hash
    makes the two writes one node."""
    from log_event import build_event_props

    session_id = str(payload.get("session_id") or "")
    event_name = str(payload.get("hook_event_name") or "")
    if not session_id or session_id == "unknown" or event_name not in CLOSING_EVENTS:
        return
    database = neo4j_config()[3]
    with graph_driver(connection_timeout=5.0) as driver:
        with driver.session(database=database) as db:
            append_event(db, session_id, event_name, build_event_props(payload))
    extract([session_id])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--sweep", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--session", help="extract from one session in the foreground")
    args = parser.parse_args()
    script = Path(__file__)
    try:
        # A headless helper call spawned by hooks/llm.py is not a session.
        if in_llm_subprocess():
            return 0
        load_env()
        if args.session:
            extract([args.session])
            return 0
        payload = read_payload()
        if args.worker:
            run_worker(payload)
        elif args.sweep:
            sessions = sweep_sessions(payload)
            if sessions:
                log(f"sweep: {len(sessions)} session(s) with ready windows")
                extract(sessions)
        elif payload.get("hook_event_name") in CLOSING_EVENTS:
            em.spawn("--worker", payload, script=script, log_name="learn.log")
        elif payload.get("hook_event_name") == "SessionStart":
            em.spawn("--sweep", payload, script=script, log_name="learn.log")
    except Exception as exc:  # hook must never crash the session
        print(f"[extract_learnings] error: {exc!r}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
