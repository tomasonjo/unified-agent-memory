#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["neo4j>=5.26.0"]
# ///
"""Publish this plugin's playbooks to the memory graph.

With no option, each file in the plugin's ``playbooks/`` folder is stored
only when the project has no playbook of that name yet, so a text the team
has revised is left alone.

``--show NAME`` prints the text the graph holds for a playbook. ``--diff
NAME`` and ``--publish NAME`` compare and store the working file
``playbooks/NAME.md`` in the current folder. The publishing script ships
with the unified-agent-memory plugin.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from seed_sales import PLUGIN, memory_plugin_root  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", help="the project they belong to; default: this folder's")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--show", metavar="NAME")
    action.add_argument("--diff", metavar="NAME")
    action.add_argument("--publish", metavar="NAME")
    args = parser.parse_args()
    script = memory_plugin_root() / "skills" / "seed-playbook" / "scripts" / "seed_playbook.py"
    if not script.is_file():
        sys.exit("The installed unified-agent-memory plugin cannot publish playbooks. Update it.")
    project = ["--project", args.project] if args.project else []

    def run(path: Path, flag: str) -> int:
        if not path.is_file():
            sys.exit(f"No playbook file at {path}.")
        return subprocess.run(["uv", "run", "--script", str(script), str(path), flag, *project]).returncode

    if args.show:
        sys.exit(run(PLUGIN / "playbooks" / f"{args.show}.md", "--show"))
    for flag in ("diff", "publish"):
        name = getattr(args, flag)
        if name:
            sys.exit(run(Path.cwd() / "playbooks" / f"{name}.md", f"--{flag}"))
    status = 0
    for path in sorted((PLUGIN / "playbooks").glob("*.md")):
        status = run(path, "--if-absent") or status
    sys.exit(status)


if __name__ == "__main__":
    main()
