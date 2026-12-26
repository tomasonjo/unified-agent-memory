"""The four setups: no memory, a notes file, the plugin's memory graph, and the graph without
a person who decides on drafts. Everything else about a repetition is the same in all of them."""
from __future__ import annotations

import collections
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import claude
import databases
import flows
import people

PROJECT = "renewal-analysis"
STORES = Path(__file__).parent / "stores"


class Nothing:
    """Nothing carries over from one session to the next."""
    project_notes = ""      # what the project's CLAUDE.md says about memory
    plugin = None

    def __init__(self, rep, database=None, plugin=None):
        self.rep = rep

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def scheduled(self, request: str, instructions: str) -> str:
        """What the scheduled prompt holds: the request and the task's instructions."""
        return request + "\n\n" + instructions

    def environment(self, person: str, scheduled: bool) -> dict:
        return {}

    def wait(self) -> None:
        """Until the setup's background work after a session has ended."""

    def received(self, session: str) -> list[str]:
        """Which stored learnings the session was given."""
        return []

    def mail(self, person: str) -> dict | None:
        """The mail that a scheduled run sent. None: this setup sends none, and the reader
        reads the run's own message."""

    def end_week(self) -> None:
        pass

    def holds(self):
        """What memory holds at the end, for the record."""


NOTES = """
## Project notes

{what} Nothing else carries over: every session, scheduled or not, starts without the
earlier ones.

- {read} What a person decided there holds until a person changes it. Do not
  ask for it again.
- Before you finish, update {file} when this session showed something a later session needs: a correction, a definition, a
  decision, how a person likes results, or what fails and what works instead. Leave out the results of this request.
- Write each entry as one line that a colleague could act on: what holds, for which cases, who said it, and the date.
  Say until when, if it is temporary. What a person asks for one time only is not a rule.
- When something changes, replace the old line. Keep the old rule with its dates only if questions about the past
  still need it. Keep {size}
"""
ONE_FILE = NOTES.format(
    what="`NOTES.md` is this project's memory.", read="Read it before any work, and apply what it says.",
    file="it", size="the file under 60 lines.")
FOLDER = NOTES.format(
    what="`NOTES.md` and the files in `notes/` are this project's memory. `NOTES.md` holds the rules for all work and an "
         "index; the rest stands in `notes/`.",
    read="Read `NOTES.md` before any work, then the files of your task and of the people it is for. Search "
         "`notes/customers.md` for every customer in\n  your result. Apply what you find.",
    file="the file it belongs to", size="`NOTES.md` under 60 lines. One line per statement\n  in the other files, "
                                        "`notes/customers.md` sorted by customer.")
TEAMS = """- The file stands in the root of the project. Every folder and every person shares it: write down what the other teams
  need as well.
"""


class Notes(Nothing):
    """A file that the agent keeps. For the large flows, a folder that starts with the same
    200 statements as the graph, sorted as a careful colleague would."""

    def __init__(self, rep, database=None, plugin=None):
        super().__init__(rep)
        self.project_notes = FOLDER if rep.flow.store else ONE_FILE + (TEAMS if rep.flow.tasks else "")
        for path, text in (notes_folder(rep.flow.store) if rep.flow.store else {"NOTES.md": "# Notes\n"}).items():
            (rep.project / path).parent.mkdir(parents=True, exist_ok=True)
            (rep.project / path).write_text(text)

    def holds(self) -> dict[str, str]:
        files = [self.rep.project / "NOTES.md", *sorted((self.rep.project / "notes").rglob("*.md"))]
        given = notes_folder(self.rep.flow.store) if self.rep.flow.store else {}
        held = {str(f.relative_to(self.rep.project)): f.read_text() for f in files if f.exists()}
        return {path: text for path, text in held.items() if text != given.get(path)}     # what changed


