#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["neo4j>=5.26.0"]
# ///
"""Load the book's sample sales data into the sales database.

The generator, ``examples/sales-data/seed_sales_data.py``, ships with the
unified-agent-memory plugin. This script finds it, takes the connection
from the memory plugin's settings, and runs it against the database named
with ``--database``. Loading needs a user that can write, and the sales
plugin's own user should only read, so the two differ on purpose.

Exported ``NEO4J_URI``, ``NEO4J_USERNAME`` and ``NEO4J_PASSWORD`` win over
the memory plugin's settings, for sales data on another server. No
password is printed.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[3]
SEED = Path("examples") / "sales-data" / "seed_sales_data.py"


def version_key(folder: Path) -> tuple:
    return tuple(int(part) for part in re.findall(r"\d+", folder.name))


def memory_plugin_root() -> Path:
    """The unified-agent-memory folder beside this plugin.

    In a checkout this plugin sits in ``plugins/`` of that repository. An
    installed copy sits beside the installed memory plugin, one folder per
    version. ``UAM_PLUGIN_ROOT`` names the folder outright.
    """
    override = os.getenv("UAM_PLUGIN_ROOT")
    candidates = [Path(override).expanduser()] if override else []
    candidates.append(PLUGIN.parents[1])
    installed = PLUGIN.parents[1] / "unified-agent-memory"
    if installed.is_dir():
        candidates.extend(sorted(installed.iterdir(), key=version_key, reverse=True))
    for folder in candidates:
        if (folder / SEED).is_file() and (folder / "hooks" / "common.py").is_file():
            return folder
    sys.exit(
        "Cannot find the unified-agent-memory plugin beside this one. "
        "Install it, or set UAM_PLUGIN_ROOT to its folder."
    )


def database_exists(name: str) -> bool | None:
    from common import graph_driver

    try:
        with graph_driver() as driver, driver.session(database="system") as session:
            rows = session.run("SHOW DATABASES YIELD name RETURN collect(name) AS names").single()
            return name in rows["names"]
    except Exception as error:
        print(f"Could not list databases: {type(error).__name__}")
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--database", default="sales", help="the database to load into")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="generate and verify without writing")
    mode.add_argument("--check", action="store_true", help="print the book's numbers from the database")
    parser.add_argument("--reset", action="store_true", help="delete earlier seed data before loading")
    args = parser.parse_args()

    root = memory_plugin_root()
    sys.path.insert(0, str(root / "hooks"))
    from common import load_env, neo4j_config

    load_env()
    uri, user, _, memory_database = neo4j_config()
    print(f"Server {uri}, user {user}, database {args.database}", flush=True)

    if not args.dry_run:
        if args.database == memory_database:
            print(f"Note: {args.database} is also the memory database. A separate one is cleaner.", flush=True)
        if database_exists(args.database) is False:
            sys.exit(
                f"Database {args.database} does not exist. Create it first, or pass "
                "--database with one that exists."
            )

    command = ["uv", "run", "--script", str(root / SEED), "--database", args.database]
    command += [flag for flag, on in (("--dry-run", args.dry_run), ("--check", args.check), ("--reset", args.reset)) if on]
    sys.exit(subprocess.run(command, env=os.environ.copy()).returncode)


if __name__ == "__main__":
    main()
