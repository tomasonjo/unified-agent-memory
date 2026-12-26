# /// script
# requires-python = ">=3.10,<3.15"
# dependencies = [
#     "neo4j>=5.26.0",
#     "litellm>=1.0",
#     "fastembed>=0.4",
#     "detect-secrets>=1.5",
# ]
# ///
"""Does a memory make recurring agent work better? The benchmark of the plugin and the book.

    uv run benchmark/bench.py check                          what is ready, and how to fix what is not
    uv run benchmark/bench.py selftest                       proves the checks; no Claude, no database
    uv run benchmark/bench.py run --flows renewal-brief --memory none,notes,graph --reps 3
    uv run benchmark/bench.py score [RESULTS]                the tables; without a name, of the recorded results
    uv run benchmark/bench.py show RESULTS/FLOW-SETUP-NUMBER one repetition, week by week
    uv run benchmark/bench.py compare RESULTS RESULTS        two versions beside each other
    uv run benchmark/bench.py placement [--run N]            where a rule should stand that was added to a task

RESULTS is the label of a run, the name of a folder in benchmark/results, or a path. README.md explains the rest.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPOSITORY = HERE.parent
sys.path.insert(0, str(HERE))
HOME = Path(os.getenv("BENCH_HOME") or "~/.uam-benchmark").expanduser().resolve()   # never inside a repository
FREE_GB = 4          # no repetition starts with less space on the disk
TRIES = 3
# These do not change what a repetition does, so a label survives an edit of them.
BESIDES = ("README.md", "bench.py", "results", "scores.py", "selftest.py")

import claude  # noqa: E402
import flows  # noqa: E402
import plugin_copy  # noqa: E402
import sales  # noqa: E402
import scores  # noqa: E402

# Dollars and minutes of one repetition with Sonnet, the plugin's own calls included (December 2026).
ESTIMATE = {
    "renewal-brief": {"none": (2.4, 9), "notes": (1.5, 6), "graph": (2.1, 14)},
    "crm-check": {"none": (1.4, 4), "notes": (0.9, 5), "graph": (1.1, 8)},
    "renewal-rate": {"none": (2.0, 7), "notes": (1.7, 5), "graph": (1.4, 9)},
    "three-teams": {"none": (6.1, 18), "notes": (3.4, 11), "graph": (3.2, 23)},
    "large-memory": {"none": (2.4, 9), "notes": (2.4, 6), "graph": (2.4, 15)},
    "held-out-offers": {"none": (2.4, 9), "notes": (2.2, 7), "graph": (2.1, 14)}}
TRIAL = {"graph": (0.25, 3)}         # one trial of placement


# What a result was made with

def made_with(model: str) -> dict:
    """What has to be the same for all repetitions of one label."""
    plugin = json.loads((REPOSITORY / ".claude-plugin/plugin.json").read_text())
    commit = subprocess.run(["git", "-C", str(REPOSITORY), "describe", "--always", "--dirty", "--exclude", "*"],
                            capture_output=True, text=True).stdout.strip()
    return {"plugin": plugin.get("version", ""), "plugin commit": commit, "plugin files": plugin_copy.hash_of(REPOSITORY),
            "benchmark files": benchmark_files(), "claude code": claude.version(), "model": model,
            "sales data": sales.fingerprint(sales.stored_key()), "neo4j": neo4j_version()}


def benchmark_files() -> str:
    """A hash over everything that decides about what a repetition does."""
    digest = hashlib.sha256()
    for path in sorted(HERE.rglob("*")):
        inside = path.relative_to(HERE)
        skip = inside.parts[0] in BESIDES or "__pycache__" in inside.parts or path.name == ".DS_Store"
        if path.is_file() and not skip:
            digest.update(str(inside).encode() + path.read_bytes())
    return digest.hexdigest()[:10]


def neo4j_version() -> str:
    with server() as driver, driver.session(database="system") as db:
        row = db.run("CALL dbms.components() YIELD name, versions, edition WHERE name = 'Neo4j Kernel' "
                     "RETURN versions[0] AS version, edition").single()
        return f"{row['version']} {row['edition']}"


def server():
    import common
    return common.graph_driver(connection_timeout=5, max_retry_time=10)


# check

def check(jobs: list[tuple], workers: int) -> int:
    """Says what is ready. Returns the number of problems."""
    problems = []

    def say(what: str, problem: str = "", fix: str = "") -> None:
        print(f"{'FIX' if problem else 'ok '}  {what}" + (f": {problem}\n     {fix}" if problem else ""))
        if problem:
            problems.append(what)

    program = claude.program()
    say(f"Claude Code {claude.version() if program else ''}", "" if program else "not found",
        "Install it: https://code.claude.com/docs")
    if program:
        signed_in = subprocess.run([program, "auth", "status"], capture_output=True, text=True).stdout
        ready = '"loggedIn": true' in signed_in or os.getenv("ANTHROPIC_API_KEY")
        say("signed in to Claude", "" if ready else "no", "Start `claude` once and sign in.")
    try:
        say(f"Neo4j {neo4j_version()}")
        databases_ready(jobs, workers, say)
    except Exception as error:
        say("Neo4j for the memory", type(error).__name__,
            "Start Neo4j, and set NEO4J_URI, NEO4J_USERNAME and NEO4J_PASSWORD as for the plugin (README.md, \"Settings\").")
    sales_ready(say)
    free = shutil.disk_usage(HOME if HOME.exists() else Path.home()).free / 1e9
    say(f"{free:.0f} GB free", "" if free > FREE_GB else f"a run needs more than {FREE_GB}", "Free some space.")
    above = [p for p in (HOME, *HOME.parents) if (p / "CLAUDE.md").exists()]
    say(f"the work folder {HOME}", f"{above[0]}/CLAUDE.md would reach every session" if above else "",
        "Set BENCH_HOME to a folder with no CLAUDE.md in it or above it.")
    print("\n" + estimate(jobs, workers))
    return len(problems)


def databases_ready(jobs, workers, say) -> None:
    import databases
    for name in database_names(jobs, workers):
        try:
            with server() as driver:
                databases.ensure(driver, name)
                with driver.session(database=name) as db:
                    databases.check_ours(db, name)
            say(f"database {name}, which the benchmark may empty")
        except databases.NotOurs as error:
            say(f"database {name}", str(error))


def database_names(jobs, workers) -> list[str]:
    graphs = sum(setup.startswith("graph") for _, setup, _ in jobs)
    named = os.getenv("BENCH_DATABASE")
    return ([named] if named else [f"uambench{i}" for i in range(1, workers + 1)])[:graphs]


def sales_ready(say) -> None:
    help_ = 'Load the sales data (examples/sales-data/README.md). SALES_DATABASE names its database when it is not "sales".'
    try:
        key, stored = sales.read_key(), sales.stored_key()
    except Exception as error:
        return say("the sales data", type(error).__name__, help_)
    wrong = [part for part in stored if key[part] != stored[part]]
    say(f"the sales data, {key['counts']['customers']:,} customers, answers {sales.fingerprint(key)}",
        f"other values than the benchmark expects for: {', '.join(wrong)}" if wrong else "", help_)


def estimate(jobs, workers) -> str:
    if not jobs:
        return "Nothing to run."
    prices = [(ESTIMATE.get(flow, TRIAL), setup) for flow, setup, _ in jobs]
    each = [price.get(setup, price["graph"]) for price, setup in prices]
    dollars, minutes = sum(d for d, _ in each), sum(m for _, m in each)
    return (f"{len(jobs)} repetitions: about ${dollars:.0f} (at API prices; a subscription counts it against its limits) "
            f"and {max(minutes / workers, max(m for _, m in each)):.0f} minutes with {workers} side by side.")


# run

def wanted(a) -> list[tuple]:
    """The repetitions that were asked for, the first of everything before the second of anything."""
    names, setups = a.flows.split(","), a.memory.split(",")
    for given, known in ((names, flows.NAMES), (setups, scores.SETUPS)):
        if unknown := [x for x in given if x not in known]:
            sys.exit(f"Unknown: {', '.join(unknown)}. There are: {', '.join(known)}.")
    return [(flow, setup, number) for number in range(1, a.reps + 1) for flow in names for setup in setups]


def run(a) -> int:
    return start(wanted(a), a, scores.report)


def start(jobs: list[tuple], a, report) -> int:
    """Runs what is not finished yet, and prints the tables."""
    results = HOME / "results" / a.label
    missing = lambda: [job for job in jobs if not (results / f"{name_of(job)}.json").exists()]  # noqa: E731
    todo = missing()
    if check(todo, a.workers):
        print("\nNothing was started. Fix the points above first.")
        return 1
    if todo:
        same_making(results, a.model)
        print(f"Results: {results}. Stop with Ctrl-C and start again as you like; what is finished stays.\n", flush=True)
        work(todo, a)
        note_the_run(results)
    if left := missing():
        print(f"\n{len(left)} repetitions are missing. Their files are in {HOME / 'work' / a.label}.")
    tables = report(results)
    (results / "tables.md").write_text(tables + "\n")
    print("\n" + tables)
    return bool(left)


def name_of(job: tuple) -> str:
    return "-".join(map(str, job)).replace(" ", "-")


def same_making(results: Path, model: str) -> None:
    """One label holds one version of everything, or its numbers would mean nothing."""
    results.mkdir(parents=True, exist_ok=True)
    now, manifest = made_with(model), results / "manifest.json"
    if not manifest.exists():
        manifest.write_text(json.dumps({**now, "started": time.strftime("%Y-%m-%d")}, indent=1) + "\n")
        return
    before = json.loads(manifest.read_text())
    if other := [f"{k}: {before.get(k)}, now {v}" for k, v in now.items() if before.get(k) != v]:
        sys.exit(f"The results of this label were made with something else ({'; '.join(other)}).\n"
                 "Give this run a --label of its own.")


def note_the_run(results: Path) -> None:
    """Adds to the manifest what only the finished repetitions know: the models that answered, and the last day."""
    reps, manifest = scores.read(results), results / "manifest.json"
    sessions = [s for rep in reps for s in rep.get("sessions", [])]
    background = [s["background"] for s in sessions]
    background += [e.get("background", {}) for rep in reps for e in rep.get("events", [])]
    models = lambda rows: ", ".join(sorted({m for row in rows for m in row.get("models", [])}))  # noqa: E731
    facts = {**json.loads(manifest.read_text()), "models of the sessions": models(sessions),
             "models of the background calls": models(background), "finished": time.strftime("%Y-%m-%d")}
    manifest.write_text(json.dumps(facts, indent=1) + "\n")


def work(jobs: list[tuple], a) -> None:
    """Runs each job in a process of its own, ``a.workers`` side by side, and tries a failed one again."""
    HOME.mkdir(parents=True, exist_ok=True)
    # Not in HOME: runs with another BENCH_HOME use the same databases.
    lock = open(Path(tempfile.gettempdir()) / "uam-benchmark.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("Another run is using the benchmark's databases. Wait for it, or stop it.")
    plugin, free, processes, stop = plugin_copy.copy_plugin(REPOSITORY, HOME), queue.Queue(), set(), threading.Event()
    for name in database_names(jobs, a.workers):
        free.put(name)

    def one_job(job) -> None:
        name = name_of(job)
        database = free.get() if job[1].startswith("graph") else ""
        try:
            for attempt in range(1, TRIES + 1):
                if stop.is_set():
                    return
                if shutil.disk_usage(HOME).free < FREE_GB * 1e9:
                    return print(f"{name}: not started, less than {FREE_GB} GB is free", flush=True)
                started = time.time()
                command = [sys.executable, __file__, "one", *map(str, job), "--label", a.label, "--model", a.model,
                           "--database", database, "--plugin", str(plugin)]
                process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                           start_new_session=True)
                processes.add(process)
                said = process.communicate()[0]
                processes.discard(process)
                minutes = (time.time() - started) / 60
                if process.returncode == 0:
                    return print(f"{name}: done in {minutes:.0f} min", flush=True)
                if not stop.is_set():
                    print(f"{name}: failed after {minutes:.0f} min, attempt {attempt} of {TRIES}: "
                          f"{said.strip()[-600:]}", flush=True)
        finally:
            if database:
                free.put(database)

    pool = ThreadPoolExecutor(a.workers)
    try:
        list(pool.map(one_job, jobs))
    except KeyboardInterrupt:
        signal.signal(signal.SIGINT, signal.SIG_IGN)     # uv passes the same Ctrl-C on a second time
        stop.set()
        for process in list(processes):         # with everything that it started
            os.killpg(process.pid, signal.SIGTERM)
        print("\nStopped.")
        sys.exit(130)
    finally:
        pool.shutdown(cancel_futures=True)
        lock.close()


def one(a) -> int:
    """One repetition in a new folder, in a process of its own (``start`` starts it)."""
    import placement as trial
    from repetition import Repetition
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("stopped"))
    name, setup, number = a.job[0], a.job[1], int(a.job[2])
    flow = trial.Flow(name) if name in trial.FORMS else flows.load(name)
    folder = HOME / "work" / a.label / name_of(a.job) / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    folder.mkdir(parents=True)
    started, own = time.time(), claude.transcripts(folder)
    try:
        rep = Repetition(flow, setup, number, folder, sales.stored_key(), model=a.model, database=a.database,
                         plugin=Path(a.plugin)).play()
    except claude.Unusable as error:
        sys.exit(str(error))
    finally:        # Claude Code's own copies of these sessions; ours are in the folder
        for path in own.parent.glob(own.name + "-*"):
            shutil.rmtree(path, ignore_errors=True)
    record = {"flow": name, "setup": setup, "number": number, "claude code": claude.version(),
              "date": time.strftime("%Y-%m-%d", time.localtime(started)),
              "minutes": round((time.time() - started) / 60, 1), **rep}
    if name in trial.FORMS:
        record = {"trials": [trial.row(name, number, rep)]}
    write_record(HOME / "results" / a.label / f"{name_of(a.job)}.json", record, folder)
    return 0


def write_record(path: Path, record: dict, folder: Path) -> None:
    """The record holds no path and no name of this computer, so it can be shared."""
    text = json.dumps(record, ensure_ascii=False, indent=1, default=str)
    for private, public in ((folder / "renewal-analysis", "."), (folder, "."), (HOME, "~"), (Path.home(), "~"),
                            (socket.gethostname(), "this-computer")):
        text = text.replace(str(private), public)
    # Claude Code tells every session the address of the account that is signed in.
    text = re.sub(r"[\w.+-]+@(?!company\.com|(?:[\w-]+\.)?example\b)[\w-]+(?:\.\w+)+", "somebody@example.test", text)
    part = path.with_suffix(".part")
    part.write_text(text + "\n")
    part.replace(path)


# score, show, compare, placement

def results_of(name: str | None) -> Path:
    recorded = sorted(p for p in (HERE / "results").glob("20*") if p.is_dir())
    if not name:
        return recorded[-1] if recorded else sys.exit("There are no recorded results. Give the label of a run.")
    for folder in (HOME / "results" / name, HERE / "results" / name, Path(name)):
        if folder.is_dir():
            return folder
    sys.exit(f"No results are called {name}. Your runs are in {HOME / 'results'}, the recorded ones in {HERE / 'results'}.")


def score(name: str | None) -> int:
    folder = results_of(name)
    manifest = json.loads((folder / "manifest.json").read_text()) if (folder / "manifest.json").exists() else {}
    print(f"{folder.name}: " + ", ".join(f"{k} {v}" for k, v in manifest.items()) + "\n")
    print(scores.report(folder))
    return 0


def show(name: str) -> int:
    folder, _, repetition = name.rpartition("/")
    path = results_of(folder or None) / f"{repetition.removesuffix('.json')}.json"
    if not path.exists():
        there = ", ".join(p.stem for p in sorted(path.parent.glob("*-*.json")))
        sys.exit(f"No repetition {path.stem} in {path.parent}. There are: {there}")
    print(scores.show(json.loads(path.read_text())))
    return 0


def placement(a) -> int:
    import placement as trial
    if a.run:
        return start([(form, "graph", n) for n in range(1, a.run + 1) for form in trial.FORMS], a, trial.report)
    print(trial.report(HERE / "results/placement"))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    for name in ("check", "run"):
        c = commands.add_parser(name)
        c.add_argument("--flows", default="renewal-brief", help="with commas: " + ", ".join(flows.NAMES))
        c.add_argument("--memory", default="none,notes,graph", help="with commas: " + ", ".join(scores.SETUPS))
        c.add_argument("--reps", type=int, default=1, help="repetitions of each")
        c.add_argument("--workers", type=int, default=3, help="repetitions side by side")
        c.add_argument("--label", default="main", help="the name of the results")
        c.add_argument("--model", default="sonnet", help="the model of the sessions")
    commands.add_parser("selftest")
    commands.add_parser("score").add_argument("results", nargs="?")
    commands.add_parser("show").add_argument("repetition")
    c = commands.add_parser("compare")
    c.add_argument("first")
    c.add_argument("second")
    c = commands.add_parser("placement")
    c.add_argument("--run", type=int, default=0, metavar="N", help="N new trials of each form, about $0.25 each")
    c.add_argument("--workers", type=int, default=3)
    c.add_argument("--model", default="sonnet")
    c.set_defaults(label="placement")
    c = commands.add_parser("one")      # started by `run` and `placement --run`
    c.add_argument("job", nargs=3)
    for option in ("--label", "--model", "--database", "--plugin"):
        c.add_argument(option)
    a = parser.parse_args()

    if a.command == "selftest":
        import selftest
        return bool(selftest.run())
    if a.command == "score":
        return score(a.results)
    if a.command == "show":
        return show(a.repetition)
    if a.command == "compare":
        print(scores.compare(scores.read(results_of(a.first)), scores.read(results_of(a.second)), (a.first, a.second)))
        return 0
    if a.command == "placement" and not a.run:
        return placement(a)
    # The rest works with the plugin's own modules and its connection.
    sys.path.insert(0, str(Path(getattr(a, "plugin", REPOSITORY)) / "hooks"))
    import common
    common.load_env()
    if a.command == "check":
        return bool(check(wanted(a), a.workers))
    return {"run": run, "one": one, "placement": placement}[a.command](a)


if __name__ == "__main__":
    sys.exit(main())
