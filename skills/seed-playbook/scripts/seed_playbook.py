#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["neo4j>=5.26.0"]
# ///
"""Publish a playbook file to the memory graph.

A playbook file is Markdown with ``name`` and ``task`` in its front
matter and the steps as its body. ``--show`` prints the text the graph
holds for the file's playbook, as a playbook file, or the file itself when
the graph holds none. ``--diff`` shows how the text in the
graph differs from the file. ``--publish`` stores the file as the current
version and keeps the text it replaces. ``--if-absent`` stores it only
when the project has no playbook of that name, which is what a setup
step wants: it never overwrites a text the team has since revised.
"""

from __future__ import annotations

import argparse
import difflib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "hooks"))

import playbooks  # noqa: E402
from common import graph_driver, load_env, neo4j_config, project_id  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("file", help="the playbook file")
    parser.add_argument("--project", help="the project it belongs to; default: this folder's")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--show", action="store_true")
    action.add_argument("--diff", action="store_true")
    action.add_argument("--publish", action="store_true")
    action.add_argument("--if-absent", action="store_true")
    args = parser.parse_args()

    playbook = playbooks.parse_file(Path(args.file).read_text(encoding="utf-8"))
    load_env()
    project = args.project or project_id()
    label = f"playbook {playbook['name']!r} of project {project!r}"
    with graph_driver(connection_timeout=5.0) as driver:
        with driver.session(database=neo4j_config()[3]) as session:
            run = lambda cypher, **params: [r.data() for r in session.run(cypher, **params)]
            held = playbooks.current(run, project, playbook["name"])
            if args.show:
                shown = held or playbook
                print(f"---\nname: {shown['name']}\ntask: {shown['task']}\n---\n\n"
                      f"{shown['content']}")
                return 0
            if args.diff:
                old = held["content"] if held else ""
                diff = difflib.unified_diff(old.splitlines(), playbook["content"].splitlines(),
                                            "graph", args.file, lineterm="")
                print("\n".join(diff) or f"The graph already holds this text for {label}.")
                return 0
            if held and args.if_absent:
                print(f"The graph already holds version {held['version']} of {label}; left as it is.")
                return 0
            if held and held["content"] == playbook["content"] and held["task"] == playbook["task"]:
                print(f"The graph already holds this text for {label}; nothing published.")
                return 0
            version = playbooks.publish(session, project, playbook)
            print(f"Published version {version} of {label}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
