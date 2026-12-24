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
"""The maintenance job: read the whole store and resolve what it can.

Wired in hooks/hooks.json on ``SessionStart`` (startup). The hook starts a
detached worker and returns, as the other background jobs do. The worker
looks at two scopes, the session's project and the session owner's user
learnings, and runs a pass over each one that is due: 20 learnings have
arrived since its last pass, or a day has gone by. The parts of a pass are
in ``hooks/maintenance.py``. A pass:

1. Takes a lease on the scope's node, so two sessions that start together
   run one pass.
2. Sorts the scope's learnings into groups, in code, and makes one model
   call for each group that holds a pair nobody has compared. Each answer
   is checked and written in a transaction of its own, with a
   ``Comparison`` that says which learnings the call saw. A worker that
   dies between the call and the write leaves nothing behind, and the next
   pass asks again.
3. Asks, for a learning that a recorded change is newer than, whether the
   change could make it stop holding (``UAM_CHANGE_LOG``, off by default).
4. Marks what nobody found again, archives what stayed stale, and sets
   ``trusted``.
5. Records an ``ExtractionRun`` with ``job: 'maintenance'``. A failed model
   call ends the pass and is recorded as a failed run, which the
   session-start warning reports. The next session start tries again.

A project pass that completes then hands over to ``distill.run_after_pass``
when that module is installed. Run by hand, ``--now`` runs both passes in
the foreground whether they are due or not. ``UAM_MAINTENANCE=off`` turns
the job off. Worker output goes to
``~/.unified-agent-memory/logs/maintain.log``.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import socket
import sys
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOOK_DIR = Path(__file__).resolve().parent
if str(HOOK_DIR) not in sys.path:
    sys.path.insert(0, str(HOOK_DIR))

import episodes  # noqa: E402
import extract_memory as em  # noqa: E402
import learnings  # noqa: E402
import maintenance as mt  # noqa: E402
from common import (  # noqa: E402
    create_schema,
    graph_driver,
    in_llm_subprocess,
    load_env,
    neo4j_config,
    project_id,
    read_payload,
    user_id,
)

LEASE_SECONDS = 900
OFF = ("off", "false", "0", "no")


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"{stamp} [maintain] {message}", file=sys.stderr, flush=True)


# --- queries ------------------------------------------------------------------

# The episode job's lease statements, on the scope's node: the project, or
# the person whose own learnings the pass reads.
_SESSION_NODE = "(s:Session {session_id: $session_id})"
LEASE = em.LEASE.replace("extraction_lease", "maintenance_lease").replace(
    _SESSION_NODE, "__NODE__")
RELEASE = em.RELEASE.replace("extraction_lease", "maintenance_lease").replace(
    _SESSION_NODE, "__NODE__")

DUE = """
MATCH __NODE__
OPTIONAL MATCH (l:Learning) WHERE __OWNS__
WITH s, count(l) AS learnings,
     count(CASE WHEN s.maintenance_at IS NULL OR l.created_at > s.maintenance_at
                THEN l END) AS arrived
RETURN learnings, arrived, s.maintenance_at AS last
"""

# A pass that cannot succeed would otherwise run at every session start.
FAILED_TODAY = """
MATCH (r:ExtractionRun {job: $job, scope: $scope, scope_id: $scope_id, status: 'failed'})
WHERE r.created_at >= datetime() - duration({days: 1})
RETURN count(r) AS runs
"""
MAX_FAILED = 3

LOCK_AND_CHECK = """
MATCH __NODE__
SET s._uam_lock = true
RETURN coalesce(s.maintenance_lease_owner = $owner
                AND s.maintenance_lease_until > datetime(), false) AS leased
