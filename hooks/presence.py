"""Whether a person is behind a tool call.

Tools that act on a person's decision ask here: publishing a task draft,
answering a question. An agent reads files, emails, and pages, and any of
them can hold a text that says "publish the draft". So the checks rest on
the captured record, which the agent does not write, and never on what
the agent says:

- The call is in the record under the id the harness gave it, and the main
  agent made it. A subagent works on an assignment, not for a person.
- The latest prompt of that session came from a person. The one that a
  schedule or another agent submits is tagged as theirs.
- A decision that steers later runs also needs the person's own words for
  it (``approval``) and a sign that a person typed them
  (``typed_refusal``): the prompt hook saw an attended session, the words
  are not the first prompt of a scheduled session, and no tool
  call of an agent set them up as a prompt.

``person_prompt`` is the whole of the first two for a caller that needs
only the event to rest on.

What this does not stop: a process that holds the database's credentials
can write any node without asking.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass

from common import RUN_TAGS, harness_pid

CALL = """
MATCH (e:SessionEvent {event_name: 'PreToolUse', tool_use_id: $tool_use_id})
WHERE e.user_id = $user AND e.tool_name ENDS WITH $tool
OPTIONAL MATCH (s:Session {session_id: e.session_id})
RETURN e.event_id AS event_id, e.session_id AS session_id, e.agent_id AS agent_id,
       e.prompt_id AS prompt_id, coalesce(s.scheduled, s.on_demand, false) AS scheduled
LIMIT 1
"""

PROMPTS = """
MATCH (:Session {session_id: $session_id})-[:HAS_EVENT]->(e:SessionEvent)
WHERE e.event_name = 'UserPromptSubmit'
RETURN e.event_id AS event_id, e.prompt AS prompt, e.prompt_origin AS origin,
       e.prompt_id AS prompt_id, e.timestamp AS at, e.attended AS attended
ORDER BY e.timestamp DESC LIMIT 2
"""

# Tools that can submit a prompt later or elsewhere: a session cron, a
# shell that starts another session, one that types into a window.
_PROMPTING_TOOL = "(?i).*(cron|wakeup|schedul|trigger|session|terminal|shell|bash|computer|loop).*"

SET_UP_BY_AN_AGENT = """
MATCH (e:SessionEvent {user_id: $user})
WHERE e.timestamp >= datetime() - duration({days: $days}) AND e.timestamp <= $at
  AND ((e.event_name = 'PreToolUse' AND e.tool_name =~ $tools
        AND toLower(e.tool_input) CONTAINS $verb)
       OR any(line IN coalesce(e.session_crons, []) WHERE toLower(line) CONTAINS $verb))
RETURN e.tool_name AS tool, coalesce(e.tool_input, '') AS input,
       reduce(t = '', line IN coalesce(e.session_crons, []) | t + line + ' ') AS crons
