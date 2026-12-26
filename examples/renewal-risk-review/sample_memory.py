# /// script
# requires-python = ">=3.12,<3.15"
# dependencies = [
#   "langgraph==1.2.19",
#   "langgraph-checkpoint-sqlite==3.1.3",
#   "neo4j>=5.26.0",
#   "litellm>=1.0",
#   "fastembed>=0.4",
#   "detect-secrets>=1.5",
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
"""Gives an empty memory graph the learnings that the example expects.

  NEO4J_DATABASE=<an empty database> uv run sample_memory.py

Each message below is stored as a session of the person who wrote it, and the plugin's learning job reads it, so the
learnings are the job's own words. It stops when the project has learnings already.
"""
from __future__ import annotations

import os
import subprocess
import sys

import memory

SAID = [
    ("hannah@company.com", "For the monthly renewal-risk review, take every subscription whose current term ends in the "
                           "window, monthly ones too, not only the yearly ones."),
    ("hannah@company.com", "Leave the INTERNAL - Sales demo tenant, domain company.com, out of every list of customers. It "
                           "is our own demo account and not a customer."),
    ("daniel@company.com", "A quote needs approval from finance only when its term is longer than 12 months and the "
                           "discount is above 20 percent."),
    ("daniel@company.com", "For finance, a customer that was bought by another customer counts as renewed. Since July 1, "
                           "2026 that holds only when its seats show up in the buyer's next term."),
    ("maria@company.com", "Everyone on the team who reads support tickets for the renewal-risk review should take a "
                          "purchase order or a question about signing as a good sign. The risky tickets say that people "
                          "stopped using the product or that they are looking at another vendor."),
]


def main() -> None:
    os.environ.setdefault("UAM_PROJECT_ID", "renewal-analysis")
    from common import append_event, load_env
    load_env()
    with memory.session() as db:
        if db.run("MATCH (l:Learning {project_id: $project}) RETURN count(l) AS n",
                  project=memory.project()).single()["n"]:
            sys.exit(f"The project {memory.project()} has learnings already, so nothing was changed.")
    job = memory.HOOKS / "extract_learnings.py"
    for number, (user, text) in enumerate(SAID, start=1):
        os.environ["UAM_USER_ID"] = user
        run = f"sample-{number}"
        with memory.session() as db:
            for event, props in (("SessionStart", {"source": "startup"}), ("UserPromptSubmit", {"prompt": text}),
                                 ("Stop", {"last_assistant_message": "Understood."})):
                append_event(db, run, event, {"cwd": os.getcwd(), **props})
        subprocess.run([sys.executable, str(job), "--session", run], check=True)
    with memory.session() as db:
        for row in db.run("MATCH (l:Learning {project_id: $project}) RETURN l.display_id AS id, l.user_id AS by, "
                          "l.statement AS text ORDER BY l.created_at", project=memory.project()):
            print(f"#{row['id']} {row['by']}: {row['text']}")


if __name__ == "__main__":
    main()
