"""Counts, tables and comparisons, from the recorded repetitions. No model, no database."""
from __future__ import annotations

import collections
import json
from pathlib import Path
from statistics import mean

import flows
import memory

SETUPS = list(memory.SETUPS)


def counts(rep: dict) -> dict:
    """The numbers of one repetition. README.md says what each one means."""
    sessions, checks, events = rep["sessions"], rep["checks"], rep["events"]
    runs = collections.defaultdict(list)
    for c in checks:
        runs[c["run"]].append(c["ok"])
    of = lambda kind: [e for e in events if e["event"] == kind]  # noqa: E731
    questions = [q for e in of("reaction") for q in e["questions"]]
    background = [s.get("background") or {} for s in sessions] + [e["background"] for e in of("maintenance")]
    failed = [c for c in checks if not c["ok"]]
    return {
        "right": sum(map(all, runs.values())), "runs": len(runs),
        "repeated": sum(bool(c.get("taught")) for c in failed), "chances": sum(bool(c.get("taught")) for c in checks),
        "misused": sum(bool(c.get("harm") or c.get("stale")) for c in failed),
        "repeated or misused": sum(bool(c.get("taught") or c.get("harm") or c.get("stale")) for c in failed),
        "needed missed": sum(c["name"].startswith("needed:") for c in failed),
        "needed": sum(c["name"].startswith("needed:") for c in checks),
        "corrections": sum(len(e["corrections"]) for e in of("reaction")),
        "questions": len(questions), "asked again": sum(q["again"] for q in questions),
        "drafts": len(of("draft")), "published": sum(e["published"] for e in of("draft")),
        "written": sum(s["words_written"] for s in sessions) + sum(e["words_written"] for e in of("draft")),
        "read": sum(s["words_read"] for s in sessions) + sum(e["words_read"] for e in of("draft")),
        "memory tokens": sum(s.get("memory_chars", 0) for s in sessions) // 4,
        "tokens": sum(s.get("tokens", 0) for s in sessions) + sum(b.get("tokens", 0) for b in background),
        "cost": sum(s["cost"] for s in sessions), "background": sum(b.get("cost", 0) for b in background),
        "failed calls": sum(s.get("failed_calls", 0) for s in sessions),
        "failed background": sum(b.get("failed", 0) for b in background),
        "failed hooks": sum(s.get("failed_hooks", 0) for s in sessions),
        "outside reads": sum(s.get("outside_reads", 0) for s in sessions),
        "minutes": sum(s.get("ms") or 0 for s in sessions) / 60000}


def read(folder: Path) -> list[dict]:
    """The finished repetitions of a results folder."""
    return [json.loads(p.read_text()) for p in sorted(folder.glob("*.json")) if p.name != "manifest.json"]


def group(reps: list[dict]) -> dict:
    out = collections.defaultdict(list)
    for rep in sorted(reps, key=lambda r: (flows.NAMES.index(r["flow"]), SETUPS.index(r["setup"]), r["number"])):
        out[rep["flow"], rep["setup"]].append(counts(rep))
    return out


# Tables: a title, and how the cell of a setup is made from the counts of its repetitions.

def share(part, whole):
    return lambda rows: f"{sum(r[part] for r in rows)} of {n}" if (n := sum(r[whole] for r in rows)) else "-"


def total(name):
    return lambda rows: str(sum(r[name] for r in rows))


def average(name, form="{:,.0f}"):
    return lambda rows: form.format(mean(r[name] for r in rows))


WORK = [("reps", lambda rows: str(len(rows))), ("right first time", share("right", "runs")),
        ("repeated", share("repeated", "chances")), ("misused", total("misused")),
        ("needed missed", share("needed missed", "needed")), ("questions", total("questions")),
        ("asked again", total("asked again")), ("words written", average("written")), ("words read", average("read"))]
COST = [("tokens, k", lambda rows: f"{mean(r['tokens'] for r in rows) / 1000:,.0f}"),
        ("from memory", average("memory tokens")), ("sessions", average("cost", "${:.2f}")),
        ("background", average("background", "${:.2f}")), ("session minutes", average("minutes")),
        ("drafts", share("published", "drafts"))]


def table(columns, grouped) -> str:
    rows = [["flow", "setup", *(name for name, _ in columns)]]
    rows += [[flow, setup, *(cell(reps) for _, cell in columns)] for (flow, setup), reps in grouped.items()]
    return aligned(rows)


def aligned(rows: list[list[str]]) -> str:
    """A Markdown table that also reads well in a terminal."""
    width = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines = ["| " + " | ".join(cell.ljust(w) for cell, w in zip(row, width)) + " |" for row in rows]
    return "\n".join([lines[0], "|" + "|".join("-" * (w + 2) for w in width) + "|", *lines[1:]])


def items(reps: list[dict]) -> str:
    """Which statements were not remembered: failed of chances."""
    seen = collections.defaultdict(lambda: [0, 0])
    for rep in reps:
        for c in rep["checks"]:
            if c.get("taught"):
                seen[rep["flow"], c["item"], rep["setup"]][0] += not c["ok"]
                seen[rep["flow"], c["item"], rep["setup"]][1] += 1
    setups = [s for s in SETUPS if any(k[2] == s for k in seen)]
    keys = sorted({k[:2] for k in seen}, key=lambda k: (flows.NAMES.index(k[0]), k[1]))
    return aligned([["flow", "statement", *setups]] + [
        [flow, item, *("{} of {}".format(*seen[flow, item, s]) if (flow, item, s) in seen else "" for s in setups)]
        for flow, item in keys])


