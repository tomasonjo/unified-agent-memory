#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10,<3.15"
# dependencies = ["neo4j>=5.26.0", "litellm>=1.0", "fastembed>=0.4"]
# ///
"""Recall: push memory into a session, and record what it received.

One script, five entry points, chosen by the hook event:

- ``SessionStart`` (every source): a recap of recent project activity, so
  the agent starts aware of the team's work, after the user's profile
  (``profiles.py``: how they like work done, from their own statements),
  then the project's learnings with no task, newest first, then notices of
  changes to learnings that reached the user's work. Selection is code;
  no model call. Each block names what it is and how to open more,
  because it lands beside the custom instructions from another hook and
  must stand alone.
- ``UserPromptSubmit``, for a typed prompt or a scheduled task's stored
  prompt: the instructions of the task the prompt names, when the project
  has one, and what people said about that task in earlier sessions.
- ``UserPromptSubmit``, for a prompt a person typed: up to three learnings
  whose statement, or whose task pattern's requests, is close to the
  prompt, skipping any the main agent already received.
- ``PostToolUseFailure``: the project's pitfall closest to the
  error and the failed input, placed beside the error.
- ``PostToolUse`` on the memory server's search and expand tools: records
  what they returned, so the delivery record covers what the agent opened
  itself, not only what hooks pushed.

A learning in an open conflict is always delivered with the other side.

Every delivery is recorded on the event that carried it: the exact block on
the event, and ``INJECTED_AT`` from each memory it names. Each
``SessionStart`` (startup, resume, clear, compact) is its own event and gets
its own recap, so nothing tracks what an earlier context saw. Delivery
establishes exposure, not influence.

The hook works within a time budget (``BUDGET``). What is ready by then is
delivered, a step that fails or is late costs its own block only, and
``logs/recall.log`` gets a line for each hook that ran out of time.
"""

from __future__ import annotations

import time

STARTED = time.monotonic()  # the imports below count against the hook's time

import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402
from datetime import datetime, timezone  # noqa: E402
from pathlib import Path  # noqa: E402

HOOK_DIR = Path(__file__).resolve().parent
if str(HOOK_DIR) not in sys.path:
    sys.path.insert(0, str(HOOK_DIR))

import episodes  # noqa: E402
import learnings  # noqa: E402
import presence  # noqa: E402
import profiles  # noqa: E402
import tasks  # noqa: E402
import serving  # noqa: E402
from common import (  # noqa: E402
    RUN_TAGS,
    append_event,
    graph_driver,
    in_llm_subprocess,
    load_env,
    log_file,
    neo4j_config,
    prompt_origin,
    read_payload,
    user_id,
)
from log_event import build_event_props  # noqa: E402

# Seconds from the start of this script until the hook delivers what it has.
# The harness ends a prompt's hooks after 10 (hooks.json) and drops what they
# would have said. The difference is for uv, which starts this script.
BUDGET = 7.0
# mcp__plugin_unified-agent-memory_memory__search_episodic as a plugin
# server; mcp__memory__search_episodic when the same server is configured
# directly. The delivery channel is the verb: search or expand.
MEMORY_TOOL = re.compile(r"_memory__(search|expand)_(episodic|learnings|learning)$")


WRITE_TOOLS = ("Write", "Edit", "MultiEdit")


def embed(text: str):
    """The embedding of ``text``, or None when it fails."""
    from llm import embed_texts

    try:
        return embed_texts([text])[0]
    except Exception as exc:
        print(f"[recall] embedding failed: {exc!r}", file=sys.stderr)
        return None


ANY_LEARNING = "RETURN EXISTS { MATCH (l:Learning) WHERE $kind IS NULL OR l.kind = $kind } AS any"


def can_match(run, kind: str | None = None) -> bool:
    """Whether a learning can match. Loading the embedding model is the
    slowest part of the hook, so it is not loaded for nothing."""
    from llm import embeddings_ready

    return embeddings_ready() and run(ANY_LEARNING, kind=kind)[0]["any"]


def own_preferences(run, project: str, user: str | None):
    """The person's profile, and the rows of learnings with no task.

    With profiles off, or when the profile cannot be read, the rows hold
    the person's own learnings as well. The profile goes only to the person
    it is about: a session that someone else resumed on a shared machine
    keeps its first owner in the store, and gets neither.
    """
    if not profiles.enabled():
        return profiles.Delivery(), serving.recap_learnings(run, project, user)
    if user != user_id():
        return profiles.Delivery(), serving.recap_learnings(run, project, None)
    try:
        delivery = profiles.deliver(run, user)
    except Exception as exc:
        print(f"[recall] profile skipped: {exc!r}", file=sys.stderr)
        return profiles.Delivery(), serving.recap_learnings(run, project, user)
    shared = serving.recap_learnings(run, project, None)
    own = {row["l"]["id"] for row in delivery.rows}
    return delivery, delivery.rows + [r for r in shared if r["l"]["id"] not in own]


