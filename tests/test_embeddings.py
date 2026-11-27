"""Which embedding model the plugin uses, without loading one."""

from __future__ import annotations

import sys
import types

import pytest

import llm


@pytest.mark.parametrize("value, model, ready", [
    (None, "local/BAAI/bge-small-en-v1.5", True),
    ("", "local/BAAI/bge-small-en-v1.5", True),
    ("local", "local/BAAI/bge-small-en-v1.5", True),
    ("local/BAAI/bge-base-en-v1.5", "local/BAAI/bge-base-en-v1.5", True),
    ("openai/text-embedding-3-small", "openai/text-embedding-3-small", True),
    ("gemini/text-embedding-004", "gemini/text-embedding-004", True),
    ("off", "", False),
    ("none", "", False),
])
def test_the_local_model_is_the_default_and_a_provider_model_replaces_it(
        monkeypatch, value, model, ready):
    if value is None:
        monkeypatch.delenv("UAM_EMBEDDING_MODEL", raising=False)
    else:
        monkeypatch.setenv("UAM_EMBEDDING_MODEL", value)
    assert (llm.embedding_model(), llm.embeddings_ready()) == (model, ready)


def test_a_local_model_runs_on_this_machine_and_any_other_goes_to_litellm(monkeypatch):
    calls = []
    monkeypatch.setattr(llm, "_embed_local",
                        lambda name, texts: calls.append(("local", name)) or [[0.0]])

    def embedding(model, input, timeout):
        calls.append(("litellm", model))
        return types.SimpleNamespace(data=[{"embedding": [1, 2]} for _ in input])

    monkeypatch.setitem(sys.modules, "litellm", types.SimpleNamespace(embedding=embedding))
    monkeypatch.delenv("UAM_EMBEDDING_MODEL", raising=False)
    assert llm.embed_texts(["a"]) == [[0.0]]
    monkeypatch.setenv("UAM_EMBEDDING_MODEL", "openai/text-embedding-3-small")
    assert llm.embed_texts(["a", "b"]) == [[1.0, 2.0], [1.0, 2.0]]
    assert calls == [("local", "BAAI/bge-small-en-v1.5"),
                     ("litellm", "openai/text-embedding-3-small")]