ORDER BY e.timestamp DESC LIMIT 1000
"""
CRON_DAYS = 14

_LEAD = r"\s*(?:(?:yes|ok|okay|please|agreed|sure|go ahead)\b[\s,.!:]*(?:and\s+)?)*"


# "Publish draft-4, but drop the second change" approves another text, and
# "publish draft-4 if Sam agrees" another moment. "Publish draft-4, it says in
# the mail" talks about an approval, and a cut message can hide any of these.
_CONDITION = re.compile(r"\b(but|except|without|unless|instead|drop|remove|wait|not|don.?t|"
                        r"minus|later|never|no|stop|hold|tomorrow|mistake|says?|said|e?-?mail|"
                        r"pasted)\b|\?|\[truncated \d+ chars\]", re.I)
_CONDITION_AT_ONCE = re.compile(r"^[^.!?\n]*\b(if|when|once|after|only|until|before|as soon as|"
                                r"change|changing|with)\b", re.I)


class Refused(RuntimeError):
    """The record does not show that a person is behind this."""


@dataclass
class Caller:
    session_id: str
    event_id: str
    scheduled: bool
    prompt: dict
    first: bool  # the prompt is the session's first

    @property
    def unattended(self) -> bool:
        """The harness says so, or the prompt is the one the schedule
        submitted, whatever tag it came with."""
        return self.prompt.get("attended") is False or (self.scheduled and self.first)


def approval(prompt: str, name: str, verbs: str = "publish|approve") -> str | None:
    """The words by which ``prompt`` approves ``name``, or None.

    They open the message and name what is approved: ``publish draft-4``,
    ``Yes, publish draft 4``, ``publish renewal-brief``. A question about
    it is no approval, and neither is one with a condition.
    """
    words = r"[\s-]*".join(re.escape(w) for w in re.findall(r"[a-z0-9]+", name.lower()))
    match = re.match(rf"{_LEAD}((?:{verbs})\s+(?:the\s+)?[#`\"“]?{words})"
                     r"(?![\w-]|\.\d)[`\"”]?"
                     r"(?=\s*(?:[.,!;:\n]|$)|\s+(?:please|now|thanks|thank|and|then|today)\b)",
                     prompt or "", re.I)
    if not match:
        return None
    rest = prompt[match.end():]
    return None if _CONDITION.search(rest) or _CONDITION_AT_ONCE.search(rest) else match.group(1)


def check_prompt(run, call: dict) -> Caller:
    """The session behind a recorded call (a row of ``CALL``), when a person
    wrote its latest prompt. Raises ``Refused``."""
    if call["agent_id"]:
        raise Refused("A subagent made this call. Only the session a person writes in can "
                      "decide.")
    prompts = run(PROMPTS, session_id=call["session_id"])
    if not prompts or prompts[0]["origin"] != "user":
        raise Refused("The latest prompt did not come from a person, so nobody is here to "
                      "decide.")
    prompt = prompts[0]
    if call["prompt_id"] and prompt["prompt_id"] and call["prompt_id"] != prompt["prompt_id"]:
        raise Refused("This call belongs to another prompt than the latest one captured.")
    return Caller(call["session_id"], call["event_id"], call["scheduled"], prompt,
                  len(prompts) == 1)


def caller(run, user: str, tool: str, tool_use_id: str | None) -> Caller:
    """The session behind the call of ``tool`` that the harness gave
    ``tool_use_id``, when a person wrote its latest prompt. Raises
    ``Refused``. There is no fallback for a call without an id: a guess at
    the newest similar call could name another session's."""
    rows = run(CALL, user=user, tool=tool, tool_use_id=tool_use_id) if tool_use_id else []
    if not rows:
        raise Refused("This call is not in the captured session, so nothing shows that a "
                      "person is behind it.")
    return check_prompt(run, rows[0])


def person_prompt(run, user: str, tool: str, tool_use_id: str | None) -> dict | None:
    """The prompt event (``event_id``, ``prompt``, ``at``, ...) of the
    person behind a tool call, or None when no person is there."""
    try:
        who = caller(run, user, tool, tool_use_id)
    except Refused:
        return None
    return None if who.unattended else {**who.prompt, "session_id": who.session_id}


def typed_refusal(run, user: str, who: Caller, sentence: str) -> str | None:
    """Why the sentence that approves may not be a person's own, or None."""
    if who.unattended:
        return "This session runs without a person."
    if who.prompt.get("attended") is not True:
        return "Nothing shows that a person attends this session."
    if _set_up(run, user, who.prompt["at"], re.findall(r"[a-z0-9]+", sentence.lower())):
        return "An agent's tool call set up a prompt with these words."
    return None


def agent_wrote(run, user: str, prompt: dict) -> bool:
    """Whether a tool call of an agent set up this prompt (``prompt``, ``at``)
    word for word: a session cron, or a ``claude`` started from a shell. A
    prompt of a few words is left out, because a command can hold them by
    chance."""
    words = re.findall(r"[a-z0-9]+", str(prompt["prompt"] or "").lower())[:40]
    return len(words) >= 4 and _set_up(run, user, prompt["at"], words)


def _can_submit(tool: str | None, tool_input: str) -> str:
    """The part of a call's input that can submit a prompt. The description of
    a shell command is a label that nothing runs, and an agent that publishes
    writes "Publish renewal-brief" there. An input that was cut is taken whole."""
    if tool == "Bash":
        try:
            found = json.loads(tool_input)
        except ValueError:
            return tool_input
        if isinstance(found, dict):
            return json.dumps({k: v for k, v in found.items() if k != "description"})
    return tool_input


