"""A lease lets one background worker at a time work on a node.

Sessions end and start at any moment, so two workers of the same job can
start together. The lease is a pair of properties on the node the job is
about (the session, the project, the person, the task), named after the
job, so jobs do not wait for each other::

    learning_lease_owner, learning_lease_until

A worker that dies leaves its lease behind, and it runs out by itself. A
worker that is slower than its lease has to find out before it writes:
``check`` runs first in the transaction and raises ``Stale`` when another
worker has the lease by then.
"""

from __future__ import annotations

import os
import socket
import sys
import uuid

KEYS = {"Session": "session_id", "Project": "id", "User": "user_id", "Task": "key"}

# Neo4j holds the lock that a SET takes until the transaction ends, even
# when the statement removes the property again. So each statement locks
# the node before it reads the lease, and leaves nothing to clean up.
_LOCKED = """
MATCH (n:__LABEL__ {__KEY__: $key})
SET n._uam_lock = true
REMOVE n._uam_lock
WITH n
"""

ACQUIRE = _LOCKED + """
WITH n, (n.__JOB___lease_owner IS NULL OR n.__JOB___lease_owner = $owner
         OR n.__JOB___lease_until IS NULL OR n.__JOB___lease_until < datetime()) AS free
FOREACH (_ IN CASE WHEN free THEN [1] ELSE [] END |
    SET n.__JOB___lease_owner = $owner,
        n.__JOB___lease_until = datetime() + duration({seconds: $seconds})
)
RETURN free
"""

RELEASE = _LOCKED + """
WHERE n.__JOB___lease_owner = $owner
REMOVE n.__JOB___lease_owner, n.__JOB___lease_until
"""

CHECK = _LOCKED + """
RETURN coalesce(n.__JOB___lease_owner = $owner
                AND n.__JOB___lease_until > datetime(), false) AS held
"""


class Stale(RuntimeError):
    """Another worker made progress; this result must not be committed."""


class Lease:
    """``job``'s lease on one node, for this worker."""

    def __init__(self, db, job: str, label: str, key: str, seconds: int = 900):
        self.db, self.job, self.label, self.key, self.seconds = db, job, label, key, seconds
        self.owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

    def _run(self, tx, cypher: str, **params) -> list[dict]:
        cypher = (cypher.replace("__LABEL__", self.label).replace("__KEY__", KEYS[self.label])
                  .replace("__JOB__", self.job))
        return tx.run(cypher, key=self.key, owner=self.owner, **params).data()

    def acquire(self) -> bool:
        """Take the lease, or renew it. False when another worker has it."""
        rows = self.db.execute_write(self._run, ACQUIRE, seconds=self.seconds)
        return bool(rows and rows[0]["free"])

    def release(self) -> None:
        try:
            self.db.execute_write(self._run, RELEASE)
        except Exception as exc:  # it runs out by itself
            print(f"[{self.job}] {self.key} lease release failed: {exc}", file=sys.stderr)

    def check(self, tx) -> None:
        """Lock the node until ``tx`` ends, or raise ``Stale``."""
        rows = self._run(tx, CHECK)
        if not rows or not rows[0]["held"]:
            raise Stale("the lease expired or passed to another worker")
