"""The benchmark's own proofs: its self-test, its recorded tables, and what must not be in it."""

import getpass
import importlib
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import ROOT

BENCHMARK = ROOT / "benchmark"
RECORDED = sorted(p for p in (BENCHMARK / "results").glob("20*") if p.is_dir())
sys.path.insert(0, str(BENCHMARK))

import databases  # noqa: E402
import flows  # noqa: E402
import people  # noqa: E402
import plugin_copy  # noqa: E402
import sales  # noqa: E402
import scores  # noqa: E402
import selftest  # noqa: E402


def test_the_checks_hold():
    assert selftest.run(say=lambda line: None) == []


def test_alex_asks_for_no_correction_of_an_outlook_that_is_right():
    said = {}
    for wrong in (set(), {"signed"}):
        with tempfile.TemporaryDirectory() as root:
            rep = selftest.play("three-teams", lambda rep, kind: wrong if kind == "scheduled" else set(), root,
                                sales.stored_key())
        said[bool(wrong)] = next(s["said"] for s in rep["sessions"] if s["person"] == "alex")
    assert "leave it as it is" in said[False] and "Please correct" in said[True]


def test_a_statement_that_does_not_exist_is_no_answer(monkeypatch):
    """The model chooses among the statements of the week; anything else means "I don't know"."""
    flow = flows.load("three-teams")
    flow.start(SimpleNamespace(number=1), sales.stored_key())
    rep = SimpleNamespace(flow=flow, agent=None, date="2026-09-14", week=4, taught={}, judging=0)
    replies = iter(["no list", json.dumps([{"n": 1, "statement": "large35"}, {"n": 2, "statement": "large"},
                                           {"n": 3, "statement": None}])])
    monkeypatch.setattr(people.claude, "ask", lambda prompt, system: (next(replies), 0.01))
    assert people.answers(rep, ["What is large?", "And before?", "Which date is right?"]) == ["large35", None, None]


def test_the_flow_in_the_readme_works(monkeypatch):
    code = re.search(r"```python\n(.*?)```", (BENCHMARK / "README.md").read_text(), re.S).group(1)
    spec = importlib.util.spec_from_loader("flows.short_list", loader=None)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "flows.short_list", module)
    exec(code, module.__dict__)
    problems = []
    with tempfile.TemporaryDirectory() as root:
        selftest.check_flow("short-list", root, sales.stored_key(),
                            lambda what, ok, detail="": None if ok else problems.append((what, detail)))
    assert problems == []


@pytest.mark.parametrize("folder", RECORDED, ids=lambda p: p.name)
def test_the_recorded_tables_come_from_the_recorded_repetitions(folder):
    assert scores.report(folder) + "\n" == (folder / "tables.md").read_text()


def test_nothing_private_is_shipped():
    """No home folder, no name of the person or the computer, nothing like a secret."""
    private = [r"/Users/", r"/home/", r"[A-Z]:\\\\Users", r"/private/", r"sk-[\w-]{20}", r"gh[pous]_\w{20}", r"AKIA\w{16}",
               r"-----BEGIN", r"[\w.+-]+@(?!company\.com|example\.test|[\w-]+\.example\b)[\w-]+\.\w+"]
    names = [n for n in (getpass.getuser(), socket.gethostname().split(".")[0]) if len(n) > 4 and n not in ("runner", "ubuntu")]
    password = os.getenv("NEO4J_PASSWORD") or ""
    names += [password] if len(password) > 8 else []
    pattern = re.compile("|".join([*private, *map(re.escape, names)]))
    found = [f"{path.relative_to(ROOT)}: {match.group()[:12]}" for path in BENCHMARK.rglob("*")
             if path.is_file() and "__pycache__" not in path.parts
             for match in pattern.finditer(path.read_text())]
    assert found == []


