"""One repetition: one flow, five weeks, with one kind of memory. It runs the sessions, keeps
the project's files alike in every setup, and writes down what happened."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import claude
import flows
import memory
import people

SCHEDULED = """<scheduled-task name="{name}">
This is an automated run of a scheduled task. The user is not present to answer questions. For implementation details, execute autonomously without asking clarifying questions — make reasonable choices and note them in your output. "write" actions (e.g. MCP tools that send, post, create, update, or delete), only take them if the task file asks for that specific action. When in doubt, producing a report of what you found is the correct output.

Today is {date}.

{body}
</scheduled-task>"""


class Repetition:
    """What a flow works with. ``agent`` takes the place of Claude Code in the self-test."""

    def __init__(self, flow, setup: str, number: int, folder: Path, key: dict, *, model="sonnet", agent=None,
                 database=None, plugin=None):
        self.flow, self.setup, self.number, self.folder = flow, setup, number, folder
        self.model, self.agent = model, agent
        self.project = folder / "renewal-analysis"
        self.place = ""            # the folder in the project in which the sessions start
        self.product = flow.product
        self.week, self.date, self.run_name = 0, "", ""
        self.corrected = False     # the person has replied to the latest run
        self.taught: dict[str, int] = {}     # item -> the number of the session in which a person said it first
        self.sessions, self.checks, self.events = [], [], []
        self.judging = 0.0         # what the scripted people's own model calls cost
        self.project.mkdir(parents=True)
        flow.start(self, key)
        self.memory = memory.SETUPS[setup](self, database, plugin)

    def play(self) -> dict:
        with self.memory:
            self.flow.play(self)
            holds = self.memory.holds()
        return {"sessions": self.sessions, "checks": self.checks, "events": self.events, "memory": holds,
                "judging_cost": round(self.judging, 4)}

    def new_week(self, date: str) -> None:
        """Delivered results leave the project, so only memory can carry something over."""
        self.week, self.date = self.week + 1, date
        for folder in self.flow.result_folders():
            for path in (self.project / folder).glob("*"):
                archive = self.folder / "archive" / folder
                archive.mkdir(parents=True, exist_ok=True)
                path.rename(archive / path.name)

    def scheduled_run(self, task: tuple | None = None, person: str = "", request: str = "") -> None:
        """The week's automated run, and the reaction of its reader."""
        name, title, instructions = task or (self.flow.task_name, self.flow.task_title, self.flow.task)
        request = request or self.flow.request_line(self.date)
        self.run_name = f"week {self.week}" + (f", {name}" if self.flow.tasks else "")
        self.product = title if task else self.flow.product
        self.corrected = False
        body = self.memory.scheduled(request, instructions)
        run = self.session("scheduled", person or self.flow.reader, SCHEDULED.format(name=name, date=self.date, body=body))
        self.flow.react(self, run)

    def session(self, kind: str, person: str, prompt: str, items=(), resume=None, corrects=False) -> dict:
        """One session, or one more turn of the session ``resume``. ``kind``: scheduled, reply,
        announcement, question or other. ``items``: what the person states in it."""
        if not resume:
            self.prepare()
        for item in items:
            self.taught.setdefault(item, len(self.sessions) + 1)
        call = {"week": self.week, "date": self.date, "kind": kind, "person": person, "items": list(items),
                "said": self.date if kind == "scheduled" else prompt}
        if self.agent:
            call.update(session="", reply=self.agent(self, kind, prompt, corrects), cost=0)
        else:
            call.update(self.claude(call, prompt, resume))
        call.update(words_written=people.words(prompt) if kind == "reply" else 0, words_read=people.words(call["reply"]))
        self.sessions.append(call)
        if corrects:
            self.corrected = True
            failed = [c.name for c in self.flow.checks(self, self.flow.read_output(self)) if not c.ok]
            if failed:
                self.event("still wrong", run=self.run_name, checks=failed)
        self.save()
        return call

    def prepare(self) -> None:
        for folder in self.flow.result_folders():
            (self.project / folder).mkdir(parents=True, exist_ok=True)
        self.flow.before_session(self)
        (self.project / "CLAUDE.md").write_text(self.flow.project_notes + self.memory.project_notes)

    def claude(self, call: dict, prompt: str, resume: str | None) -> dict:
        person, scheduled = call["person"], call["kind"] == "scheduled"
        calls = self.folder / f"background-{len(self.sessions) + 1}.jsonl"
        name, role = flows.PEOPLE[person]
        settings = self.memory.environment(person, scheduled)
        if scheduled:       # as the desktop app marks the sessions that it starts for a schedule
            settings["CLAUDE_CODE_HOST_SCHEDULED_RUN"] = "1"
        cwd = self.project / self.place
        out = claude.session(
            prompt, cwd=cwd, project=self.project, model=self.model, resume=resume, plugin=self.memory.plugin,
            speaker=f"Today is {self.date}. This is the computer of {name} ({flows.email(person)}), {role}.",
            env=claude.environment(calls, **sales_settings(), **settings))
        self.memory.wait()
        transcript = claude.transcripts(cwd) / f"{out['session_id']}.jsonl"
        facts = claude.read_transcript(transcript, self.project, prompt, bool(resume))
        shutil.copy(transcript, self.folder)
        return {"session": out["session_id"], "reply": out.get("result") or "", "cost": out.get("total_cost_usd") or 0,
                "tokens": claude.tokens(out.get("usage")), "ms": out.get("duration_ms"),
                "models": list(out.get("modelUsage") or {}), **facts, "background": background(calls),
                "received": self.memory.received(out["session_id"])}

    def record(self, checks) -> list[str]:
        """Writes down the checks of a result. Returns what the person speaks about: the items
        of the failed ones, and of a finding that they see for the first time."""
        speak = []
        for c in checks:
            taught = self.taught.get(c.item, len(self.sessions)) < len(self.sessions)
            facts = {"week": self.week, "run": self.run_name, "name": c.name, "ok": bool(c.ok), "item": c.item,
                     "taught": taught}
            if not c.ok:
                facts.update(stale=bool(c.stale), harm=bool(c.harm), got=c.got, want=c.want)
            self.checks.append({k: v for k, v in facts.items() if v not in (None, False) or k == "ok"})
            about = c.item if c.say is None else c.say
            if about and (not c.ok or c.always) and about not in speak:
                speak.append(about)
        return speak

    def event(self, kind: str, **facts) -> None:
        self.events.append({"week": self.week, "event": kind, **facts})

    def end_week(self) -> None:
        self.memory.end_week()
        self.save()

    def save(self) -> None:
        """What happened so far, to look at while the repetition runs."""
        facts = {"sessions": self.sessions, "checks": self.checks, "events": self.events}
        (self.folder / "so-far.json").write_text(json.dumps(facts, indent=1, ensure_ascii=False, default=str))


def sales_settings() -> dict:
    import sales
    return {f"SALES_{k.upper()}": v for k, v in sales.connection().items()}


def background(calls: Path) -> dict:
    """The plugin's own model calls after a session: how many, how many failed, their models, tokens, cost."""
    rows = [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []
    return {"calls": len(rows), "failed": sum(row["failed"] for row in rows),
            "models": sorted({model for row in rows for model in row.get("models", [])}),
            "tokens": sum(claude.tokens(row.get("usage")) for row in rows),
            "cost": round(sum(row.get("cost") or 0 for row in rows), 5)} if rows else {}