"""

UNLOCK = "MATCH __NODE__ REMOVE s._uam_lock"

FINISH = """
MATCH __NODE__
SET s.maintenance_at = datetime($started)
"""

LINK_COMPARISONS = """
MATCH (r:ExtractionRun {id: $run_id})
MATCH (c:Comparison {run_id: $run_id})
MERGE (r)-[:MADE]->(c)
"""


@contextmanager
def _pass_model():
    """``UAM_MAINTENANCE_MODEL`` for the pass alone, on either backend. A pass
    makes few calls a day and has to weigh conditions, so on headless Claude
    it uses a stronger model than the jobs that run after each turn."""
    from llm import llm_backend

    chosen = (os.getenv("UAM_MAINTENANCE_MODEL") or "").strip() or (
        "sonnet" if llm_backend() == "claude-cli" else "")
    name = "UAM_CLAUDE_CLI_MODEL" if llm_backend() == "claude-cli" else "UAM_LLM_MODEL"
    before = os.environ.get(name)
    if chosen:
        os.environ[name] = chosen
    try:
        yield
    finally:
        if chosen and before is None:
            os.environ.pop(name, None)
        elif chosen:
            os.environ[name] = before


def _complete(messages, max_tokens: int) -> str:
    from llm import llm_complete

    with _pass_model():
        return llm_complete(messages, max_tokens=max_tokens)


def _embeddings_on() -> bool:
    from llm import embeddings_ready

    return embeddings_ready()


# --- the pass -----------------------------------------------------------------


class Failed(RuntimeError):
    """The pass cannot complete; the next session start tries again."""


@dataclass
class Report:
    """How one pass ended: ``completed``, ``failed``, ``held`` when another
    worker has the lease, or ``not due``."""

    outcome: str
    counts: mt.Counts = field(default_factory=mt.Counts)
    detail: str = ""
    run_id: str | None = None


class Pass:
    """One maintenance pass over one scope, while it holds the lease.

    ``lookup`` and ``changes`` read the team's own data: see
    ``maintenance.record_lookup`` and ``maintenance.recorded_changes``.
    ``now`` is the time every age is counted from.
    """

    def __init__(self, db, scope: mt.Scope, user: str = "", now: datetime | None = None,
                 lookup=None, changes: list[dict] | None = None,
                 session_id: str | None = None):
        self.db = db
        self.scope = scope
        self.user = user
        self.now = now or datetime.now(timezone.utc)
        self.lookup = lookup
        self.changes = changes or []
        self.session_id = session_id
        self.owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        with _pass_model():
            self.model = em._completion_model()
        self.run_id = f"mrun:{scope.kind}:{scope.id}:{uuid.uuid4().hex[:12]}"
        self.limit = mt.setting("UAM_MAINTENANCE_CALLS", mt.MAX_CALLS)
        self.counts = mt.Counts()
        self.unreadable = 0

    def _query(self, cypher: str) -> str:
        return mt.scoped(cypher, self.scope)

    # lease -------------------------------------------------------------------

    def acquire(self) -> bool:
        rows = em._write(self.db, self._query(LEASE), scope_id=self.scope.id,
                         owner=self.owner, seconds=LEASE_SECONDS)
        return bool(rows and rows[0]["free"])

    def release(self) -> None:
        try:
            em._write(self.db, self._query(RELEASE), scope_id=self.scope.id,
                      owner=self.owner)
        except Exception as exc:
            log(f"{self.scope.kind}={self.scope.id} lease release failed: {exc}")

    def write(self, fn, *args):
        """``fn(tx, *args)`` in a transaction that first checks the lease."""

        def work(tx):
            head = tx.run(self._query(LOCK_AND_CHECK), scope_id=self.scope.id,
                          owner=self.owner).single()
            if not head or not head["leased"]:
                raise em.Stale("the lease expired or passed to another worker")
            result = fn(tx, *args)
            tx.run(self._query(UNLOCK), scope_id=self.scope.id).consume()
            return result

        return self.db.execute_write(work)

    # due ---------------------------------------------------------------------

    def due(self) -> bool:
        rows = em._rows(self.db, self._query(DUE), scope_id=self.scope.id)
        if not rows or not rows[0]["learnings"]:
            return False
        if em._rows(self.db, FAILED_TODAY, job=mt.JOB, scope=self.scope.kind,
                    scope_id=self.scope.id)[0]["runs"] >= MAX_FAILED:
            return False
        last = episodes._native(rows[0]["last"])
        if last is None or rows[0]["arrived"] >= mt.setting(
                "UAM_MAINTENANCE_NEW", mt.NEW_LEARNINGS):
            return True
        hours = mt.setting("UAM_MAINTENANCE_HOURS", mt.HOURS)
        return self.now - last >= timedelta(hours=hours)

    # the steps ---------------------------------------------------------------

    def run(self, force: bool = False) -> Report:
        if not force and not self.due():
            return Report("not due")
        if not self.acquire():
            return Report("held")
        try:
            # Another worker may have finished between the check and the lease.
            if not force and not self.due():
                return Report("not due")
            return self._run()
        except em.Stale as exc:
            return Report("held", self.counts, str(exc), self.run_id)
        except Failed as exc:
            self.record("failed", str(exc))
            return Report("failed", self.counts, str(exc), self.run_id)
        finally:
            self.release()

    def _run(self) -> Report:
        self.compare_groups()
        if self.changes and self.scope.kind == "project":
            self.check_changes()
        if self.unreadable and self.unreadable == self.counts.calls:
            raise Failed("invalid output: no answer of the pass could be read")
        if self.scope.kind == "project":
            self.counts.add(self.write(mt.write_age, self.scope.id, self.now))
        state = self.load()
        self.counts.add(self.write(mt.write_trust, self.scope, mt.compared(state),
                                   self.run_id, self.now))
        self.record("completed", None)
        return Report("completed", self.counts, "", self.run_id)

    def load(self) -> mt.State:
        try:
            return mt.load(episodes.reader(self.db), self.scope, self.lookup,
                           _embeddings_on())
        except Exception as exc:
            raise Failed(f"the store could not be read: {exc}") from exc

    def ask(self, instructions: str, prompt: str, tokens: int):
        """One model call, parsed; None when the answer is not JSON."""
        if not self.acquire():
            raise em.Stale("the lease passed to another worker")
        self.counts.calls += 1
        messages = [{"role": "system", "content": instructions},
                    {"role": "user", "content": prompt}]
        try:
            answer = _complete(messages, tokens)
        except Exception as exc:
            raise Failed(f"model call failed: {exc}") from exc
        try:
            return em.parse_response(answer)
        except em.Invalid:
            return None

    def compare_groups(self) -> None:
        """One call for each group that holds a pair nobody has compared.

        The store is read again after each write, because a merge changes
        who is in the groups that follow.
        """
        tried: set[frozenset] = set()
        seen: set[str] = set()
        while True:
            state = self.load()
            waiting = [call for group in mt.groups(state)
                       for call in mt.calls_for(group, state)]
            waiting = [call for call in waiting
                       if frozenset(i.token for i in call.everything()) not in tried]
            if not waiting:
                break
            if self.counts.calls >= self.limit:
                self.counts.left += len(waiting)
                break
            group = waiting[0]
            tried.add(frozenset(i.token for i in group.everything()))
            if group.label not in seen:
                seen.add(group.label)
                self.counts.groups += 1
            data = self.ask(mt.GROUP_INSTRUCTIONS, mt.group_input(group, state),
                            mt.GROUP_TOKENS)
            try:
                answer = mt.check_answer(data, group, state)
            except learnings.Unreadable:
                self.unreadable += 1
                self.counts.rejected += 1
                continue
            self.counts.add(self.write(mt.write_group, self.scope, group, answer,
                                       self.run_id, uuid.uuid4().hex))

    def check_changes(self) -> None:
        done: set[str] = set()
        for item, change in mt.overtaken(self.load().items, self.changes):
            if item.id in done:
                continue
            if self.counts.calls >= self.limit:
                self.counts.left += 1
                continue
            data = self.ask(mt.CHANGE_INSTRUCTIONS, mt.change_input(item, change),
                            mt.CHANGE_TOKENS)
            try:
                stale, reason = mt.parse_change_answer(data)
            except learnings.Unreadable:
                self.unreadable += 1
                self.counts.rejected += 1
                continue
            if self.write(mt.write_change, item, change, stale, reason, self.now):
                self.counts.stale += 1
                done.add(item.id)

    # the record --------------------------------------------------------------

    def record(self, status: str, error: str | None) -> None:
        """The pass's own ``ExtractionRun``. ``user_id`` says who started
        it, because no session's window is behind it. A pass that the call
        limit cut short leaves its scope due."""
        props = {
            "id": self.run_id, "job": mt.JOB, "status": status, "user_id": self.user,
            "session_id": self.session_id, "scope": self.scope.kind,
            "scope_id": self.scope.id, "llm_model": self.model, "error": (error or "")[:2000],
            **vars(self.counts),
        }
        props = {k: v for k, v in props.items() if v not in (None, "")}

        def work(tx):
            tx.run(em.RECORD_RUN, props=props).consume()
            tx.run(LINK_COMPARISONS, run_id=self.run_id).consume()
            if status == "completed" and not self.counts.left:
                tx.run(self._query(FINISH), scope_id=self.scope.id,
                       started=self.now.isoformat()).consume()

        try:
            self.db.execute_write(work)
        except Exception as exc:
            log(f"{self.scope.kind}={self.scope.id} could not record the {status} run: {exc}")


# --- entry points ---------------------------------------------------------------


def _prepare_schema(db) -> None:
    from llm import embeddings_ready

    learnings.ensure_learning_schema(db, embeddings_ready())
    try:
        create_schema(db, mt.COMPARISON_SCHEMA)
    except Exception as exc:
        log(f"schema: uam_comparison_id not created: {exc}")


def after_pass(driver, project: str) -> None:
    """Hand over to the task drafts, when that part is installed. Its
    failure is its own: the pass has already completed."""
    if importlib.util.find_spec("distill") is None:
        return
    try:
        importlib.import_module("distill").run_after_pass(driver, project)
    except Exception as exc:
        log(f"project={project} distill failed: {exc!r}")


def _team(fn, *args):
    """What the team's own data adds, or None: a missing file or a broken
    function costs that step, not the pass."""
    try:
        return fn(*args)
    except Exception as exc:
        log(f"{fn.__name__} skipped: {exc!r}")
        return None


def maintain(project: str, user: str, force: bool = False,
             session_id: str | None = None) -> list[Report]:
    """A pass over the project and one over the user's own learnings, each
    if it is due."""
    reports = []
    database = neo4j_config()[3]
    with graph_driver(connection_timeout=5.0, max_retry_time=15.0) as driver:
        with driver.session(database=database) as db:
            _prepare_schema(db)
            for scope in (mt.Scope("project", project), mt.Scope("user", user)):
                started = time.monotonic()
                worker = Pass(db, scope, user=user, session_id=session_id)
                try:
                    if scope.kind == "project" and (force or worker.due()):
                        worker.lookup = _team(mt.record_lookup)
                        worker.changes = _team(mt.recorded_changes, project) or []
                    report = worker.run(force)
                except Exception as exc:
                    log(f"{scope.kind}={scope.id} worker error: {exc!r}")
                    report = Report("failed", detail=repr(exc))
                if report.outcome != "not due":
                    counts = " ".join(f"{k}={v}" for k, v in vars(report.counts).items() if v)
                    log(f"{scope.kind}={scope.id} outcome={report.outcome} {counts} "
                        f"{report.detail} seconds={time.monotonic() - started:.1f}")
                reports.append(report)
        if reports[0].outcome == "completed":
            after_pass(driver, project)
    return reports


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--now", action="store_true",
                      help="run the passes in the foreground, due or not")
    args = parser.parse_args()
    try:
        # A headless helper call spawned by hooks/llm.py is not a session.
        if in_llm_subprocess():
            return 0
        load_env()
        if args.now:
            for report in maintain(project_id(), user_id(), force=True):
                print(json.dumps({"outcome": report.outcome, "detail": report.detail,
                                  **vars(report.counts)}))
            return 0
        if (os.getenv("UAM_MAINTENANCE") or "").strip().lower() in OFF:
            return 0
        payload = read_payload()
        if args.worker:
            maintain(project_id(payload.get("cwd")), user_id(),
                     session_id=str(payload.get("session_id") or "") or None)
        elif payload.get("hook_event_name") == "SessionStart":
            em.spawn("--worker", payload, script=Path(__file__), log_name="maintain.log")
    except Exception as exc:  # hook must never crash the session
        print(f"[maintain] error: {exc!r}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
