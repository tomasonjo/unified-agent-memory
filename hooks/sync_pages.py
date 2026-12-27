#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11,<3.15"
# dependencies = [
#   "neo4j>=5.26.0",
#   "litellm>=1.0",
#   "fastembed>=0.4",
#   "detect-secrets>=1.5",
# ]
# ///
"""Bring a project's memory up to date with the team's wiki.

  uv run --script hooks/sync_pages.py <folder>

Start it once a day, before the scheduled runs that use the memory. It reads
the pages of the spaces that ``wiki.toml`` lists (``hooks/pages.py``), makes
one model call for each page with a changed section and one for each
statement it found, and prints a report. With the plugin's mail account set,
the report goes out as one mail to ``UAM_MAIL_TO``. A day without a change
makes no model call, and sends nothing.

A page waits, and is tried again by the next sync, when its last editor is
none of the space's editors, when a rule in it starts on a later day, or when
the model did not answer. The other pages go on. ``--today`` sets the day
for a trial with older pages.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

HOOK_DIR = Path(__file__).resolve().parent
if str(HOOK_DIR) not in sys.path:
    sys.path.insert(0, str(HOOK_DIR))

import episodes  # noqa: E402
import extract_memory as em  # noqa: E402
import learnings  # noqa: E402
import pages  # noqa: E402
import questions  # noqa: E402
from common import append_event, load_env, project_id, user_id  # noqa: E402

READ_TOKENS = 6_000
CHECK_TOKENS = 1_000
CALLS = 4  # model calls at the same time


def _complete(messages, max_tokens: int) -> str:
    from llm import llm_complete

    return llm_complete(messages, max_tokens=max_tokens)


def ask_model(instructions: str, text: str, max_tokens: int) -> dict:
    return em.parse_response(_complete(
        [{"role": "system", "content": instructions}, {"role": "user", "content": text}],
        max_tokens))


@dataclass
class Reading:
    """What the model found on one page, after the checks in code."""

    page: pages.Page
    proposals: list[learnings.Proposal] = field(default_factory=list)
    starts: dict[int, date | None] = field(default_factory=dict)
    dropped: list[str] = field(default_factory=list)
    silent: list[str] = field(default_factory=list)  # changed sections that taught nothing


class Sync:
    def __init__(self, db, project: str, user: str, today: date):
        self.db, self.project, self.user, self.today = db, project, user, today
        self.run = episodes.reader(db)
        self.session_id = f"wiki-sync-{today.isoformat()}-{uuid.uuid4().hex[:8]}"
        self.pool = ThreadPoolExecutor(CALLS)
        self.started = False
        self.report: list[str] = []

    def start(self) -> None:
        """The sync's own session, which its learnings and questions belong
        to. A day without a change leaves none."""
        if not self.started:
            append_event(self.db, self.session_id, "SessionStart",
                         {"source": "startup", "cwd": os.getcwd()})
            self.started = True

    def pages(self, folder: Path) -> list[pages.Page]:
        found = []
        for space in pages.spaces(folder).values():
            files = sorted((folder / space.name).glob("*.md"))
            if not files:
                raise pages.Refused(f"the space {space.name} has no pages. Nothing was changed.")
            for path in files:
                try:
                    found.append(pages.read_page(path, space, self.project))
                except pages.Refused as exc:
                    raise pages.Refused(f"{space.name}/{path.name}: {exc}. Nothing was changed.") from exc
        return found

    def changed(self, page: pages.Page) -> set[str] | None:
        """The sections to read, or None when memory knows this version."""
        stored = pages.current(self.run, page.id)
        known = stored is not None and not stored["gone"]
        changed = {s.id for s in page.sections} - set(stored["sections"] if known else [])
        same = known and not changed and page.number == stored["version"]
        return None if same else changed

    def read(self, page: pages.Page, changed: set[str]) -> Reading:
        """What the changed sections state. An answer that breaks a rule is
        asked for once more, and the second one counts when it breaks fewer."""
        found = Reading(page)
        if not changed:
            return found
        text = pages.read_input(page, changed)
        if len(text) > pages.PAGE_CHARS:
            raise ValueError("the page is too long to read in one call")
        note = ""
        for _ in range(2):
            raw = ask_model(pages.READ_INSTRUCTIONS, text + note, READ_TOKENS).get("learnings")
            if not isinstance(raw, list):
                raise ValueError("learnings must be a list")
            answer = Reading(page)
            for position, item in enumerate(raw[:pages.MAX_LEARNINGS], start=1):
                proposal, first, why = pages.check_statement(item, position, page, changed)
                if proposal is None:
                    answer.dropped.append(f"statement {position} was left out ({why})")
                    continue
                answer.proposals.append(proposal)
                answer.starts[position] = first
            # An omission is the one mistake that nothing after this can see.
            read = {p.evidence[0].event_id for p in answer.proposals}
            answer.silent = [s.heading for s in page.sections if s.id in changed and s.id not in read]
            if not note or len(answer.dropped) < len(found.dropped):
                found = answer
            if not found.dropped:
                break
            note = "\n\nAn earlier answer broke the rules: " + "; ".join(found.dropped) + "."
        return found

    def check(self, page: pages.Page, proposals: list, near: list[list[dict]]) -> list:
        """How each statement relates to memory. A claimed conflict replaces a
        learning or asks a person, so the maintenance pass's model looks at
        the two statements once more, alone."""
        from maintain import _pass_model

        verdicts = list(self.pool.map(lambda pair: pages.parse_verdict(ask_model(
            pages.CHECK_INSTRUCTIONS, pages.check_input(pair[0], page, pair[1]), CHECK_TOKENS)),
            zip(proposals, near)))
        claimed = [(verdict, proposal, target)
                   for verdict, proposal, stored in zip(verdicts, proposals, near)
                   for target in stored
                   if verdict.relation == "conflicts" and target["display_id"] == verdict.target]
        with _pass_model():
            answers = list(self.pool.map(lambda c: pages.contradict(ask_model(
                pages.CONFLICT_INSTRUCTIONS, pages.conflict_input(c[1], c[2]), CHECK_TOKENS)), claimed))
            for (verdict, _, _), holds in zip(claimed, answers):
                if not holds:
                    verdict.relation, verdict.target = "new", None
            # A page that changes a rule is sometimes read as two statements,
            # the rule and its reverse.
            first: dict[str, object] = {}
            for verdict, proposal in zip(verdicts, proposals):
                if verdict.relation != "conflicts":
                    continue
                earlier = first.setdefault(verdict.target, proposal)
                if earlier is not proposal and pages.repeats(ask_model(
                        pages.CONFLICT_INSTRUCTIONS,
                        pages.conflict_input(proposal, {"statement": earlier.statement}), CHECK_TOKENS)):
                    verdict.relation = "repeats"
        return verdicts

    def write(self, found: Reading) -> None:
        """Compare what a page states with memory, and store it."""
        page = found.page
        vectors = em._embeddings([p.statement for p in found.proposals]) if found.proposals else None
        near = []
        for index, proposal in enumerate(found.proposals):
            proposal.embedding = vectors[index] if vectors else None
            near.append(pages.closest(self.run, proposal, self.project))
        verdicts = self.check(page, found.proposals, near)
        kept = [i for i, verdict in enumerate(verdicts) if verdict.relation != "repeats"]
        found.proposals, verdicts, near = ([rows[i] for i in kept]
                                           for rows in (found.proposals, verdicts, near))
        decisions = [pages.decide(proposal, verdict, stored, page, found.starts[proposal.position])
                     for proposal, verdict, stored in zip(found.proposals, verdicts, near)]
        left_out = found.dropped + [f"statement {d.proposal.position} was left out (unsafe)"
                                    for d in decisions if d.action == "drop"]
        if found.silent:
            left_out.append("nothing was taken from: " + ", ".join(f"“{s}”" for s in found.silent))
        resolver = learnings.TaskResolver(self.run, em._embeddings)
        tasks = {d.proposal.position: resolver.resolve(d.proposal.task)
                 for d in decisions if d.action != "drop" and d.proposal.task}
        self.start()
        change = self.db.execute_write(
            lambda tx: pages.store(tx, page, decisions, found.starts, tasks, project=self.project,
                                   session_id=self.session_id,
                                   run_id=f"prun:{page.id}:{page.number}:{uuid.uuid4().hex[:8]}"))
        self.report.append("\n".join([f"{page.name}, edited by {page.edited_by}:",
                                      *(f"- {line}" for line in (change.lines + left_out)
                                        or ["nothing new"])]))

    def waits(self, page: pages.Page, why: object) -> None:
        self.report.append(f"{page.name}, waits: {why}")

    def sync(self, folder: Path) -> str:
        found = self.pages(folder)
        known = {row["id"]: row for row in self.run(pages.KNOWN_PAGES, project=self.project)}
        reading = []
        for page in found:
            changed = self.changed(page)
            if changed is None:
                continue
            if page.edited_by not in page.space.editors:
                self.waits(page, f"{page.edited_by} is no editor of the space {page.space.name}.")
                continue
            reading.append((page, self.pool.submit(self.read, page, changed)))
        for page, answer in reading:
            try:
                read = answer.result()
                later = max((d for d in read.starts.values() if d), default=self.today)
                if later > self.today:
                    self.waits(page, f"a rule in it starts on {later}.")
                    continue
                self.write(read)
            except Exception as exc:
                self.waits(page, exc)
        for key in sorted(set(known) - {page.id for page in found}):
            self.start()
            lines = self.db.execute_write(pages.remove, key, known[key]["title"],
                                          self.today.isoformat())
            self.report.append("\n".join([f"“{known[key]['title']}” is no longer in the wiki.",
                                          *(f"- {line}" for line in lines)]))
        if self.run(pages.DOUBTED, project=self.project, served=pages.serving.SERVED):
            self.start()
            new = self.db.execute_write(pages.ask_owners, self.project, self.session_id, self.user)
            self.report += [f"{q['question']}, for {q['owner']}: {q['text']}" for q in new]
        text = "\n\n".join(self.report)
        if self.started:
            append_event(self.db, self.session_id, "Stop",
                         {"cwd": os.getcwd(), "last_assistant_message": text or "Nothing changed."})
        return text


def mail(text: str, today: date) -> None:
    """One-way mail from the agent's own account, when one is set."""
    import notices

    account = notices.account()
    if account is None:
        return
    body = (notices.unlinked(text) + "\n\nTo answer a question, start a session in Claude Code, on "
            "your computer or through Remote Control. Replies to this mail are not read.")
    try:
        notices.send(account, notices.message(
            account, f"Wiki pages, {today}", body, f"<{uuid.uuid4().hex}@wiki-sync>"))
    except Exception as exc:
        print(f"The mail was not sent: {notices.describe(exc)}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--today", type=date.fromisoformat, default=date.today())
    args = parser.parse_args()
    load_env()
    from llm import embeddings_ready

    with em.worker_session() as db:
        episodes.ensure_episode_schema(db)
        learnings.ensure_learning_schema(db, embeddings_ready())
        questions.ensure_schema(db)
        pages.ensure_schema(db)
        try:
            text = Sync(db, project_id(), user_id(), args.today).sync(args.folder)
        except pages.Refused as exc:
            print(exc, file=sys.stderr)
            return 1
    print(text or "No page changed.")
    if text:
        mail(text, args.today)
    return 0


if __name__ == "__main__":
    sys.exit(main())