def test_the_benchmark_stays_small():
    files = [p for p in BENCHMARK.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    assert sum(p.stat().st_size for p in files) < 5_000_000


def test_only_a_marked_session_of_the_copy_counts_as_attended(tmp_path):
    copy = plugin_copy.copy_plugin(ROOT, tmp_path)
    ask = "import sys; sys.path.insert(0, sys.argv[1]); import presence; presence.harness_pid = lambda: None; print(presence.attended())"

    def attended(plugin, **env):
        clean = {k: v for k, v in os.environ.items() if k not in ("BENCHMARK_PERSON", "CLAUDE_CODE_SESSION_ATTENDED")}
        return subprocess.run([sys.executable, "-c", ask, str(plugin / "hooks")], env={**clean, **env},
                              capture_output=True, text=True, check=True).stdout.strip()

    assert attended(copy, BENCHMARK_PERSON="1") == "True"
    assert attended(copy, CLAUDE_CODE_SESSION_ATTENDED="0") == "False"
    assert attended(ROOT, BENCHMARK_PERSON="1", CLAUDE_CODE_SESSION_ATTENDED="0") == "False"


@pytest.mark.graph
def test_a_database_with_other_data_is_left_alone(graph):
    graph.session.run("CREATE (:Customer {name: 'Somebody'})").consume()
    with pytest.raises(databases.NotOurs):
        databases.check_ours(graph.session, "scratch")
    graph.session.run("MATCH (n) DETACH DELETE n").consume()
    databases.check_ours(graph.session, "scratch")          # empty: takes it, and marks it
    graph.session.run("CREATE (:Customer {name: 'Ours now'})").consume()
    databases.check_ours(graph.session, "scratch")


BOUGHT = """
CREATE (buyer:Customer {name: 'Buyer'})-[:HAS_SUBSCRIPTION]->
       (old:Subscription {status: 'renewed', plan: 'yearly', seats: 100, end_date: date('2026-07-10')})
       -[:RENEWED_AS]->(new:Subscription {status: 'active', plan: 'yearly', seats: 120,
                                          start_date: date('2026-07-10'), end_date: date('2027-07-10')}),
       (buyer)-[:HAS_SUBSCRIPTION]->(new),
       (still:Customer {name: 'Same Seats'})-[:HAS_SUBSCRIPTION]->
       (:Subscription {status: 'active', plan: 'yearly', seats: 50, end_date: date('2027-01-01')})
WITH 1 AS done
UNWIND [['Moved', 20, '2026-07-05', 'We have been acquired by Buyer, which already uses your platform.'],
        ['Not Moved', 20, '2026-07-06', 'We have been acquired by Same Seats, which already uses your platform.'],
        ['Before', 20, '2026-06-20', 'We have been acquired by Same Seats, which already uses your platform.'],
        ['Elsewhere', 9, '2026-07-07', 'We were bought; the parent company already uses another tool.']] AS row
CREATE (:Customer {name: row[0]})-[:HAS_SUBSCRIPTION]->
       (:Subscription {status: 'cancelled', plan: 'monthly', seats: row[1], end_date: date(row[2]), cancellation_reason: row[3]})
"""


@pytest.mark.graph
def test_finance_counts_a_bought_customer_by_the_rule_of_its_day(graph):
    graph.session.run(BOUGHT).consume()

    def run(name, **params):
        return graph.rows((sales.QUERIES / f"{name}.cypher").read_text(), **params)

    period = {"from": "2026-06-01", "to": "2026-08-21"}
    assert run("renewal_rate", **period, plan=None) == [{"due": 5, "renewed": 1}]
    assert run("renewal_rate", **period, plan="yearly") == [{"due": 1, "renewed": 1}]
    bought = run("bought_customers", **period)
    assert [(b["bought"], b["moved"]) for b in bought] == [("Before", False), ("Moved", True), ("Not Moved", False)]
    assert sales.counted_as_kept({"bought": bought}) == ["Before", "Moved"]
    assert run("lost_to_another_tool", **period) == [{"name": "Elsewhere"}]


@pytest.mark.graph
def test_a_prepared_memory_loads_whole(graph, monkeypatch):
    llm = importlib.import_module("llm")
    monkeypatch.setattr(llm, "embed_texts", lambda texts: [[1.0, 0.0]] * len(texts))
    path = BENCHMARK / "stores/large-memory.graph.json"
    databases.load_store(graph.session, path)
    store = json.loads(path.read_text())
    assert graph.value("MATCH (n) RETURN count(n)") == len(store["nodes"])
    assert graph.value("MATCH ()-[r]->() RETURN count(r)") == sum(len(rows) for _, rows in store["relationships"])
    assert graph.value("MATCH (l:Learning) WHERE l.embedding IS NULL RETURN count(l)") == 0
    # What was said keeps its day; the upkeep of the store counts as done today.
    assert graph.value("MATCH (l:Learning) RETURN toString(date(max(l.observed_at)))").startswith("2026-08")
    assert graph.value("MATCH (p:Project) RETURN p.maintenance_at > datetime() - duration('P1D')") is True
