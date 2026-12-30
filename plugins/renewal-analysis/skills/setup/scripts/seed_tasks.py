#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["neo4j>=5.26.0"]
# ///
"""Publish this plugin's tasks to the memory graph.

Each file in the plugin's ``tasks/`` folder is stored only when the project
has no task of that name yet, so instructions the team has revised are left
alone. The publishing script ships with the unified-agent-memory plugin.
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
    args = parser.parse_args()
    script = memory_plugin_root() / "skills" / "seed-task" / "scripts" / "seed_task.py"
    if not script.is_file():
        sys.exit("The installed unified-agent-memory plugin cannot publish tasks. Update it.")
    project = ["--project", args.project] if args.project else []
    status = 0
    for path in sorted((PLUGIN / "tasks").glob("*.md")):
        status = subprocess.run(["uv", "run", "--script", str(script), str(path), "--if-absent",
                                 *project]).returncode or status
    sys.exit(status)


if __name__ == "__main__":
    main()
