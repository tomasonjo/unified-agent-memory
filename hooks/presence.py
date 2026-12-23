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
  (``typed_refusal``): the harness does not call the session unattended,
  the words are not the first prompt of a scheduled session, and no tool
  call of an agent set them up as a prompt.

``person_prompt`` is the whole of the first two for a caller that needs
only the event to rest on.

What this does not stop: a process that holds the database's credentials
can write any node without asking.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

CALL = """
MATCH (e:SessionEvent {event_name: 'PreToolUse', tool_use_id: $tool_use_id})
WHERE e.user_id = $user AND e.tool_name ENDS WITH $tool
OPTIONAL MATCH (s:Session {session_id: e.session_id})
RETURN e.event_id AS event_id, e.session_id AS session_id, e.agent_id AS agent_id,
       e.prompt_id AS prompt_id, coalesce(s.scheduled, false) AS scheduled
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
RETURN coalesce(e.tool_input, '') + ' ' +
       reduce(t = '', line IN coalesce(e.session_crons, []) | t + line + ' ') AS text
ORDER BY e.timestamp DESC LIMIT 1000
"""
CRON_DAYS = 14

_LEAD = r"\s*(?:(?:yes|ok|okay|please|agreed|sure|go ahead)\b[\s,.!:]*(?:and\s+)?)*"


# "Publish draft-4, but drop the second change" approves another text, and
# "publish draft-4 if Sam agrees" another moment.
_CONDITION = re.compile(r"\b(but|except|without|unless|instead|drop|remove|wait|not|don.?t|"
                        r"minus|later)\b", re.I)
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
                     r"(?![\w-])(?!\W*\?)", prompt or "", re.I)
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
    words = re.findall(r"[a-z0-9]+", sentence.lower())
    # After a dash it is the publishing script's own option, and after a
    # backtick a text that tells the person what to answer. The spacing may
    # differ, as it may in what ``approval`` accepts.
    prompted = re.compile(r"(?<![-`\w])" + r"[^a-z0-9]{1,8}".join(words) + r"(?!\w)")
    for row in run(SET_UP_BY_AN_AGENT, user=user, days=CRON_DAYS, at=who.prompt["at"],
                   tools=_PROMPTING_TOOL, verb=words[0]):
        # The input is stored as JSON, where a new line reads as "\\n".
        if prompted.search(re.sub(r"\\[ntr]", " ", row["text"].lower())):
            return "An agent's tool call set up a prompt with these words."
    return None


ATTENDED = "MATCH (e:SessionEvent {event_id: $event_id}) SET e.attended = $attended"


def attended() -> bool | None:
    """Whether the harness says that a person attends this session, from a
    hook's environment. A headless run has ``CLAUDE_CODE_SESSION_ATTENDED=0``
    there (seen in Claude Code 2.1.334; not documented). An MCP server
    inherits the value of whatever started the run, so only a hook knows."""
    value = (os.getenv("CLAUDE_CODE_SESSION_ATTENDED") or "").strip()
    return value == "1" if value in ("0", "1") else None
