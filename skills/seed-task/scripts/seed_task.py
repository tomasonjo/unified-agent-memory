#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["neo4j>=5.26.0"]
# ///
"""Publish a task's instructions to the memory graph.

A task file is Markdown with ``name`` and ``title`` in its front matter and
the instructions as its body. The front matter can also say when to use the
task (``description``) and what a scheduled run needs (``prompt``,
``schedule``, ``tools``). ``--show`` prints the instructions the
graph holds for the file's task, as a task file, or the file itself when
the graph holds none. It takes a task's exact name in place of a file too. ``--diff`` shows how the text in the
graph differs from the file. ``--publish`` stores the file as the current
version and keeps the text it replaces. ``--if-absent`` stores it only
when the project has no task of that name, which is what a setup
step wants: it never overwrites a text the team has since revised.

``--over N`` publishes only while the graph still holds version N, the one
``--diff`` named, so a version that a colleague published in between is
not undone unseen.

Every later run follows what is published here, so a command that an agent
runs publishes only when the person in its session approved it in their own
message, which begins with ``publish <name>`` (``tasks.shell_refusal``).
"""

from __future__ import annotations

import argparse
import difflib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "hooks"))

import tasks  # noqa: E402
from common import graph_driver, load_env, neo4j_config, project_id, user_id  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("file", help="the task file; for --show also a task's exact name")
    parser.add_argument("--over", type=int, metavar="N",
                        help="publish only over version N; 0 when the graph holds none")
    parser.add_argument("--project", help="the project it belongs to; default: this folder's")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--show", action="store_true")
    action.add_argument("--diff", action="store_true")
    action.add_argument("--publish", action="store_true")
    action.add_argument("--if-absent", action="store_true")
    args = parser.parse_args()

    by_name = args.show and not Path(args.file).is_file()
    task = ({"name": args.file} if by_name
            else tasks.parse_file(Path(args.file).read_text(encoding="utf-8")))
    load_env()
    project = args.project or project_id()
    label = f"task {task['name']!r} of project {project!r}"
    with graph_driver(connection_timeout=5.0) as driver:
        with driver.session(database=neo4j_config()[3]) as session:
            run = lambda cypher, **params: [r.data() for r in session.run(cypher, **params)]
            held = tasks.current(run, project, task["name"])
            if by_name and held is None:
                print(tasks.unknown(run, project, args.file), file=sys.stderr)
                return 1
            if args.show:
                print(tasks.as_file(held or task))
                return 0
            if args.diff:
                # The whole file, since its front matter is published too.
                old = tasks.as_file(held) if held else ""
                new = tasks.as_file({**(held or {}), **task})
                diff = difflib.unified_diff(old.splitlines(), new.splitlines(),
                                            "graph", args.file, lineterm="")
                print("\n".join(diff) or f"The graph already holds this text for {label}.")
                print(f"The graph holds version {held['version'] if held else 0} of {label}.")
                return 0
            if held and args.if_absent:
                print(f"The graph already holds version {held['version']} of {label}; left as it is.")
                return 0
            if not tasks.changed(held, task):
                print(f"The graph already holds this text for {label}; nothing published.")
                return 0
            person = user_id()
            refusal = tasks.shell_refusal(run, person, task["name"], first=args.if_absent)
            if refusal:
                print(f"Not published. {refusal}", file=sys.stderr)
                return 1
            try:
                version = tasks.publish(session, project, task, by=person, over=args.over)
            except (tasks.Changed, tasks.Rejected) as exc:
                print(f"Not published: {exc}.", file=sys.stderr)
                return 1
            print(f"Published version {version} of {label}.")
            cited = tasks.text_of.citations(task["instructions"])
            lost = sorted(set(cited) - set(tasks.sources(run, project, cited)))
            if lost:
                print(f"No learning of the project is called {', '.join(lost)}; "
                      "those citations link to nothing.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