def notes_folder(store: str) -> dict[str, str]:
    """The statements that hold when the first week starts, as files."""
    given = json.loads((STORES / f"{store}.statements.json").read_text())
    places = collections.defaultdict(list)
    for s in given["statements"]:
        if not s["replaced_by"]:
            places[s["place"]].append(f"{s['text']} ({given['people'][s['by']]}, {s['date']})")

    def listed(lines):
        return "\n".join("- " + line for line in lines) + "\n"

    files, index = {}, []
    for place in sorted(p for p in places if p.startswith("task:")):
        title, path = given["tasks"][place[5:]], f"notes/tasks/{place[5:]}.md"
        files[path] = f"# {title[0].upper() + title[1:]}\n" + listed(places[place])
        index.append(f"`{path}`: the {title}")
    for place in sorted(p for p in places if p.startswith("person:")):
        name = given["people"][place[7:]]
        path = f"notes/people/{re.sub('[^a-z]+', '-', name.lower())}.md"
        files[path] = f"# {name}: what holds for this person's own work\n" + listed(places[place])
        index.append(f"`{path}`: how {name} wants things")
    files["notes/tools.md"] = "# Tools and exports\n" + listed(places["tools"])
    customers = [f"{place[9:]}: {line}" for place in sorted(p for p in places if p.startswith("customer:"))
                 for line in places[place]]
    files["notes/customers.md"] = "# Customers, sorted by name\n" + listed(customers)
    index += ["`notes/tools.md`: what the exports and tools get wrong",
              "`notes/customers.md`: one line per statement about a customer, sorted by name. Search it by name."]
    files["NOTES.md"] = f"# Notes\n\n## For all work\n{listed(places['all'])}\n## Index\n{listed(index)}"
    return files


# The line with which the plugin's own example task starts (plugins/renewal-analysis/tasks).
SEARCH = "Before you start, call `search_learnings` for this task and for the names in it, and apply what comes back.\n\n"