def recap(db, payload: dict) -> str | None:
    """The user's profile, recent sessions and activity in the project, the
    learnings with no task, and changes to learnings that reached the user's
    work, as one session-start block.

    The block is recorded on its ``SessionStart`` event before it is
    returned for the harness. A notice is shown to a person once.
    """
    session_id = str(payload.get("session_id") or "")
    event_id = append_event(db, session_id, "SessionStart", build_event_props(payload))
    run = episodes.reader(db)
    state = episodes.session_state(run, session_id)
    if not state or not state["project"]:
        return None
    project, user = state["project"], state["user"]
    rows = episodes.recap_rows(run, project, session_id, user)
    profile, general = own_preferences(run, project, user)
    # First, because it is the part that concerns every task, and a harness
    # may show only the start of a long block.
    blocks = [profile.block] if profile.block else []
    episode_block = episodes.render_recap(
        project, rows["sessions"], rows["observations"], rows["own"]
    )
    if episode_block:
        blocks.append(episode_block)
    if general:
        blocks.append(serving.render_block(
            f"Stored learnings for all work on {project}:", general))
    notices = serving.change_notices(run, project, user)
    if notices:
        blocks.append(serving.render_notices(notices))
    if not blocks:
        return None
    block = "\n\n".join(blocks)
    shown = rows["sessions"] + rows["observations"] + ([rows["own"]] if rows["own"] else [])
    keys = list(dict.fromkeys(row["key"] for row in shown))

    def record(tx) -> None:
        episodes.record_delivery(tx, event_id, block, "recap", keys)
        if notices:
            serving.record_delivery(tx, event_id, None, "notice",
                                    serving.notice_keys(notices))
        if general:
            serving.record_delivery(tx, event_id, None, "recap",
                                    serving.learning_ids(general))
        profiles.record_delivery(tx, event_id, profile)

    db.execute_write(record)
    return block


def prompt_learnings(db, payload: dict, vector=None) -> str | None:
    """Learnings beside a prompt a person typed.

    A subagent's report, a message from another session, a teammate's
    message, or a scheduled task's stored prompt gets nothing: the work
    it describes is done, or no person is there to dispute what is
    delivered.
    """
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or prompt_origin(prompt) != "user":
        return None
    session_id = str(payload.get("session_id") or "")
    event_id = append_event(db, session_id, "UserPromptSubmit", build_event_props(payload))
    run = episodes.reader(db)
    state = episodes.session_state(run, session_id)
    if not state or not state["project"] or not can_match(run):
        return None
    vector = vector or embed(prompt)
    if vector is None:
        return None
    rows, vias = serving.prompt_learnings(run, vector, state["project"], user_id(),
                                          session_id)
    if not rows:
        return None
    block = serving.render_block(
        f"Stored learnings that match this prompt, from {state['project']}:", rows, vias)
    db.execute_write(serving.record_delivery, event_id, block, "prompt",
                     serving.learning_ids(rows))
    return block


TASK_ORIGINS = ("user", *RUN_TAGS)


def prompt_task(db, payload: dict) -> str | None:
    """What a prompt about a task gets beside it, without an embedding.

    Where nobody is present, a prompt that gives the task's exact name gets
    the instructions themselves: nobody would notice that the agent did not
    fetch them. That block also says which cited learnings changed since
    the version was published, and which change to it waits for a person.
    In a chat, and for a prompt that only mentions the task, it is the
    task's title, and the agent fetches the instructions with ``run_task``.
    """
    prompt = payload.get("prompt")
    origin = prompt_origin(prompt) if isinstance(prompt, str) else ""
    if origin not in TASK_ORIGINS:
        return None
    session_id = str(payload.get("session_id") or "")
    event_id = append_event(db, session_id, "UserPromptSubmit", build_event_props(payload))
    run = episodes.reader(db)
    state = episodes.session_state(run, session_id)
    if not state or not state["project"]:
        return None
    project = state["project"]
    rows = run(tasks.FOR_PROJECT, project=project)
    if rows and presence.nobody_reads(run, session_id, origin):
        row, missing = tasks.requested(prompt, rows)
        if row:
            return tasks.deliver(run, db.execute_write, project, row, session_id, event_id)
        if missing and origin == "scheduled-task":
            return tasks.render_missing(project, missing, rows)
    row = tasks.match(prompt, rows)
    if not row:
        return None
    db.execute_write(tasks.record_hint, event_id, [row], "name")
    return tasks.render_hint(project, [row], named=True)


