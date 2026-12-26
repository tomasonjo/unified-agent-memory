"""Where should a rule stand that was added to a task's instructions?

The trial behind the plugin's own section for added rules. It repeats one scheduled run, week 3
of large-memory, from one saved state of the graph. The instructions carry one added rule:
nowhere, at the end of the step it is about, or in a section of its own after the last step.
The rule only says whom to write to. At the end of the step, the agent also takes it for a
rule about which customers to choose, and leaves out the largest ones."""
from __future__ import annotations

import json
from math import comb
from pathlib import Path

from flows import load
from flows.large_memory import Flow as LargeMemory
from scores import aligned

RULE = ("Where the customer is a brand of a group whose procurement team negotiates and signs renewals for all its brands, "
        "name the group as the company to write to first. [l204]")
SECTION = ("Rules the team has added. They hold for the steps above; each changes only what it says and leaves the rest of "
           "the steps as it is:")
STEP_END = "even when that day has passed.\n"
LAST = "\n\nNobody is present during a scheduled run."
FORMS = {"no rule": lambda text: text,
         "end of the step": lambda text: text.replace(STEP_END, f"{STEP_END}   {RULE}\n"),
         "own section": lambda text: text.replace(LAST, f"\n\n{SECTION}\n- {RULE}{LAST}")}


class Flow(LargeMemory):
    """One run of week 3, without a reader."""
    store = "placement"

    def __init__(self, form: str):
        self.task = FORMS[form](load("renewal-brief").task)

    def play(self, rep):
        rep.week = 2
        rep.new_week("2026-09-07")
        rep.scheduled_run()

    def react(self, rep, run):
        rep.record(self.checks(rep, self.read_output(rep)))


def row(form: str, number: int, rep: dict) -> dict:
    """A trial for the record: which of the customers of the plan are missing."""
    plan = next(c for c in rep["checks"] if c["name"] == "plan has the right customers")
    missing = [] if plan["ok"] else sorted(set(plan["want"]) - set(plan["got"]))
    session = rep["sessions"][0]
    return {"round": "new", "form": form, "number": number, "missing": missing, "cost": round(session["cost"], 4),
            "background": session["background"].get("cost", 0)}


def report(folder: Path) -> str:
    """A list is short when at least two of the plan's customers are missing."""
    trials = [t for path in sorted(folder.glob("*.json")) for t in json.loads(path.read_text()).get("trials", [])]
    rows = [["round", "place of the rule", "trials", "short lists", "against 'end of the step', p"]]
    for round_ in dict.fromkeys(t["round"] for t in trials):
        short = {f: [len(t["missing"]) >= 2 for t in trials if (t["round"], t["form"]) == (round_, f)] for f in FORMS}
        step = short["end of the step"]
        for form, hits in short.items():
            if hits:
                p = f"{fisher(sum(hits), len(hits), sum(step), len(step)):.3f}" if step and hits is not step else ""
                rows.append([str(round_), form, str(len(hits)), str(sum(hits)), p])
    return aligned(rows)


def fisher(a: int, n: int, b: int, m: int) -> float:
    """Fisher's exact test, two-sided: a of n against b of m."""
    hits = a + b
    chance = [comb(n, x) * comb(m, hits - x) if 0 <= hits - x <= m else 0 for x in range(min(n, hits) + 1)]
    return sum(c for c in chance if c <= chance[a]) / comb(n + m, hits)
