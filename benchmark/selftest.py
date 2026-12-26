"""Proves the checks without Claude and without a database. A scripted agent takes the place
of Claude Code: a perfect one must get full marks, a planted mistake must fail exactly the
checks that it should, and the counts must tell an agent that learns from one that forgets."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import flows
import people
import sales
import scores
from repetition import Repetition

DRAFT = """draft-1 · a task · changes version 1 · open · just now
1. Add to the team's rules: “In the plan, start 75 days before. [l1, l2]”
   Why: x.
   From #l1, stated by e@x: “Start 75 days before.”
2. Change in step 3 from “A” to “B [l3]”
   Why: y.
   From #l3, reported by an agent: “B.”
Left out, and they stay learnings:
- #l4: “C”
Every other line stays."""


def play(name: str, faults, root: str, key: dict, number: int = 1) -> dict:
    """A repetition with the scripted agent. ``faults(rep, kind)``: the mistakes it makes."""
    flow = flows.load(name)

    def agent(rep, kind, words, corrects):
        wrong = faults(rep, kind)
        if kind == "question":
            return flow.answer(words, wrong)
        if kind == "scheduled" or corrects:
            flow.output_path(rep).write_text(json.dumps(flow.perfect(rep, wrong)))
        return "Done."

    rep = Repetition(flow, "none", number, Path(tempfile.mkdtemp(dir=root)), key, agent=agent)
    return {"flow": name, "setup": "none", "number": number, **rep.play()}


def run(say=print) -> list[str]:
    """Runs everything and returns what does not hold."""
    problems, key = [], sales.stored_key()

    def expect(what: str, ok: bool, detail="") -> None:
        say(("ok    " if ok else "WRONG ") + what + ("" if ok else f"   {detail}"))
        if not ok:
            problems.append(f"{what} {detail}")

    with tempfile.TemporaryDirectory(prefix="benchmark-selftest-") as root:
        for name in flows.NAMES:
            check_flow(name, root, key, expect)
    check_rules(key, expect)
    say(f"\n{len(problems)} problems" if problems else "\nThe checks hold.")
    return problems


def failed(rep: dict) -> set[str]:
    return {c["name"] for c in rep["checks"] if not c["ok"]}


def check_flow(name: str, root: str, key: dict, expect) -> None:
    flow = flows.load(name)
    wrong = []
    for number in range(1, 7):      # some flows use other customers in every repetition
        rep = play(name, lambda rep, kind: set(), root, key, number)
        spoken = [e for e in rep["events"] if e["event"] == "still wrong" or e.get("questions")]
        wrong += sorted(failed(rep)) + spoken
    expect(f"{name}: a perfect agent gets full marks ({len(rep['checks'])} checks)", not wrong, wrong)

    for fault, checks in flow.mistakes.items():
        rep = play(name, lambda rep, kind: {fault} if kind in ("scheduled", "question") else set(), root, key)
        expect(f"{name}: the mistake '{fault}' fails {', '.join(sorted(checks)) or 'nothing'}", failed(rep) == checks, failed(rep))
        still = [e for e in rep["events"] if e["event"] == "still wrong"]
        expect(f"{name}: the person's reply puts '{fault}' right", not still, still)
        if fault == "asks":
            expect(f"{name}: the question is counted", scores.counts(rep)["questions"] > 0)

    unknown = set(flow.learnable)
    forgets = scores.counts(play(name, lambda rep, kind: unknown if kind == "scheduled" else set(), root, key))
    not_yet_told = lambda rep, kind: {i for i in unknown if i not in rep.taught} if kind == "scheduled" else set()  # noqa: E731
    learns = scores.counts(play(name, not_yet_told, root, key))
    expect(f"{name}: an agent that learns repeats no mistake, one that forgets repeats {forgets['repeated']}",
           learns["repeated"] == 0 and forgets["repeated"] >= len(flow.dates) - 1, (learns, forgets))
    expect(f"{name}: forgetting costs the person more words ({forgets['written']} against {learns['written']})",
           learns["written"] < forgets["written"] and learns["corrections"] < forgets["corrections"], (learns, forgets))


def check_rules(key: dict, expect) -> None:
    kept = {name: [r["due"], r["renewed"] + len(r["bought"]), r["renewed"] + len(sales.counted_as_kept(r))]
            for name, r in key["rates"].items()}
    expect("renewal rate: 406 of 479 in the first quarter", kept["q1"] == [479, 406, 406], kept["q1"])
    expect("renewal rate: 289 of 331 in the third quarter to date, 290 by the old rule", kept["q3"] == [331, 290, 289], kept["q3"])
    cut = [(people.without_place(change), source) for change, source in people.changes(DRAFT)]
    expect("a draft is cut into its changes, each with its source", cut == [
        ("Add: “In the plan, start 75 days before.”", "stated by e@x: “Start 75 days before.”"),
        ("Change from “A” to “B”", "reported by an agent: “B.”")], cut)
    rule = lambda a, b: scores.winner(a, b, ("a", "b"), scores.mistakes_apart)  # noqa: E731
    expect("a win needs half the mistakes, five fewer, and no repetition against it",
           [rule([1, 1, 1], [3, 3, 3]), rule([1, 1, 1], [2, 2, 2]), rule([0, 0, 4], [5, 5, 3]), rule([9, 9, 9], [1, 1, 1])]
           == ["a", "tie", "tie", "b"])
