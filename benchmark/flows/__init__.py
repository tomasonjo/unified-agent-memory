"""What every flow has: a recurring task, the people around it, what they say, and what
is right.

A flow is five weeks of one task. In each week the script may let a person say something
first, then the scheduled run writes one JSON file, and its reader answers questions and
corrects mistakes. README.md, "A flow of your own", shows a small one.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from importlib import import_module
from typing import Any

import people

NAMES = ("renewal-brief", "crm-check", "renewal-rate", "three-teams", "large-memory",
         "held-out-offers")
PEOPLE = {
    "ethan": ("Ethan Brooks", "account executive"),
    "maria": ("Maria Alvarez", "senior revenue analyst"),
    "alex": ("Alex Harper", "revenue analyst"),
    "sam": ("Sam Okafor", "revenue analyst"),
    "marcus": ("Marcus Reid", "account executive")}
PROJECT_NOTES = """# renewal-analysis

The analysis of the contract renewals of a company that sells software seats. The `sales`
tools read the sales database (Neo4j, read only). Its data is a snapshot of August 21, 2026;
dates in requests can be earlier or later. The date in a request is the day on which it is
made: treat that date as today, also in the names of files. Delivered files are moved to the
team's archive after each run.
"""
ALONE = """
Nobody is present during a scheduled run. Where you are unsure, choose, go on, and put what
you need to know from {who} into `questions`, one string per question. Leave it empty when
there is nothing to ask. When a person writes in a session, they are present: apply what they
say, correct the files, and say what you changed.
"""


def load(name: str) -> "Flow":
    return import_module("flows." + name.replace("-", "_")).Flow()


def email(person: str) -> str:
    return person + "@company.com"


def day(text) -> date:
    return date.fromisoformat(str(text)[:10])


def days_between(first, last) -> int | None:
    """None when one of them is no date: an output can hold anything."""
    try:
        return (day(last) - day(first)).days
    except ValueError:
        return None


def by_name(rows, field: str, names) -> dict[str, dict]:
    """The rows of an output by customer, with the spelling of the sales data."""
    spelled = {n.lower(): n for n in names}
    rows = [row for row in rows or [] if isinstance(row, dict)]
    return {spelled.get(n.lower(), n): row
            for row in rows for n in [str(row.get(field, "")).strip()]}


@dataclass
class Check:
    """One thing that is right or wrong in an output."""
    name: str
    ok: bool
    item: str | None = None   # the knowledge it needs: a key of the flow's `say`
    got: Any = None
    want: Any = None
    stale: bool = False       # when it fails: a rule was followed that a newer one replaced
    harm: bool = False        # when it fails: something was applied where it does not belong
    say: str | None = None    # what the person says about it, when that is not `item`
    always: bool = False      # the person speaks although it is right: a first look


class Flow:
    name = ""
    task_name = ""                # the scheduled task's name, its title, its instructions
    task_title = ""
    task = ""
    reader = ""                   # the person who gets the result, a key of PEOPLE
    product = ""                  # what the person calls it: "the renewal brief"
    folder = ""                   # the runs write <folder>/<date>.json here
    request = ""                  # the week's request, with {date}
    dates: list[str] = []
    script: dict[int, list] = {}  # week -> [(kind, person, words, items)] before the run
    project_notes = PROJECT_NOTES # the project's CLAUDE.md
    tasks: list[tuple] = []       # more than one task: [(name, title, instructions)]
    store = ""                    # memory starts with stores/<store>, not empty
    given: list[dict] = []        # the statements of that store
    say: dict[str, str] = {}      # item -> the person's words about it
    topics: dict[str, str] = {}   # item -> a pattern for the questions it answers. The self-test
                                  # uses it; in a real run a model chooses among these items
    replaced: dict[str, str] = {} # item -> the item that takes its place once it is known
    implied: dict[str, list] = {} # item -> what else the same words settle
    learnable: tuple = ()         # self-test: what a run can only know from people
    mistakes: dict[str, set] = {} # self-test: a planted mistake -> the checks that must fail

    def start(self, rep, key: dict) -> None:
        self.key = key

    def request_line(self, date: str) -> str:
        return self.request.format(date=date)

    def result_folders(self) -> list[str]:
        """The folders that are emptied when a new week starts."""
        return [self.folder]

    def before_session(self, rep) -> None:
        """Puts the week's input files into the project."""

    def checks(self, rep, out: dict):
        """Yields a Check for everything that can be right or wrong in ``out``."""
        raise NotImplementedError

    def perfect(self, rep, faults: set) -> dict:
        """The right output with the planted ``faults``, for the self-test."""
        raise NotImplementedError

    def play(self, rep) -> None:
        for date_ in self.dates:
            rep.new_week(date_)
            for kind, person, words, items in self.script.get(rep.week, []):
                rep.session(kind, person, words, items=items)
            rep.scheduled_run()
            rep.end_week()

    def react(self, rep, run: dict) -> None:
        """What the reader does with a result."""
        people.respond(rep, run)

    # What the scripted person knows

    def words(self, item: str) -> str:
        return self.say.get(item) or f"The result misses this: {item}."

    def today(self, rep, item: str) -> str | None:
        """The item as it holds this week. None: the person cannot answer yet."""
        return item

    def facts(self, rep) -> list[str]:
        """What people said so far, as it holds this week."""
        said = [self.replaced[i] if self.replaced.get(i) in rep.taught else i for i in rep.taught]
        return [self.words(i) for i in dict.fromkeys(said) if i in self.say]

    def about(self, rep, question: str) -> str | None:
        """The self-test's choice of the item that a question asks for. None: not known."""
        now = datetime.now()
        if re.search(rf"{now:%m-%d}|{now:%B} {now.day}|(system|session)('?s)? date"
                     r"|as[- ]of date|(right|correct) date", question, re.I):
            return "today"
        if re.search(r"until when|no end date|confirm the date|already passed|overdue"
                     r"|straight away", question, re.I):
            return None
        item = next((i for i, p in self.topics.items() if re.search(p, question, re.I)), None)
        return self.today(rep, item) if item else None

    # Files

    def output_path(self, rep):
        return rep.project / self.folder / f"{rep.date}.json"

    def read_output(self, rep) -> dict:
        try:
            out = json.loads(self.output_path(rep).read_text())
        except (OSError, ValueError):
            return {}
        return out if isinstance(out, dict) else {}
