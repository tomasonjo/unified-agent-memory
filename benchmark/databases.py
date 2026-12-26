"""The databases that the graph setups may empty: their own, and no other. And the prepared
memories that two flows start with.

On a server with several databases the benchmark creates uambench1, uambench2 and so on. On
one that has only a single database (Neo4j Community), BENCH_DATABASE has to name it. Either
way a database is only emptied when it holds nothing yet or carries the benchmark's mark."""
from __future__ import annotations

import collections
import json
from datetime import datetime, timezone
from pathlib import Path

MARK = "BenchmarkDatabase"


class NotOurs(Exception):
    pass


def ensure(driver, name: str) -> None:
    from neo4j.exceptions import Neo4jError
    with driver.session(database="system") as system:
        if system.run("SHOW DATABASES YIELD name WHERE name = $name RETURN name", name=name).data():
            return
        try:
            system.run(f"CREATE DATABASE `{name}` IF NOT EXISTS WAIT").consume()
        except Neo4jError as error:
            raise NotOurs(f"This server cannot create the database {name} ({error.message}). Name an empty database in "
                          "BENCH_DATABASE.") from None


def check_ours(db, name: str) -> None:
    if db.run(f"MATCH (m:{MARK}) RETURN count(m) AS n").single()["n"]:
        return
    if db.run("MATCH (n) RETURN count(n) AS n").single()["n"]:
        raise NotOurs(f"The database {name} holds data that the benchmark did not write, so it is left alone. Name an empty "
                      "database in BENCH_DATABASE.")
    db.run(f"CREATE (:{MARK} {{note: 'The benchmark of unified-agent-memory empties this database.'}})").consume()


def empty(driver, name: str) -> None:
    with driver.session(database=name) as db:
        check_ours(db, name)
        db.run(f"MATCH (n) WHERE NOT n:{MARK} CALL (n) {{ DETACH DELETE n }} IN TRANSACTIONS OF 5000 ROWS").consume()
        for row in db.run("SHOW CONSTRAINTS YIELD name").data():
            db.run(f"DROP CONSTRAINT `{row['name']}` IF EXISTS").consume()
        for row in db.run("SHOW INDEXES YIELD name, type WHERE type <> 'LOOKUP'").data():
            db.run(f"DROP INDEX `{row['name']}` IF EXISTS").consume()


def prepare_schema(db) -> None:
    import episodes
    import extract_learnings
    import maintain
    extract_learnings._prepare_schema(db)
    episodes.ensure_retrieval_indexes(db, True)
    maintain._prepare_schema(db)


def load_store(db, path: Path) -> None:
    """Loads a prepared memory. The file holds the graph as the plugin's own writer left it,
    without vectors; they are computed here, by the plugin's local embedding model."""
    import llm
    store = json.loads(path.read_text())
    # Dates in the flow's world (when something was said) stay. The dates of the days on which
    # the store was built move to today, or the plugin would take its upkeep as long overdue.
    stamps = [datetime.fromisoformat(v["datetime"][:19] + "+00:00")
              for _, props in store["nodes"] for v in props.values() if isinstance(v, dict) and "datetime" in v]
    late = datetime.now(timezone.utc) - max(stamps)
    built_from = store["built_from"]

    def value(v):
        if not isinstance(v, dict):
            return v
        if "date" in v:
            return datetime.fromisoformat(v["date"]).date()
        at = datetime.fromisoformat(v["datetime"][:26] + "+00:00")
        return at + late if v["datetime"] >= built_from else at

    nodes = [(labels, {k: value(v) for k, v in props.items()}) for labels, props in store["nodes"]]
    texts = [(props, "embedding", props["statement"]) for labels, props in nodes if "Learning" in labels]
    for labels, props in nodes:
        if "TaskPattern" in labels:
            texts.append((props, "name_embedding", props["name"]))
            if props.get("requests"):
                texts.append((props, "request_embedding", "\n".join([props["name"], *props["requests"]])))
    for (props, field, _), vector in zip(texts, llm.embed_texts([text for *_, text in texts])):
        props[field] = vector

    by_labels = collections.defaultdict(list)
    for number, (labels, props) in enumerate(nodes):
        by_labels[":".join(labels)].append({"number": number, "props": props})
    ids = {}
    for labels, rows in by_labels.items():
        for row in db.run(f"UNWIND $rows AS row CREATE (n:{labels}) SET n = row.props "
                          "RETURN row.number AS number, elementId(n) AS id", rows=rows):
            ids[row["number"]] = row["id"]
    for kind, rows in store["relationships"]:
        rows = [{"a": ids[a], "b": ids[b], "props": {k: value(v) for k, v in more[0].items()} if more else {}}
                for a, b, *more in rows]
        db.run("UNWIND $rows AS row MATCH (a) WHERE elementId(a) = row.a MATCH (b) WHERE elementId(b) = row.b "
               f"CREATE (a)-[r:{kind}]->(b) SET r = row.props", rows=rows).consume()
    db.run("CALL db.awaitIndexes(120)").consume()
