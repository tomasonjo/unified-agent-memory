#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["neo4j>=5.26.0"]
# ///
"""Publish a new version of the custom instructions.

``--show`` prints the text in the graph;
``--diff`` shows how it differs from the new text;
``--publish`` stores the new text on ``(:SystemPrompt {name})`` and keeps
the replaced text as ``(:SystemPromptVersion)``, linked with ``REPLACES``.
"""

from __future__ import annotations

import argparse
import difflib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "hooks"))

from common import graph_driver, load_env, neo4j_config  # noqa: E402

CURRENT = "MATCH (p:SystemPrompt {name: $name}) RETURN p.content AS content, p.version AS version"

PUBLISH = """
MERGE (p:SystemPrompt {name: $name})
ON CREATE SET p.created_at = datetime(), p.version = 1
WITH p, p.content AS old, coalesce(p.version, 1) AS version
CALL (p, old, version) {
  WITH p, old, version WHERE old IS NOT NULL
  CREATE (v:SystemPromptVersion {name: p.name, version: version, content: old,
                                 replaced_at: datetime()})
  WITH p, v
  OPTIONAL MATCH (p)-[r:REPLACES]->(earlier:SystemPromptVersion)
  FOREACH (_ IN CASE WHEN earlier IS NULL THEN [] ELSE [1] END |
    CREATE (v)-[:REPLACES]->(earlier) DELETE r)
  CREATE (p)-[:REPLACES]->(v)
}
SET p.content = $content, p.version = version + CASE WHEN old IS NULL THEN 0 ELSE 1 END,
    p.updated_at = datetime()
RETURN p.version AS version
"""


def publish(session, name: str, content: str) -> int:
    return session.execute_write(
        lambda tx: tx.run(PUBLISH, name=name, content=content).single()["version"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", default="default")
    parser.add_argument("--file", default=str(ROOT / "hooks" / "default_system_prompt.md"))
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--show", action="store_true")
    action.add_argument("--diff", action="store_true")
    action.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    content = Path(args.file).read_text(encoding="utf-8").strip()
    load_env()
    with graph_driver(connection_timeout=5.0) as driver:
        with driver.session(database=neo4j_config()[3]) as session:
            record = session.run(CURRENT, name=args.name).single()
            old = (record["content"] or "").strip() if record else ""
            if args.show:
                print(old or f"The graph holds no SystemPrompt {args.name!r}.")
                return 0
            if args.diff:
                diff = difflib.unified_diff(old.splitlines(), content.splitlines(),
                                            "graph", args.file, lineterm="")
                print("\n".join(diff) or "The graph already holds this text.")
                return 0
            if old == content:
                print("The graph already holds this text; nothing published.")
                return 0
            version = publish(session, args.name, content)
            print(f"Published version {version} of SystemPrompt {args.name!r}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