def similar_tasks(db, payload: dict, vector) -> str | None:
    """The titles of tasks that a typed prompt may ask for in other words.
    Each is named once in a session."""
    session_id = str(payload.get("session_id") or "")
    event_id = append_event(db, session_id, "UserPromptSubmit", build_event_props(payload))
    run = episodes.reader(db)
    state = episodes.session_state(run, session_id)
    if not state or not state["project"] or tasks.match(
            payload["prompt"], run(tasks.FOR_PROJECT, project=state["project"])):
        return None
    rows = tasks.similar(run, db.execute_write, state["project"], vector, session_id)
    if not rows:
        return None
    db.execute_write(tasks.record_hint, event_id, rows, "meaning")
    return tasks.render_hint(state["project"], rows)


def by_meaning(db, payload: dict) -> str | None:
    """What a typed prompt gets by its meaning: titles of tasks, then
    learnings. The prompt is embedded once for both."""
    from llm import embeddings_ready

    prompt = payload.get("prompt")
    if (not isinstance(prompt, str) or not prompt.strip() or prompt_origin(prompt) != "user"
            or not embeddings_ready()):
        return None
    run = episodes.reader(db)
    if not (run(tasks.ANY_TASK)[0]["any"] or can_match(run)):
        return None
    vector = embed(prompt)
    if vector is None:
        return None
    try:
        hint = similar_tasks(db, payload, vector)
    except Exception as exc:  # the learnings do not wait on it
        print(f"[recall] similar tasks skipped: {exc!r}", file=sys.stderr)
        hint = None
    return "\n\n".join(filter(None, [hint, prompt_learnings(db, payload, vector)])) or None


def note_attendance(db, payload: dict) -> None:
    """Whether a person can be at this session, on the prompt's event:
    publishing a task's instructions asks for it."""
    prompt = payload.get("prompt")
    present = presence.attended() if isinstance(prompt, str) else None
    if present is not None:
        event_id = append_event(db, str(payload.get("session_id") or ""), "UserPromptSubmit",
                                build_event_props(payload))
        db.execute_write(lambda tx: tx.run(presence.ATTENDED, event_id=event_id,
                                           attended=present).consume())


def failure_pitfalls(db, payload: dict) -> str | None:
    """The project's pitfalls beside a failed tool call.

    Skips the failures the learning job leaves out (timeouts, rate limits,
    aborted calls), which no stored pitfall should describe.
    """
    error = str(payload.get("tool_error") or payload.get("error") or "")
    if learnings.transient({"tool_error": error, "is_interrupt": payload.get("is_interrupt")}):
        return None
    name = str(payload.get("tool_name") or "")
    tool_input = learnings._input_text({"tool_input": payload.get("tool_input")})
    session_id = str(payload.get("session_id") or "")
    event_id = append_event(db, session_id, "PostToolUseFailure", build_event_props(payload))
    run = episodes.reader(db)
    state = episodes.session_state(run, session_id)
    if not state or not state["project"] or not can_match(run, "pitfall"):
        return None
    vector = embed(f"{error}\n{tool_input}"[:4000])
    if vector is None:
        return None
    tool = learnings.parse_tool(name)
    rows = serving.failure_pitfalls(run, vector, state["project"], session_id,
                                    tool["server"], tool["name"])
    if not rows:
        return None
    block = serving.render_block(
        f"The call to {name} failed. Stored pitfalls that match the error, "
        f"from {state['project']}:", rows)
    db.execute_write(serving.record_delivery, event_id, block, "failure",
                     serving.learning_ids(rows))
    return block


def written_names(db, payload: dict) -> str | None:
    """Learnings about the records that a file names, beside the call that
    wrote it. An agent searches for its task and seldom for each customer
    in the result, and by now the result says which customers it has."""
    if str(payload.get("tool_name") or "") not in WRITE_TOOLS or payload.get("agent_id"):
        return None
    given = payload.get("tool_input") or {}
    text = "\n".join(str(value) for value in (
        given.get("content"), given.get("new_string"),
        *(edit.get("new_string") for edit in given.get("edits") or [] if isinstance(edit, dict)),
    ) if value)
    session_id = str(payload.get("session_id") or "")
    run = episodes.reader(db)
    state = episodes.session_state(run, session_id) if text else None
    if not state or not state["project"] or not state.get("user"):
        return None
    rows = serving.named_in(run, text, state["project"], state["user"], session_id)
    if not rows:
        return None
    block = serving.render_block(
        "The file you just wrote names records that these stored learnings are about. "
        "You have not received them in this session. Check the file against them:", rows)
    event_id = append_event(db, session_id, "PostToolUse", build_event_props(payload))
    db.execute_write(serving.record_delivery, event_id, block, "written",
                     serving.learning_ids(rows))
    return block


