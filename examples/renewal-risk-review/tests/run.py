# /// script
# requires-python = ">=3.12,<3.15"
# dependencies = [
#   "langgraph==1.2.19",
#   "langgraph-checkpoint-sqlite==3.1.3",
#   "neo4j>=5.26.0",
#   "litellm>=1.0",
#   "fastembed>=0.4",
#   "detect-secrets>=1.5",
#   "pytest>=8",
# ]
#
# [tool.uv]
# constraint-dependencies = [
#   "aiosqlite==0.22.1",
#   "distro==1.9.0",
#   "httpcore2==2.16.0",
#   "httpx2==2.16.0",
#   "jsonpatch==1.41",
#   "jsonpointer==3.8",
#   "langchain-core==1.7.4",
#   "langchain-protocol==0.0.20",
#   "langgraph-checkpoint==4.3.1",
#   "langgraph-prebuilt==1.1.1",
#   "langgraph-sdk==0.4.11",
#   "langsmith==0.14.17",
#   "orjson==3.13.0",
#   "ormsgpack==1.13.0",
#   "requests-toolbelt==1.0.0",
#   "sqlite-vec==0.1.9",
#   "truststore==0.10.5",
#   "uuid-utils==0.19.0",
#   "websockets==17.4",
#   "xxhash==4.0.2",
#   "zstandard==0.25.0",
# ]
# ///
"""Runs the tests of this folder: uv run --script tests/run.py [pytest options]"""
import sys
from pathlib import Path

import pytest

sys.exit(pytest.main(["-q", "-p", "no:cacheprovider", str(Path(__file__).parent), *sys.argv[1:]]))
