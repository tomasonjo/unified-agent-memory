"""The copy of the plugin that the sessions use, so an edit during a run changes nothing.

One thing differs in it. The plugin asks whether a person is at a session, because only a
person may answer a question or approve a draft, and it says no to every `claude -p`. The
scripted people speak through `claude -p`. So in the copy, and only there, a session that the
benchmark marks with BENCHMARK_PERSON counts as attended. The scheduled runs are not marked,
and the plugin in the repository stays strict."""
from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

PERSON = '''

_plugin_attended = attended


def attended():    # added by the benchmark
    return True if os.getenv("BENCHMARK_PERSON") == "1" else _plugin_attended()
'''


def copy_plugin(repository: Path, home: Path) -> Path:
    target = home / f"plugin-{hash_of(repository)}"
    if not target.exists():
        part = home / f".plugin-{os.getpid()}"
        for path in plugin_files(repository):
            (part / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(repository / path, part / path)
        with open(part / "hooks/presence.py", "a") as f:
            f.write(PERSON)
        part.rename(target)
    return target


def plugin_files(repository: Path) -> list[Path]:
    parts = [repository / name for name in (".claude-plugin", "hooks", "mcp", "skills")]
    files = [path for part in parts for path in part.rglob("*") if path.is_file()]
    return sorted(path.relative_to(repository) for path in [*files, repository / "mcp.json"]
                  if "__pycache__" not in path.parts and path.name != ".DS_Store")


def hash_of(repository: Path) -> str:
    digest = hashlib.sha256()
    for path in plugin_files(repository):
        digest.update(str(path).encode() + (repository / path).read_bytes())
    return digest.hexdigest()[:10]