def response_text(response) -> str:
    """The text a tool returned, whatever envelope the harness wraps it in."""
    if response is None:
        return ""
    if isinstance(response, str):
        return response
    texts: list[str] = []

    def walk(value) -> None:
        if isinstance(value, dict):
            if isinstance(value.get("text"), str):
                texts.append(value["text"])
            else:
                for item in value.values():
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(response)
    return "\n".join(texts) if texts else json.dumps(response, default=str)


def tool_delivery(db, payload: dict) -> None:
    """Record what a memory tool returned: ``search_episodic``,
    ``expand_episodic``, ``search_learnings``, or ``expand_learning``.

    Every memory the response names is linked to its ``PostToolUse`` event.
    A subagent's call is recorded the same way; its event carries the
    ``agent_id``.
    """
    match = MEMORY_TOOL.search(str(payload.get("tool_name") or ""))
    if not match:
        return None
    channel = match.group(1)
    text = response_text(payload.get("tool_response"))
    if not text.strip():
        return None
    session_id = str(payload.get("session_id") or "")
    event_id = append_event(db, session_id, "PostToolUse", build_event_props(payload))
    run = episodes.reader(db)
    refs = episodes.resolve_display_ids(run, episodes.display_ids(text))
    learned = serving.resolve_display_ids(run, serving.display_ids(text))

    def record(tx) -> None:
        episodes.record_delivery(tx, event_id, text, channel, list(refs.values()))
        if learned:
            serving.record_delivery(tx, event_id, None, channel, learned)

    db.execute_write(record)
    return None


# ``notify.py`` stays a hook of its own although it costs a second Python: the
# harness shows only a preview of hook output over 10,000 characters, and the
# instructions with the answers of earlier runs could pass that together.
# What runs at each event, in this order. What a prompt's words name comes
# before what matches its meaning, which waits for an embedding.
STEPS = {
    "SessionStart": (recap,),
    "PostToolUse": (tool_delivery, written_names),
    "UserPromptSubmit": (prompt_task, note_attendance, by_meaning),
    "PostToolUseFailure": (failure_pitfalls,),
}


def run_steps(db, steps, payload: dict, blocks: list[str]) -> None:
    """Add what each step returns to ``blocks``. A step that fails costs its
    own block only."""
    for step in steps:
        try:
            block = step(db, payload)
        except Exception as exc:  # the session never waits on a broken store
            print(f"[recall] error: {exc!r}", file=sys.stderr)
        else:
            if block:
                blocks.append(block)


def connect_and_run(steps, payload: dict, blocks: list[str]) -> None:
    try:
        with graph_driver() as driver:
            with driver.session(database=neo4j_config()[3]) as db:
                run_steps(db, steps, payload, blocks)
    except Exception as exc:
        print(f"[recall] error: {exc!r}", file=sys.stderr)


def finished(seconds: float, fn, *args) -> bool:
    """Whether ``fn`` ended within ``seconds``. If not, it still runs."""
    worker = threading.Thread(target=fn, args=args, daemon=True)
    worker.start()
    worker.join(max(0.0, seconds))
    return not worker.is_alive()


def record_cut(payload: dict, delivered: int) -> None:
    """One line in ``logs/recall.log``, so that hooks which ran out of time
    can be counted. A file, because the store may be what is slow."""
    with log_file("recall.log") as file:
        file.write(f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} cut short "
                   f"event={payload['hook_event_name']} session={payload['session_id']} "
                   f"blocks={delivered}\n".encode())


def _abandon() -> None:
    """Exit now: a thread still waits on the store, and closing the driver
    under it could wait too."""
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


def main() -> int:
    try:
        # A headless helper call spawned by hooks/llm.py is not a session.
        if in_llm_subprocess():
            return 0
        load_env()
        payload = read_payload()
        event = str(payload.get("hook_event_name") or "")
        steps = STEPS.get(event)
        session_id = str(payload.get("session_id") or "")
        if not steps or not session_id or session_id == "unknown":
            return 0
        ready: list[str] = []
        in_time = finished(STARTED + BUDGET - time.monotonic(),
                           connect_and_run, steps, payload, ready)
        blocks = list(ready)
        if blocks:
            print(
                json.dumps(
                    {
                        "hookSpecificOutput": {
                            "hookEventName": event,
                            "additionalContext": "\n\n".join(blocks),
                        }
                    }
                ),
                flush=True,
            )
        if not in_time:
            record_cut(payload, len(blocks))
            _abandon()
    except Exception as exc:  # hook must never crash the session
        print(f"[recall] error: {exc!r}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
