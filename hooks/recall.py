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
  because it lands beside the standing instructions from another hook and
  must stand alone.
- ``UserPromptSubmit``, for a typed prompt or a scheduled task's stored
  prompt: the instructions of the task the prompt names, when the project
  has one, and what people said about that task in earlier sessions.
- ``UserPromptSubmit``, for a prompt a person typed: up to three learnings
  whose statement, or whose task pattern's requests, is close to the
  prompt, skipping any the main agent already received.
- ``PostToolUseFailure``: up to two of the project's pitfalls close to the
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

Each entry point works within a time budget and returns nothing when the
store is slow or unavailable: a recap that cannot be built is omitted.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from pathlib import Path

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
    append_event,
    graph_driver,
    in_llm_subprocess,
    load_env,
    neo4j_config,
    prompt_origin,
    read_payload,
    scheduled_task_name,
    user_id,
)
from log_event import build_event_props  # noqa: E402

# Seconds each entry point may take before it gives up and delivers
# nothing. The hook timeouts in hooks.json are only a backstop.
BUDGETS = {"SessionStart": 5.0, "PostToolUse": 5.0, "UserPromptSubmit": 5.0,
           "PostToolUseFailure": 5.0}
# mcp__plugin_unified-agent-memory_memory__search_episodic as a plugin
# server; mcp__memory__search_episodic when the same server is configured
# directly. The delivery channel is the verb: search or expand.
MEMORY_TOOL = re.compile(r"_memory__(search|expand)_(episodic|learnings|learning)$")


def embed(text: str):
    """The embedding of ``text``, or None when embeddings are off or fail."""
    from llm import embed_texts, embeddings_ready

    if not text or not embeddings_ready():
        return None
    try:
        return embed_texts([text])[0]
    except Exception as exc:
        print(f"[recall] embedding failed: {exc!r}", file=sys.stderr)
        return None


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


def prompt_learnings(db, payload: dict) -> str | None:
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
    vector = embed(prompt)
    if vector is None:
        return None
    event_id = append_event(db, session_id, "UserPromptSubmit", build_event_props(payload))
    run = episodes.reader(db)
    state = episodes.session_state(run, session_id)
    if not state or not state["project"]:
        return None
    rows, vias = serving.prompt_learnings(run, vector, state["project"], state["user"],
                                          session_id)
    if not rows:
        return None
    block = serving.render_block(
        f"Stored learnings that match this prompt, from {state['project']}:", rows, vias)
    db.execute_write(serving.record_delivery, event_id, block, "prompt",
                     serving.learning_ids(rows))
    return block


TASK_ORIGINS = ("user", "scheduled-task")


def prompt_task(db, payload: dict) -> str | None:
    """The instructions of the task a prompt names, beside that prompt.

    A typed prompt and a scheduled task's stored prompt both get them:
    the instructions are the method for work that is about to start, and
    a scheduled run needs them most, with no person there to supply them.
    Matching is by name, so it needs no embedding. The block also says
    which cited learnings changed since the version was published, and
    which change to it waits for a person. The event records whether the
    harness says that a person attends the session, which publishing asks.
    """
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or prompt_origin(prompt) not in TASK_ORIGINS:
        return None
    session_id = str(payload.get("session_id") or "")
    event_id = append_event(db, session_id, "UserPromptSubmit", build_event_props(payload))
    run = episodes.reader(db)
    state = episodes.session_state(run, session_id)
    if not state or not state["project"]:
        return None
    present = presence.attended()
    if present is not None:
        db.execute_write(lambda tx: tx.run(presence.ATTENDED, event_id=event_id,
                                           attended=present).consume())
    row = tasks.for_prompt(run, state["project"], prompt, scheduled_task_name(prompt))
    if not row:
        return None
    try:
        notices, proposed, learned = tasks.additions(run, state["project"], row)
    except Exception as exc:  # the instructions go out without what belongs to them
        print(f"[recall] task sources not checked: {exc!r}", file=sys.stderr)
        notices, proposed, learned = [], None, []
    db.execute_write(tasks.record_delivery, event_id, row["key"], learned,
                     proposed["id"] if proposed else None)
    block = tasks.render(row, state["project"], notices, proposed)
    try:
        said = serving.task_learnings(run, state["project"], row["key"], session_id)
    except Exception as exc:
        print(f"[recall] task learnings skipped: {exc!r}", file=sys.stderr)
        said = []
    if not said:
        return block
    db.execute_write(serving.record_delivery, event_id, None, "task",
                     serving.learning_ids(said))
    return block + "\n\n" + serving.render_block(
        "What people said about this task in earlier sessions:", said)


def prompt_context(db, payload: dict) -> str | None:
    """Everything recall places beside a submitted prompt: the
    instructions of the task it names, then the learnings that match it."""
    blocks = [prompt_task(db, payload), prompt_learnings(db, payload)]
    return "\n\n".join(block for block in blocks if block) or None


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
    vector = embed(f"{error}\n{tool_input}"[:4000])
    if vector is None:
        return None
    session_id = str(payload.get("session_id") or "")
    event_id = append_event(db, session_id, "PostToolUseFailure", build_event_props(payload))
    run = episodes.reader(db)
    state = episodes.session_state(run, session_id)
    if not state or not state["project"]:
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


HANDLERS = {
    "SessionStart": recap,
    "PostToolUse": tool_delivery,
    "UserPromptSubmit": prompt_context,
    "PostToolUseFailure": failure_pitfalls,
}


def within(seconds: float, fn, *args):
    """``fn(*args)``, or None when it fails or runs past ``seconds``."""
    result: dict = {}

    def target() -> None:
        try:
            result["value"] = fn(*args)
        except Exception as exc:  # the session never waits on a broken store
            result["error"] = exc

    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        print(f"[recall] over the {seconds:.0f}s budget; delivering nothing",
              file=sys.stderr)
        return None, True
    if "error" in result:
        print(f"[recall] error: {result['error']!r}", file=sys.stderr)
    return result.get("value"), False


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
        handler = HANDLERS.get(event)
        session_id = str(payload.get("session_id") or "")
        if handler is None or not session_id or session_id == "unknown":
            return 0
        driver = graph_driver()
        db = driver.session(database=neo4j_config()[3])
        block, hung = within(BUDGETS[event], handler, db, payload)
        if hung:
            _abandon()
        if block:
            print(
                json.dumps(
                    {
                        "hookSpecificOutput": {
                            "hookEventName": event,
                            "additionalContext": block,
                        }
                    }
                ),
                flush=True,
            )
        db.close()
        driver.close()
    except Exception as exc:  # hook must never crash the session
        print(f"[recall] error: {exc!r}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
