#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["neo4j>=5.26.0"]
# ///
"""Report whether this machine is ready for Unified Agent Memory.

Prints one line per check, ``ok``, ``warn`` or ``FAIL``, and exits 1 when a
check failed. It reads the connection the hooks read and never prints a
password or a key: a setting is reported as set or not set.

``--mail`` also logs in to the mail account that scheduled runs report from.
It sends nothing.

``--session ID`` also counts the events captured for that session, which
shows whether the capture hook is writing.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "hooks"))

from common import (  # noqa: E402
    _parse_env_file,
    env_file_path,
    graph_driver,
    load_env,
    neo4j_config,
    user_id,
)
import notices  # noqa: E402

CONNECTION_KEYS = ("NEO4J_URI", "NEO4J_USERNAME", "NEO4J_PASSWORD", "NEO4J_DATABASE")
SALES_LABELS = ("Customer", "Subscription", "Payment", "Opportunity")

failed = False


def report(status: str, text: str) -> None:
    global failed
    failed = failed or status == "FAIL"
    print(f"{status:<5}{text}")


def check_settings() -> None:
    path = env_file_path()
    existed = path.exists()
    exported = {key for key in CONNECTION_KEYS if os.getenv(key)}
    load_env()
    if not existed:
        report("warn", f"created {path} as a template; every setting is still a default")
    in_file = set(_parse_env_file(path))
    for key in CONNECTION_KEYS:
        if key in exported:
            report("ok", f"{key} is exported in the environment")
        elif key in in_file:
            report("ok", f"{key} is set in {path}")
        else:
            report("warn", f"{key} is not set; the hooks use their default")


def check_graph(session_id: str | None) -> None:
    uri, user, _, database = neo4j_config()
    try:
        driver = graph_driver()
    except Exception as error:
        report("FAIL", f"cannot connect to {uri} as {user}: {type(error).__name__}")
        return
    report("ok", f"connected to {uri} as {user}")
    with driver:
        try:
            with driver.session(database=database) as session:
                session.run("RETURN 1").consume()
                report("ok", f"database {database} answers")
                check_contents(session, database, session_id)
        except Exception as error:
            report("FAIL", f"database {database} does not answer: {type(error).__name__}")


def check_contents(session, database: str, session_id: str | None) -> None:
    meta = session.run(
        "SHOW PROCEDURES YIELD name WHERE name STARTS WITH 'apoc.meta' RETURN count(*) AS found"
    ).single()["found"]
    if meta:
        report("ok", "APOC meta procedures are installed")
    else:
        report("warn", "APOC meta procedures are missing; the memory server's graph tools need them")

    labels = {row["label"] for row in session.run("CALL db.labels() YIELD label RETURN label")}
    shared = sorted(labels.intersection(SALES_LABELS))
    if shared:
        report("warn", f"database {database} also holds sales data ({', '.join(shared)}); memory works better alone")

    prompt = session.run(
        "MATCH (p:SystemPrompt {name: 'default'}) RETURN coalesce(p.version, 1) AS version"
    ).single()
    if prompt:
        report("ok", f"standing instructions are in the graph, version {prompt['version']}")
    else:
        report("warn", "no standing instructions in the graph yet; the next session start seeds them")

    totals = session.run(
        "MATCH (e:SessionEvent) RETURN count(e) AS events, count(DISTINCT e.session_id) AS sessions"
    ).single()
    if totals["events"]:
        report("ok", f"{totals['events']} events captured across {totals['sessions']} sessions")
    else:
        report("warn", "no events captured yet")

    if session_id:
        found = session.run(
            "MATCH (e:SessionEvent {session_id: $id}) RETURN count(e) AS events", id=session_id
        ).single()["events"]
        if found:
            report("ok", f"this session has {found} captured events")
        else:
            report("FAIL", "this session has no captured events; the capture hook is not writing")


def check_background_llm() -> None:
    backend = os.getenv("UAM_LLM_BACKEND", "claude-cli")
    if backend != "claude-cli":
        report("ok", f"background jobs use the {backend} backend")
    elif shutil.which("claude"):
        report("ok", "background jobs use the claude CLI, which is on the PATH")
    else:
        report("warn", "background jobs use the claude CLI, which is not on the PATH")


def check_mail(login: bool) -> None:
    """The account that scheduled runs report from. Nothing is sent."""
    try:
        account = notices.account()
    except notices.Settings as error:
        report("FAIL", f"mail from scheduled runs: {error}")
        return
    if account is None:
        report("ok", "no mail account is set; reports of scheduled runs wait for the next session")
        return
    report("ok", f"scheduled runs report by mail through {account.host}, port {account.port}")
    if account.sender.lower() == account.to.lower():
        report("warn", "UAM_MAIL_FROM and UAM_MAIL_TO are the same address; give the agent an account of its own")
    elif account.sender.lower() == user_id().lower():
        report("warn", "UAM_MAIL_FROM is your own address; give the agent an account of its own")
    if account.to.lower() != user_id().lower():
        report("warn", "UAM_MAIL_TO is not the address of the memory user; mails leave out what only that user may read")
    if account.user and not account.password:
        report("warn", "UAM_MAIL_USER is set and UAM_MAIL_PASSWORD is not")
    if not login:
        return
    try:
        notices.connect(account).quit()
    except Exception as error:
        report("FAIL", f"mail account: {notices.describe(error)}")
    else:
        report("ok", "the mail server accepts the login; nothing was sent")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--session", help="also count the events captured for this session id")
    parser.add_argument("--mail", action="store_true", help="also log in to the mail account; sends nothing")
    args = parser.parse_args()
    check_settings()
    check_graph(args.session)
    check_background_llm()
    check_mail(args.mail)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