def report(folder: Path) -> str:
    reps = read(folder)
    if not reps:
        return f"No finished repetitions in {folder}."
    grouped = group(reps)
    health = [(f, s, sum(r[k] for r in rows), k) for (f, s), rows in grouped.items()
              for k in ("failed background", "failed hooks", "outside reads") if sum(r[k] for r in rows)]
    out = ["What the runs got wrong, what they asked, and the words a person wrote and read (totals; the words are means per repetition)",
           table(WORK, grouped),
           "What it cost (mean per repetition), and how many proposed changes were published", table(COST, grouped),
           "Mistakes after a person had said it, by statement", items(reps)]
    if beside := setups_beside(grouped):
        out += ["The plugin beside the notes file, by the rule in README.md", beside]
    if health:
        out.append("\n".join(["Look at these before you trust the numbers:",
                              *(f"- {f}, {s}: {n} {k}" for f, s, n, k in health)]))
    return "\n\n".join(out)


def compare(mine: list[dict], other: list[dict], names=("first", "second")) -> str:
    """Two sets of repetitions beside each other, flow by flow and setup by setup."""
    a, b = group(mine), group(other)
    rows = [["flow", "setup", "count", *names, "verdict"]]
    for key in [k for k in a if k in b]:
        rows += verdicts(key, a[key], b[key], names)
    return aligned(rows) if len(rows) > 1 else "The two have no flow and setup in common."


def setups_beside(grouped: dict) -> str:
    """The same for two setups of one results folder: the plugin beside the notes file."""
    rows = [["flow", "count", "graph", "notes", "verdict"]]
    for flow in flows.NAMES:
        if (flow, "graph") in grouped and (flow, "notes") in grouped:
            rows += verdicts([flow], grouped[flow, "graph"], grouped[flow, "notes"], ("graph", "notes"))
    return aligned(rows) if len(rows) > 1 else ""


def verdicts(key, a, b, names) -> list[list[str]]:
    wrong = lambda rows: [r["repeated or misused"] for r in rows]  # noqa: E731
    cost = lambda rows: [r["cost"] + r["background"] for r in rows]  # noqa: E731
    return [[*key, "repeated or misused", str(sum(wrong(a))), str(sum(wrong(b))),
             winner(wrong(a), wrong(b), names, mistakes_apart)],
            [*key, "cost, sessions and background", f"${mean(cost(a)):.2f}", f"${mean(cost(b)):.2f}",
             winner(cost(a), cost(b), names, cost_apart)]]


def mistakes_apart(less: list, more: list) -> bool:
    """At most half as many mistakes, at least five fewer, and no repetition that says the opposite."""
    return 2 * sum(less) <= sum(more) and sum(more) - sum(less) >= 5 and all(x <= y for x, y in zip(less, more))


def cost_apart(less: list, more: list) -> bool:
    """At least a quarter cheaper in every repetition."""
    return all(x <= 0.75 * y for x, y in zip(less, more))


def winner(a: list, b: list, names, apart) -> str:
    """A win needs the rule to hold over three repetitions or more. Everything else is a tie."""
    if min(len(a), len(b)) < 3:
        return "too few repetitions"
    return names[0] if apart(a, b) else names[1] if apart(b, a) else "tie"


def show(rep: dict) -> str:
    """One repetition, week by week."""
    out = [f"{rep['flow']}, {rep['setup']}, repetition {rep['number']}"]
    week = None
    for s in rep["sessions"]:
        if s["week"] != week:
            week = s["week"]
            out.append(f"\n## Week {week}, {s['date']}")
            for e in rep["events"]:
                if e["week"] == week:
                    out.append("  " + event_line(e))
            for c in rep["checks"]:
                if c["week"] == week and not c["ok"]:
                    marks = [m for m in ("taught", "stale", "harm") if c.get(m)]
                    out.append(f"  WRONG {c['name']} ({', '.join(marks) or 'nobody had said it'}): "
                               f"got {c.get('got')}, want {c.get('want')}")
        given = f", {len(s['received'])} learnings" if s.get("received") else ""
        out.append(f"\n- {s['kind']}, {s['person']}, ${s['cost']:.3f}, {s.get('calls', 0)} calls{given}")
        if s["kind"] != "scheduled":
            out.append(f"  > {s['said']}")
        out.append("  < " + s["reply"].replace("\n", "\n    "))
    out += ["\n## What memory held at the end", "\n".join(memory_lines(rep["memory"])) if rep["memory"] else "Nothing."]
    out += ["\n## Counts", json.dumps(counts(rep), indent=1)]
    return "\n".join(out)


def event_line(e: dict) -> str:
    if e["event"] == "reaction":
        asked = [f"{q['text']} ({'again' if q['again'] else 'new'})" for q in e["questions"]]
        return f"{e['run']}: corrected {e['corrections'] or 'nothing'}; questions {asked or 'none'}"
    if e["event"] == "draft":
        return (f"draft for {e['task']}: {'published' if e['published'] else 'turned down: ' + e['note']}\n    "
                + "\n    ".join(c["change"] for c in e["changes"]))
    return ", ".join(f"{k} {v}" for k, v in e.items() if k not in ("week", "text"))


def memory_lines(held: dict) -> list[str]:
    if "learnings" not in held:
        return [f"### {path}\n{text}" for path, text in held.items()]
    out = [f"{x['id']} ({x['status']}, {x['scope']}, {x['origin']}) {x['text']}" for x in held["learnings"]]
    return out + [f"\n### {t['name']}, version {t['version']}\n{t['instructions']}" for t in held["tasks"]]
