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
   custom instructions the session started with and the agent's last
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
window. After three tries it stops calling and stores the window without
learnings, so that a person's feedback in it still applies. An input over budget or a truncated response splits the window.

Run by hand, ``--session ID`` processes one session in the foreground.
Worker output goes to ``~/.unified-agent-memory/logs/learn.log``. The log
and the run record name a dropped learning by its position and the rule
that dropped it, never by its text, which may be the credential that
caused the drop.
"""

from __future__ import annotations

import json
import sys
import time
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
from common import prompt_origin, worker_log  # noqa: E402

log = worker_log("learn")

JOB = "learning"

# The whole extraction input, instructions included, as for the episode job.
INPUT_CHARS = 30_000
MESSAGE_FLOOR = 1_500
CUSTOM_INSTRUCTIONS_CHARS = 6_000
OUTPUT_TOKENS = 8_000
JUDGE_TOKENS = 1_000

BUNDLED_PROMPT = HOOK_DIR / "default_system_prompt.md"


# --- queries ------------------------------------------------------------------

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
       coalesce(s.scheduled, s.on_demand, false) AS scheduled,
       sum {.version, .headline, .request, .progress, .outcome} AS summary,
       coalesce(s.learning_message_count, 0) AS messages,
       coalesce(s.learning_failure_count, 0) AS failures
"""

# The custom instructions the session started with: the SystemPrompt its
# latest injecting SessionStart links to. A session that got the bundled
# prompt has no link.
CUSTOM_INSTRUCTIONS = """
MATCH (:Session {session_id: $session_id})-[:HAS_EVENT]->(e:SessionEvent)
WHERE e.event_name = 'SessionStart' AND e.prompt_name IS NOT NULL
WITH e ORDER BY e.timestamp DESC LIMIT 1
OPTIONAL MATCH (e)-[:INJECTED_PROMPT]->(p:SystemPrompt)
RETURN p.content AS content, e.prompt_source AS source
"""

# The session keeps how many messages and failed calls its completed
# learning runs have numbered, so ids continue across windows.
FINISH = """
MATCH (s:Session {session_id: $session_id})
SET s.learning_message_count = $messages,
    s.learning_failure_count = $failures
"""

# The failed tries of a window. A model that cannot be reached is no fault
# of the window, so such a try counts once the model has answered since.
TRIES = """
MATCH (r:ExtractionRun {session_id: $session_id, window_key: $key, status: 'failed'})
WHERE r.job = 'learning' AND (r.error STARTS WITH 'invalid output' OR EXISTS {
    MATCH (later:ExtractionRun {job: 'learning', status: 'completed'})
    WHERE later.llm_model IS NOT NULL AND later.created_at > r.created_at
})
RETURN count(r) AS tries
"""
MAX_TRIES = 3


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
    custom_instructions: str | None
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