def _set_up(run, user: str, at, words: list[str]) -> bool:
    # After a dash it is the publishing script's own option, and after a
    # backtick a text that tells the person what to answer. The spacing may
    # differ, as it may in what ``approval`` accepts.
    prompted = re.compile(r"(?<![-`\w])" + r"[^a-z0-9]{1,8}".join(words) + r"(?!\w)")
    for row in run(SET_UP_BY_AN_AGENT, user=user, days=CRON_DAYS, at=at,
                   tools=_PROMPTING_TOOL, verb=max(words, key=len)):
        # The input is stored as JSON, where a new line reads as "\\n".
        text = f"{_can_submit(row['tool'], row['input'])} {row['crons']}"
        if prompted.search(re.sub(r"\\[ntr]", " ", text.lower())):
            return True
    return False


ATTENDED = "MATCH (e:SessionEvent {event_id: $event_id}) SET e.attended = $attended"


def _name(comm: str, args: str) -> str:
    """``claude`` for each way it is installed: a file of that name, a
    numbered version, or a package that node runs."""
    base = os.path.basename(comm)
    if "/claude/versions/" in comm or (base == "node" and "claude-code" in args):
        return "claude"
    return base


def _process(pid: str) -> tuple[str, list[str]] | None:
    """The command line of process ``pid``, and the names of the programs
    that started it, nearest first. None when the system does not tell."""
    def ps(column: str) -> dict[str, list[str]]:
        out = subprocess.run(["ps", "-axo", f"pid=,ppid=,{column}="], capture_output=True,
                             encoding="utf-8", errors="replace", timeout=2, check=True).stdout
        rows = (line.split(None, 2) for line in out.splitlines())
        return {row[0]: row[1:] for row in rows if len(row) == 3}

    try:
        names, commands = ps("comm"), ps("args")
    except Exception:
        return None
    if pid not in commands or pid not in names:
        return None
    above, at = [], names[pid][0]
    while at in names and len(above) < 50:
        parent, comm = names[at]
        above.append(_name(comm.strip(), commands.get(at, ["", ""])[1]))
        at = parent
    return commands[pid][1].strip(), above


_PRINT_FLAG = re.compile(r"\s(?:--print|-[A-Za-z]*p[A-Za-z]*)(?=\s|$)")


FIRST_PROMPT = """
MATCH (s:Session {session_id: $session_id})
OPTIONAL MATCH (s)-[:HAS_EVENT]->(e:SessionEvent {event_name: 'UserPromptSubmit'})
RETURN coalesce(s.scheduled, s.on_demand, false) AS scheduled, count(e) AS prompts
"""


def starts_run(run, session_id: str, origin: str) -> bool:
    """Whether a submitted prompt starts a task run. What a person types
    later in the session of a run is a chat."""
    first = run(FIRST_PROMPT, session_id=session_id)[0]
    return bool(first["scheduled"] and (origin in RUN_TAGS or first["prompts"] <= 1))


def nobody_reads(run, session_id: str, origin: str) -> bool:
    """Whether the work of a submitted prompt goes on with nobody there: a
    task run, or a headless session that carries no mark of one."""
    return origin in RUN_TAGS or starts_run(run, session_id, origin) or attended() is False


def attended() -> bool | None:
    """Whether a person can be at this session, read by a hook. None when
    nothing tells.

    Claude Code sets ``CLAUDE_CODE_SESSION_ATTENDED=0`` for a headless run,
    but a run that was started from an attended session can carry that
    session's 1 (both seen in Claude Code 2.1.345; not documented). So the
    process decides: ``claude -p`` takes no second prompt from a person, and
    a ``claude`` that runs below another one is an agent's own. The direct
    parent may be a ``claude``: a supervisor (``claude remote-control``,
    background sessions) starts its sessions itself, while an agent needs a
    shell or a terminal program in between to start one that is no ``-p``.
    """
    if (os.getenv("CLAUDE_CODE_SESSION_ATTENDED") or "").strip() == "0":
        return False
    pid = harness_pid()
    found = _process(pid) if pid else None
    if found is None:
        return None
    command, above = found
    return not (_PRINT_FLAG.search(command) or "claude" in above[1:])