class Graph(Nothing):
    """The plugin, with a database of its own, its mail in a mailbox on this machine, a
    maintenance pass after each week, and a person who decides on the drafts it leaves."""
    drafts = True

    def __init__(self, rep, database, plugin):
        super().__init__(rep)
        self.database, self.plugin, self.unread = database, plugin, 0

    def __enter__(self):
        import common
        sys.path.insert(0, str(Path(__file__).parents[1] / "tests"))
        from smtp_server import MailServer

        folder = self.rep.folder
        self.mailbox = MailServer(folder / "mail")
        self.settings = {
            **{k: v for k, v in os.environ.items() if k.startswith("NEO4J_")},
            "NEO4J_DATABASE": self.database, "UAM_PROJECT_ID": PROJECT,
            "UAM_ENV_FILE": str(folder / "memory.env"), "UAM_DATA_DIR": str(folder / "memory"),
            "UAM_MAIL_HOST": "127.0.0.1", "UAM_MAIL_PORT": str(self.mailbox.port), "UAM_MAIL_USER": "",
            "UAM_MAIL_PASSWORD": "", "UAM_MAIL_FROM": "agent@example.test"}
        # The embedding model is large, so all repetitions share the reader's copy.
        models = common.data_dir() / "models"
        models.mkdir(parents=True, exist_ok=True)
        (folder / "memory.env").touch()
        (folder / "memory").mkdir()
        (folder / "memory/models").symlink_to(models)
        for name in [k for k in os.environ if k.startswith("UAM_")]:
            del os.environ[name]
        os.environ.update(self.settings)       # for the plugin's modules in this process

        self.driver = common.graph_driver(connection_timeout=10, max_retry_time=30)
        databases.empty(self.driver, self.database)
        with self.session() as db:
            databases.prepare_schema(db)
            if self.rep.flow.store:
                databases.load_store(db, STORES / f"{self.rep.flow.store}.graph.json")
            self.publish_tasks(db)
        return self

    def __exit__(self, *_):
        self.wait()
        self.mailbox.close()
        self.driver.close()

    def session(self):
        return self.driver.session(database=self.database)

    def rows(self, cypher: str, **params) -> list[dict]:
        with self.session() as db:
            return db.run(cypher, params).data()

    def publish_tasks(self, db) -> None:
        import tasks
        flow = self.rep.flow
        for name, title, text in flow.tasks or [(flow.task_name, flow.task_title, flow.task)]:
            tasks.publish(db, PROJECT, {"name": name, "title": title, "instructions": SEARCH + text},
                          by=flows.email(flow.reader))

    def scheduled(self, request, instructions):
        return request      # the plugin's hook delivers the instructions that the graph holds

    def environment(self, person, scheduled):
        email = flows.email(person)
        env = {**self.settings, "UAM_USER_ID": email, "UAM_MAIL_TO": email, "BENCHMARK_FOLDER": str(self.rep.folder)}
        return env if scheduled else {**env, "BENCHMARK_PERSON": "1"}

    def wait(self, seconds: int = 900) -> None:
        """The plugin's workers outlive the session that started them. `ps` finds them by our
        folder in their environment."""
        ours, quiet, deadline = f" BENCHMARK_FOLDER={self.rep.folder} ", 0, time.monotonic() + seconds
        while quiet < 3:
            listed = subprocess.run(["ps", "axeww"], capture_output=True, text=True, errors="replace").stdout
            quiet = 0 if any(ours in line + " " for line in listed.splitlines()) else quiet + 1
            if time.monotonic() > deadline:
                raise claude.Unusable("the plugin's background work did not end")
            time.sleep(0.5)

    def received(self, session):
        return [row["id"] for row in self.rows(
            "MATCH (l:Learning)-[:INJECTED_AT]->(:SessionEvent {session_id: $session}) "
            "RETURN DISTINCT l.display_id AS id ORDER BY id", session=session)]

    def mail(self, person):
        new = list(zip(self.mailbox.messages, self.mailbox.bodies()))[self.unread:]
        self.unread += len(new)
        text = "\n".join(f"{message['Subject']}\n{body}" for message, body in new)
        self.rep.event("mail", run=self.rep.run_name, mails=len(new), text=text)
        questions = self.rows("MATCH (q:Question {status: 'open'}) WHERE q.for_user IS NULL OR q.for_user = $email "
                              "RETURN q.display_id AS id, q.text AS text ORDER BY toInteger(substring(id, 1))",
                              email=flows.email(person))
        shown = set(re.findall(r"\bq\d+\b", text))
        return {"words": people.words(text), "questions": [(q["id"], q["text"]) for q in questions if q["id"] in shown]}

    def end_week(self):
        import repetition
        calls = self.rep.folder / f"background-week-{self.rep.week}.jsonl"
        env = claude.environment(calls, **self.environment(self.rep.flow.reader, scheduled=True))
        subprocess.run(["uv", "run", "--script", str(self.plugin / "hooks/maintain.py"), "--now"], env=env,
                       cwd=self.rep.project, capture_output=True, timeout=900)
        self.wait()
        self.rep.event("maintenance", background=repetition.background(calls))
        if self.drafts:
            self.decide_on_drafts()

    def decide_on_drafts(self) -> None:
        import episodes
        import tasks
        with self.session() as db:
            run = episodes.reader(db)
            for row in run("MATCH (:Project {id: $project})-[:HAS_TASK]->()-[:HAS_DRAFT]->(d:TaskDraft {status: 'open'}) "
                           "RETURN d.id AS id", project=PROJECT):
                draft = tasks.draft(run, row["id"])
                if draft["base_version"] != draft["version"]:
                    continue
                text = tasks.render_draft(run, draft)
                note, verdicts = people.decide(self.rep, text)
                latest = run("MATCH (e:SessionEvent) RETURN e.event_id AS id ORDER BY e.timestamp DESC LIMIT 1")[0]["id"]
                db.execute_write(tasks._settle, draft, "reject" if note else "publish",
                                 flows.email(self.rep.flow.reader), latest, note, "prompt")
                self.rep.event("draft", task=draft["name"], published=not note, note=note, changes=verdicts,
                               words_read=people.words(text), words_written=people.words(note) if note else 2)

    def holds(self) -> dict:
        given = self.rep.flow.store and "WHERE NOT l.session_id STARTS WITH 'scale-' " or ""
        return {
            "learnings": self.rows(
                f"MATCH (l:Learning) {given}RETURN l.display_id AS id, l.statement AS text, l.status AS status, "
                "l.scope AS scope, l.kind AS kind, l.origin AS origin, l.user_id AS user, "
                "[(l)-[:SUPERSEDES]->(o) | o.display_id] AS replaces ORDER BY toInteger(substring(id, 1))"),
            "tasks": self.rows("MATCH (t:Task) RETURN t.name AS name, t.version AS version, t.instructions AS instructions"),
            "open_questions": self.rows("MATCH (q:Question {status: 'open'}) RETURN q.text AS text"),
            "failed_jobs": self.rows("MATCH (r:ExtractionRun) WHERE r.status <> 'completed' "
                                     "RETURN r.job AS job, r.status AS status, left(toString(r.error), 200) AS error")}


class GraphNoDrafts(Graph):
    """The same, but nobody looks at the drafts, so the instructions stay as they are."""
    drafts = False


SETUPS = {"none": Nothing, "notes": Notes, "graph": Graph, "graph-no-drafts": GraphNoDrafts}
