"""The schema: several hooks can meet an empty database at the same moment."""

from concurrent.futures import ThreadPoolExecutor
import re

import common
import episodes
import learnings
import pytest
from conftest import ROOT, TEST_DATABASE


class Error(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class Session:
    def __init__(self, *codes):
        self.codes, self.calls = list(codes), 0

    def run(self, statement):
        self.calls += 1
        if self.codes:
            raise Error(self.codes.pop(0))
        return self

    def consume(self):
        return None


DEADLOCK = "Neo.TransientError.Transaction.DeadlockDetected"


def test_a_statement_that_lost_a_race_runs_again(monkeypatch):
    monkeypatch.setattr(common.time, "sleep", lambda seconds: None)
    session = Session(DEADLOCK, DEADLOCK)
    common.create_schema(session, "CREATE CONSTRAINT x")
    assert session.calls == 3
    session = Session(*[DEADLOCK] * 9)
    with pytest.raises(Error):
        common.create_schema(session, "CREATE CONSTRAINT x")
    assert session.calls == 6


def test_another_error_is_raised_at_once():
    session = Session("Neo.ClientError.Schema.ConstraintWithNameAlreadyExists")
    with pytest.raises(Error):
        common.create_schema(session, "CREATE CONSTRAINT x")
    assert session.calls == 1


@pytest.mark.graph
def test_hooks_that_start_together_create_the_schema_once(graph, capsys):
    for row in graph.rows("SHOW CONSTRAINTS YIELD name RETURN name"):
        graph.session.run(f"DROP CONSTRAINT `{row['name']}` IF EXISTS").consume()

    def hook(number):
        with graph.driver.session(database=TEST_DATABASE) as session:
            common._ensure_session_schema(session)
            episodes.ensure_episode_schema(session)
            learnings.ensure_learning_schema(session)

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(hook, range(6)))
    assert "not created" not in capsys.readouterr().err
    names = {r["name"] for r in graph.rows("SHOW CONSTRAINTS YIELD name RETURN name")}
    assert {n for n, *_ in common.SESSION_SCHEMA} | {"uam_learning_id", "uam_observation_id"} <= names


def test_a_hook_looks_at_the_schema_once(monkeypatch):
    """Recall appends the prompt's event for each of its steps."""
    looked = []
    monkeypatch.setattr(common, "_ensure_session_schema", looked.append)
    monkeypatch.setattr(common, "_schema_checked", False)
    session = type("Session", (), {"execute_write": lambda *a, **k: None})()
    for _ in range(2):
        common.append_event(session, "s1", "UserPromptSubmit", {"prompt": "Go on."})
    assert len(looked) == 1


def test_the_env_file_can_set_every_setting():
    read = {name for path in (ROOT / "hooks").glob("*.py")
            for name in re.findall(r"""(?:getenv|number_setting|turned_off)\(\s*"(UAM_\w+)""",
                                   path.read_text())}
    # Where the file is, and what one hook tells the processes it starts.
    outside = {"UAM_ENV_FILE", "UAM_DATA_DIR", "UAM_IN_LLM_SUBPROCESS", "UAM_HARNESS"}
    assert "UAM_MAIL_HOST" in read
    assert read - outside <= set(common.ENV_KEYS)