class Worker(em.Worker):
    """Extracts learnings from one session's ready windows while it holds
    the lease. The loop over the windows is the episode worker's."""

    job = JOB
    lease_name = "learning"
    pending = PENDING_WINDOW
    log = staticmethod(log)

    def context(self) -> Context:
        row = em._rows(self.db, SESSION_CONTEXT, session_id=self.session_id)[0]
        custom_instructions = None
        prompts = em._rows(self.db, CUSTOM_INSTRUCTIONS, session_id=self.session_id)
        if prompts:
            custom_instructions = prompts[0]["content"]
            if not custom_instructions and prompts[0]["source"] == "bundled":
                custom_instructions = bundled_prompt()
        return Context(
            project=row["project"], owner=row["owner"] or "unknown",
            summary=row["summary"], custom_instructions=custom_instructions,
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

    def process(self, window: list[dict], key: str, _reason=None) -> em.Outcome:
        """One extraction call and the gate. The episode worker's loop passes
        the reason an answer was invalid; here the window waits instead."""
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
        custom_instructions = (
            em._cut(context.custom_instructions, CUSTOM_INSTRUCTIONS_CHARS)
            if context.custom_instructions else None)
        waiting = questions.for_window(
            episodes.reader(self.db), self.session_id, context.owner,
            [e["event_id"] for e in window])
        extra = "\n\n" + questions.window_part(waiting, prepared.refs(), context.project) \
            if waiting else ""
        instructions = learnings.EXTRACTION_INSTRUCTIONS + (
            questions.WINDOW_INSTRUCTIONS if waiting else "")
        lists = dict(received=stored.received, own=stored.own, recorded=stored.recorded)
        frame = learnings.extraction_input(
            context.project, context.owner, custom_instructions, before, "",
            prepared.tools, **lists)
        budget = INPUT_CHARS - len(instructions) - len(frame) - len(extra) - 400
        text = learnings.fit_window(prepared, budget, MESSAGE_FLOOR)
        if text is None:
            return em.Outcome("split", "input over budget", em.split_point(window, budget))
        prompt = learnings.extraction_input(
            context.project, context.owner, custom_instructions, before, text,
            prepared.tools, **lists) + extra
        messages = [
            {"role": "system", "content": instructions},
            {"role": "user", "content": prompt},
        ]
        input_chars = len(instructions) + len(prompt)
        started = time.monotonic()
        tried = em._rows(self.db, TRIES, session_id=self.session_id, key=key)[0]["tries"]
        try:
            # Given up: the feedback that waits for this writer still applies.
            output = {"learnings": []} if tried >= MAX_TRIES else em.parse_response(
                _complete(messages, OUTPUT_TOKENS))
            raw = output.get("learnings")
            if not isinstance(raw, list):
                raise em.Invalid("learnings must be a list")
        except em.Truncated as exc:
            self.record(key, window, "truncated", str(exc), input_chars)
            return em.Outcome("split", str(exc))
        except Exception as exc:
            what = "invalid output" if isinstance(exc, em.Invalid) else "model call failed"
            self.record(key, window, "failed", f"{what}: {exc}", input_chars)
            return em.Outcome("failed", f"{what}: {exc}")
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
        said: dict[str, dict[str, bool]] = {}
        for event, learning, verdict, beside in [
                (row["event"], row["id"], row["verdict"], row["beside"])
                for row in stored.recorded] + [
                (i.from_event, i.learning, i.verdict, i.applies_to == "open")
                for i in checked.items if i.from_event]:
            said.setdefault(event, {})[learning] = (
                beside or verdict not in ("retract", "exception"))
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
                                  model=None if tried >= MAX_TRIES else self.model,
                                  input_chars=input_chars)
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
             feedback_events: dict[str, dict[str, bool]] | None = None,
             only: set[str] | None = None) -> Gated:
        """Each proposed learning through the rule checks, then the safety
        and consistency check.

        A message that gave feedback on a stored learning may state other
        things as well. A learning that cites it is compared with that
        stored learning and dropped when it restates or contradicts it,
        because that part is handled as feedback. A retraction or an
        exception puts nothing in the place of what it is about, so a rule
        that such a message states is stored beside it.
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
            if not self.lease.acquire():
                raise Failed("the lease passed to another worker during the gate")
            proposal.embedding = vectors[index] if vectors else None
            stored = learnings.closest(run, proposal.statement, proposal.embedding,
                                       context.project, context.owner)
            about = targets[proposal.position]
            stored = feedback.with_people(run, learnings.with_targets(run, stored, about))
            try:
                verdict = self.judge(proposal, stored, about)
                if not verdict.safe and (said := learnings.persons_part(proposal, verdict)):
                    # What the agent added failed the check. What the person
                    # said goes through it again, on its own.
                    proposal, verdict = said, self.judge(said, stored, about, verdict.reason)
            except ValueError:
                dropped.append({"position": proposal.position, "by": "judge",
                                "reason": "unreadable"})
                continue
            named = next((r["id"] for r in stored if r["display_id"] == verdict.target), None)
            beside = False
            if verdict.safe and verdict.relation != "new" and named in about:
                if verdict.relation == "restates" or about[named]:
                    dropped.append({"position": proposal.position, "by": "judge",
                                    "reason": "feedback_message"})
                    continue
                beside = True
            settled = learnings.as_stated(proposal, verdict)
            if settled is None:
                dropped.append({"position": proposal.position, "by": "judge",
                                "reason": "user_scope"})
                continue
            if settled.embedding is None and vectors:
                again = _embed([settled.statement])
                settled.embedding = again[0] if again else None
            if beside and settled.origin not in serving.PERSON_ORIGINS:
                # Set aside for one task: the agent's own wording of that is
                # no rule for the next ones.
                dropped.append({"position": proposal.position, "by": "judge",
                                "reason": "feedback_message"})
                continue
            proposal = settled
            decision = learnings.decide(proposal, verdict, stored, context.owner)
            if beside and decision.action in ("supersede", "superseded"):
                decision.action = "conflict"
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

    def judge(self, proposal, stored: list[dict], about, refused: str = "") -> learnings.Verdict:
        messages = [
            {"role": "system", "content": learnings.JUDGE_INSTRUCTIONS},
            {"role": "user", "content": learnings.judge_input(proposal, stored, about, refused)},
        ]
        try:
            answer = _complete(messages, JUDGE_TOKENS)
        except Exception as exc:
            raise Failed(f"safety and consistency call failed: {exc}") from exc
        return learnings.parse_verdict(em.parse_response(answer))

    # writes ------------------------------------------------------------------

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
            self.lease.check(tx)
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
    if session_ids:
        with em.worker_session() as db:
            _prepare_schema(db)
            for session_id in session_ids:
                try:
                    Worker(db, session_id).run()
                except Exception as exc:
                    log(f"session={session_id} worker error: {exc!r}")
                profiles.refresh_for_session(db, session_id)


def main() -> int:
    return em.run_job("extract_learnings", __doc__.splitlines()[0], extract, JOB, __file__,
                      "learn.log")


if __name__ == "__main__":
    sys.exit(main())
