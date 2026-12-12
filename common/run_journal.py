"""Persist owner-scoped research runs and their SSE replay events."""

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import uuid4

from psycopg import AsyncConnection, AsyncCursor, OperationalError
from psycopg.abc import Params
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

_RUN_FIELDS = "owner, run_id, thread_id, payload, status, cancel_requested, event_seq"
_Update = tuple[int, tuple[str, ...]] | None
_RUNNABLE = """status IN ('queued', 'running')
    AND (status = 'queued' OR lease_until <= clock_timestamp())"""
_ACTIVE_ATTEMPT = """owner = %(owner)s AND run_id = %(run_id)s AND attempt = %(attempt)s
    AND status = 'running' AND lease_until > clock_timestamp()"""
# Advance from the original cadence and fold missed occurrences into one run.
_NEXT_PROJECT_RUN = """next_run_at + repeat_days * interval '24 hours' * (
    floor(extract(epoch FROM statement_timestamp() - next_run_at) / (repeat_days * 86400)) + 1
)"""
_FINISH_STATUSES = {
    "awaiting_approval",
    "completed",
    "failed",
    "cancelled",
    "insufficient_evidence",
}


def project_run_id(workspace_id: str, task_id: str) -> str:
    return f"workspace:{workspace_id}:{task_id}"


@dataclass(frozen=True)
class RunRecord:
    owner: str
    run_id: str
    thread_id: str
    payload: dict[str, Any]
    status: str
    cancel_requested: bool
    event_seq: int


class RunJournal:
    """Persistent run transitions on an application-owned PostgreSQL pool."""

    def __init__(self, dsn: str, *, lease_seconds: float = 30) -> None:
        self._dsn = dsn
        self._lease_seconds = lease_seconds
        self._pool: AsyncConnectionPool[AsyncConnection[DictRow]] | None = None
        self._subscribers: dict[tuple[str, str], set[asyncio.Queue[_Update]]] = {}

    async def setup(self) -> None:
        if self._pool is not None:
            return
        connect_timeout = (
            conninfo_to_dict(self._dsn).get("connect_timeout")
            or os.getenv("PGCONNECT_TIMEOUT")
            or "3"
        )
        pool = AsyncConnectionPool(
            self._dsn,
            kwargs={
                "autocommit": True,
                "connect_timeout": connect_timeout,
                "prepare_threshold": 0,
                "row_factory": dict_row,
            },
            min_size=1,
            max_size=4,
            timeout=5,
            open=False,
            check=AsyncConnectionPool.check_connection,
        )
        try:
            await pool.open(wait=True)
            async with pool.connection() as connection, connection.transaction():
                await connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtext('weaver_run_journal'))"
                )
                await connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS weaver_runs (
                        owner TEXT NOT NULL,
                        run_id TEXT NOT NULL,
                        thread_id TEXT NOT NULL UNIQUE,
                        payload JSONB NOT NULL,
                        status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN (
                            'queued', 'running', 'awaiting_approval', 'completed', 'failed',
                            'cancelled', 'insufficient_evidence'
                        )),
                        cancel_requested BOOLEAN NOT NULL DEFAULT FALSE,
                        attempt TEXT,
                        lease_until TIMESTAMPTZ,
                        event_seq BIGINT NOT NULL DEFAULT 0,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                        PRIMARY KEY (owner, run_id)
                    );
                    CREATE INDEX IF NOT EXISTS weaver_runs_runnable
                        ON weaver_runs (created_at, owner, run_id)
                        WHERE status IN ('queued', 'running');
                    CREATE INDEX IF NOT EXISTS weaver_runs_workspace
                        ON weaver_runs (owner, (payload->>'workspace_id'), created_at DESC)
                        WHERE payload ? 'project_task';
                    CREATE INDEX IF NOT EXISTS weaver_runs_conversation
                        ON weaver_runs (owner, (payload->'request'->>'conversation_id'), created_at DESC)
                        WHERE status = 'completed' AND payload->'request'->>'conversation_id' IS NOT NULL;
                    CREATE TABLE IF NOT EXISTS weaver_run_events (
                        owner TEXT NOT NULL,
                        run_id TEXT NOT NULL,
                        seq BIGINT NOT NULL,
                        raw_line TEXT NOT NULL,
                        PRIMARY KEY (owner, run_id, seq),
                        FOREIGN KEY (owner, run_id) REFERENCES weaver_runs (owner, run_id)
                            ON DELETE CASCADE
                    );
                    CREATE TABLE IF NOT EXISTS weaver_project_schedules (
                        owner TEXT NOT NULL,
                        workspace_id TEXT NOT NULL,
                        id TEXT NOT NULL,
                        task JSONB NOT NULL,
                        repeat_days SMALLINT NOT NULL CHECK (repeat_days IN (1, 7)),
                        next_run_at TIMESTAMPTZ NOT NULL,
                        enabled BOOLEAN NOT NULL DEFAULT TRUE,
                        last_task_id TEXT,
                        PRIMARY KEY (owner, workspace_id, id)
                    );
                    CREATE INDEX IF NOT EXISTS weaver_project_schedules_due
                        ON weaver_project_schedules (next_run_at) WHERE enabled;
                    """,
                    prepare=False,
                )
        except BaseException:
            await pool.close()
            raise
        self._pool = pool

    async def close(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            await pool.close()

    @property
    def pool(self) -> AsyncConnectionPool[AsyncConnection[DictRow]]:
        if self._pool is None:
            raise RuntimeError("Run journal is closed")
        return self._pool

    async def is_ready(self) -> bool:
        try:
            # Checkout includes a round trip via the pool's connection check.
            async with asyncio.timeout(2), self.pool.connection():
                return True
        except (OperationalError, TimeoutError):
            return False

    @asynccontextmanager
    async def _query(
        self, query: str, params: Params | None = None
    ) -> AsyncIterator[AsyncCursor[DictRow]]:
        async with self.pool.connection() as connection, connection.cursor() as cursor:
            await cursor.execute(query, params)
            yield cursor

    async def submit(
        self, owner: str, run_id: str, thread_id: str, payload: dict[str, Any]
    ) -> RunRecord:
        async with self._query(
            f"""INSERT INTO weaver_runs (owner, run_id, thread_id, payload)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (owner, run_id) DO UPDATE SET run_id = weaver_runs.run_id
                RETURNING {_RUN_FIELDS}""",
            (owner, run_id, thread_id, Jsonb(payload)),
        ) as cursor:
            row = await cursor.fetchone()
            assert row is not None
            return RunRecord(**row)

    async def get(self, owner: str, run_id: str) -> RunRecord | None:
        async with self._query(
            f"SELECT {_RUN_FIELDS} FROM weaver_runs WHERE owner = %s AND run_id = %s",
            (owner, run_id),
        ) as cursor:
            row = await cursor.fetchone()
            return RunRecord(**row) if row is not None else None

    async def get_by_thread(self, thread_id: str) -> RunRecord | None:
        """Look up a graph thread for backend ownership checks."""
        async with self._query(
            f"SELECT {_RUN_FIELDS} FROM weaver_runs WHERE thread_id = %s", (thread_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return RunRecord(**row) if row is not None else None

    async def conversation_turns(
        self, owner: str, conversation_id: str, *, workspace_id: str | None = None
    ) -> list[tuple[list, str]]:
        """Return the most recent committed turns in transcript order."""
        async with self._query(
            """SELECT recent.messages, completion.answer
                FROM (
                    SELECT owner, run_id, created_at, payload->'request'->'messages' AS messages
                    FROM weaver_runs
                    WHERE owner=%s AND status='completed'
                        AND payload->'request'->>'conversation_id'=%s
                        AND payload->'request'->>'workspace_id' IS NOT DISTINCT FROM %s
                    ORDER BY created_at DESC LIMIT 16
                ) recent
                JOIN LATERAL (
                    SELECT substring(raw_line from 3)::jsonb->'data'->>'content' AS answer
                    FROM weaver_run_events
                    WHERE owner=recent.owner AND run_id=recent.run_id
                        AND substring(raw_line from 3)::jsonb->>'type' = 'completion'
                    ORDER BY seq DESC LIMIT 1
                ) completion ON completion.answer IS NOT NULL
                ORDER BY recent.created_at""",
            (owner, conversation_id, workspace_id),
        ) as cursor:
            return [(row["messages"], row["answer"]) for row in await cursor.fetchall()]

    async def project_tasks(self, owner: str, workspace_id: str) -> list[dict]:
        async with self._query(
            """SELECT r.thread_id, r.status, r.created_at, r.payload->'project_task' AS task,
                       CASE WHEN r.status='failed' THEN e.raw_line END AS error_event
                FROM weaver_runs r
                LEFT JOIN weaver_run_events e
                    ON r.status='failed' AND e.owner=r.owner AND e.run_id=r.run_id
                    AND e.seq=r.event_seq-1
                WHERE r.owner=%s AND r.payload->>'workspace_id'=%s AND r.payload ? 'project_task'
                ORDER BY r.created_at DESC, r.run_id""",
            (owner, workspace_id),
        ) as cursor:
            return await cursor.fetchall()

    async def project_deliverables(
        self,
        owner: str,
        workspace_id: str,
        *,
        thread_id: str | None = None,
        limit: int | None = None,
    ) -> list[dict]:
        async with self._query(
            """SELECT substring(e.raw_line from 3)::jsonb->'data' AS artifact
                FROM weaver_runs r
                JOIN weaver_run_events e
                    ON e.owner=r.owner AND e.run_id=r.run_id AND e.seq=r.event_seq-1
                WHERE r.owner=%s AND r.payload->>'workspace_id'=%s AND r.payload ? 'project_task'
                    AND r.status='completed' AND (%s::text IS NULL OR r.thread_id=%s)
                    AND substring(e.raw_line from 3)::jsonb->>'type'='artifact'
                ORDER BY r.created_at DESC, r.run_id LIMIT %s""",
            (owner, workspace_id, thread_id, thread_id, limit),
        ) as cursor:
            return [row["artifact"] for row in await cursor.fetchall()]

    async def create_project_schedule(
        self,
        owner: str,
        workspace_id: str,
        schedule_id: str,
        task: dict,
        repeat_days: int,
        first_run_at: datetime,
    ) -> dict:
        async with self._query(
            """INSERT INTO weaver_project_schedules (owner, workspace_id, id, task, repeat_days, next_run_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (owner, workspace_id, id) DO UPDATE SET id = EXCLUDED.id
                RETURNING *""",
            (owner, workspace_id, schedule_id, Jsonb(task), repeat_days, first_run_at),
        ) as cursor:
            row = await cursor.fetchone()
            assert row is not None
            return row

    async def project_schedule(
        self, owner: str, workspace_id: str, schedule_id: str
    ) -> dict | None:
        async with self._query(
            "SELECT * FROM weaver_project_schedules WHERE owner=%s AND workspace_id=%s AND id=%s",
            (owner, workspace_id, schedule_id),
        ) as cursor:
            return await cursor.fetchone()

    async def project_schedules(self, owner: str, workspace_id: str) -> list[dict]:
        async with self._query(
            """SELECT * FROM weaver_project_schedules WHERE owner=%s AND workspace_id=%s
                ORDER BY enabled DESC, next_run_at, id""",
            (owner, workspace_id),
        ) as cursor:
            return await cursor.fetchall()

    async def set_project_schedule_enabled(
        self, owner: str, workspace_id: str, schedule_id: str, enabled: bool
    ) -> dict | None:
        async with self._query(
            f"""UPDATE weaver_project_schedules SET enabled=%s,
                    next_run_at=CASE WHEN %s AND NOT enabled AND next_run_at <= statement_timestamp()
                        THEN {_NEXT_PROJECT_RUN} ELSE next_run_at END
                WHERE owner=%s AND workspace_id=%s AND id=%s RETURNING *""",
            (enabled, enabled, owner, workspace_id, schedule_id),
        ) as cursor:
            return await cursor.fetchone()

    async def delete_project_schedule(
        self, owner: str, workspace_id: str, schedule_id: str
    ) -> bool:
        async with self._query(
            "DELETE FROM weaver_project_schedules WHERE owner=%s AND workspace_id=%s AND id=%s",
            (owner, workspace_id, schedule_id),
        ) as cursor:
            return cursor.rowcount > 0

    async def due_project_schedules(self) -> list[dict]:
        async with self._query(
            """SELECT * FROM weaver_project_schedules
                WHERE enabled AND next_run_at <= statement_timestamp()
                ORDER BY next_run_at, id LIMIT 10"""
        ) as cursor:
            return await cursor.fetchall()

    async def enqueue_project_schedule(
        self, schedule: dict, task_id: str, thread_id: str, payload: dict
    ) -> RunRecord | None:
        async with self._query(
            f"""WITH claimed AS (
                    UPDATE weaver_project_schedules
                    SET next_run_at={_NEXT_PROJECT_RUN}, last_task_id=%(task_id)s
                    WHERE owner=%(owner)s AND workspace_id=%(workspace)s AND id=%(id)s
                        AND enabled AND next_run_at=%(due_at)s AND next_run_at <= statement_timestamp()
                    RETURNING owner
                )
                INSERT INTO weaver_runs (owner, run_id, thread_id, payload)
                SELECT owner, %(run_id)s, %(thread_id)s, %(payload)s FROM claimed
                RETURNING {_RUN_FIELDS}""",
            {
                "owner": schedule["owner"],
                "workspace": schedule["workspace_id"],
                "id": schedule["id"],
                "due_at": schedule["next_run_at"],
                "task_id": task_id,
                "run_id": project_run_id(schedule["workspace_id"], task_id),
                "thread_id": thread_id,
                "payload": Jsonb(payload),
            },
        ) as cursor:
            row = await cursor.fetchone()
            return RunRecord(**row) if row is not None else None

    async def runnable(self, limit: int) -> list[RunRecord]:
        async with self._query(
            f"""SELECT {_RUN_FIELDS} FROM weaver_runs WHERE {_RUNNABLE}
                ORDER BY created_at, owner, run_id LIMIT %s""",
            (limit,),
        ) as cursor:
            return [RunRecord(**row) for row in await cursor.fetchall()]

    async def claim(self, owner: str, run_id: str) -> str | None:
        claimed = await self.claim_run(owner, run_id)
        return claimed[1] if claimed else None

    async def claim_run(
        self, owner: str, run_id: str, *, running_line: str | None = None
    ) -> tuple[RunRecord, str] | None:
        """Claim the current payload and optionally open its replay in one commit."""
        attempt = uuid4().hex
        async with self._query(
            f"""WITH claimed AS (
                    UPDATE weaver_runs SET status = 'running', attempt = %(attempt)s,
                        lease_until = clock_timestamp() + %(lease)s * interval '1 second',
                        event_seq = event_seq + (NOT cancel_requested AND %(line)s::text IS NOT NULL)::int
                    WHERE owner = %(owner)s AND run_id = %(run_id)s AND {_RUNNABLE}
                    RETURNING {_RUN_FIELDS}
                ), started AS (
                    INSERT INTO weaver_run_events (owner, run_id, seq, raw_line)
                    SELECT owner, run_id, event_seq, %(line)s FROM claimed
                    WHERE NOT cancel_requested AND %(line)s::text IS NOT NULL
                )
                SELECT * FROM claimed""",
            {
                "owner": owner,
                "run_id": run_id,
                "attempt": attempt,
                "lease": self._lease_seconds,
                "line": running_line,
            },
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        record = RunRecord(**row)
        if running_line is not None and not record.cancel_requested:
            self._publish(owner, run_id, (record.event_seq, (running_line,)))
        return record, attempt

    async def renew(self, owner: str, run_id: str, attempt: str) -> bool:
        async with self._query(
            f"""UPDATE weaver_runs
                SET lease_until = clock_timestamp() + %(lease_seconds)s * interval '1 second'
                WHERE {_ACTIVE_ATTEMPT} AND NOT cancel_requested""",
            {
                "owner": owner,
                "run_id": run_id,
                "attempt": attempt,
                "lease_seconds": self._lease_seconds,
            },
        ) as cursor:
            return cursor.rowcount > 0

    @contextmanager
    def subscribe(self, owner: str, run_id: str) -> Iterator[asyncio.Queue[_Update]]:
        """Watch local commits. A missing sequence always falls back to the journal."""
        key = owner, run_id
        updates: asyncio.Queue[_Update] = asyncio.Queue(maxsize=1)
        clients = self._subscribers.setdefault(key, set())
        clients.add(updates)
        try:
            yield updates
        finally:
            clients.remove(updates)
            if not clients:
                del self._subscribers[key]

    def _publish(self, owner: str, run_id: str, update: _Update = None) -> None:
        for updates in self._subscribers.get((owner, run_id), ()):
            if updates.full():
                updates.get_nowait()
            updates.put_nowait(update)

    async def append(
        self, owner: str, run_id: str, attempt: str, raw_legacy_line: str
    ) -> int | None:
        async with self._query(
            f"""WITH next_event AS (
                    UPDATE weaver_runs SET event_seq = event_seq + 1
                    WHERE {_ACTIVE_ATTEMPT} RETURNING owner, run_id, event_seq
                )
                INSERT INTO weaver_run_events (owner, run_id, seq, raw_line)
                SELECT owner, run_id, event_seq, %(line)s FROM next_event RETURNING seq""",
            {"owner": owner, "run_id": run_id, "attempt": attempt, "line": raw_legacy_line},
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        self._publish(owner, run_id, (row["seq"], (raw_legacy_line,)))
        return row["seq"]

    async def append_many(
        self, owner: str, run_id: str, attempt: str, lines: tuple[str, ...]
    ) -> int | None:
        """Commit a contiguous range in one statement and return its final sequence."""
        if not lines:
            raise ValueError("An event batch cannot be empty")
        if len(lines) == 1:
            return await self.append(owner, run_id, attempt, lines[0])
        async with self._query(
            f"""WITH reserved AS (
                    UPDATE weaver_runs SET event_seq = event_seq + %(count)s
                    WHERE {_ACTIVE_ATTEMPT} RETURNING owner, run_id, event_seq
                ), inserted AS (
                    INSERT INTO weaver_run_events (owner, run_id, seq, raw_line)
                    SELECT owner, run_id, event_seq - %(count)s + position, line
                    FROM reserved CROSS JOIN
                        unnest(%(lines)s::text[]) WITH ORDINALITY AS batch(line, position)
                )
                SELECT event_seq FROM reserved""",
            {"owner": owner, "run_id": run_id, "attempt": attempt,
             "count": len(lines), "lines": list(lines)},
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        last = row["event_seq"]
        self._publish(owner, run_id, (last - len(lines) + 1, lines))
        return last

    async def replay_page(
        self, owner: str, run_id: str, after: int
    ) -> tuple[str, int, list[tuple[int, str]]]:
        """Read a consistent status and event page without loading the request payload."""
        async with self._query(
            """SELECT r.status, r.event_seq, e.seq, e.raw_line
                FROM weaver_runs r LEFT JOIN LATERAL (
                    SELECT seq, raw_line FROM weaver_run_events
                    WHERE owner=r.owner AND run_id=r.run_id AND seq > %s
                    ORDER BY seq LIMIT 128
                ) e ON TRUE
                WHERE r.owner=%s AND r.run_id=%s ORDER BY e.seq""",
            (after, owner, run_id),
        ) as cursor:
            rows = await cursor.fetchall()
        if not rows:
            return "missing", 0, []
        events = [(row["seq"], row["raw_line"]) for row in rows if row["seq"] is not None]
        return rows[0]["status"], rows[0]["event_seq"], events

    async def events_after(self, owner: str, run_id: str, after: int) -> list[tuple[int, str]]:
        async with self._query(
            """SELECT seq, raw_line FROM weaver_run_events
                WHERE owner = %s AND run_id = %s AND seq > %s ORDER BY seq""",
            (owner, run_id, after),
        ) as cursor:
            return [(row["seq"], row["raw_line"]) for row in await cursor.fetchall()]

    async def finish(
        self,
        owner: str,
        run_id: str,
        attempt: str,
        status: str,
        *,
        final_line: str | None = None,
        artifact_line: str | None = None,
    ) -> bool:
        """Transition this attempt and commit its final replay frame together."""
        if status not in _FINISH_STATUSES:
            raise ValueError(f"Invalid finish status: {status}")
        async with self._query(
            f"""WITH finished AS (
                    UPDATE weaver_runs SET status = %(status)s, attempt = NULL, lease_until = NULL,
                        event_seq = event_seq
                            + (%(line)s::text IS NOT NULL)::int
                            + (%(artifact)s::text IS NOT NULL)::int
                    WHERE {_ACTIVE_ATTEMPT} AND (NOT cancel_requested OR %(status)s = 'cancelled')
                    RETURNING owner, run_id, event_seq
                ), final_event AS (
                    INSERT INTO weaver_run_events (owner, run_id, seq, raw_line)
                    SELECT owner, run_id, event_seq, %(line)s FROM finished WHERE %(line)s::text IS NOT NULL
                    UNION ALL
                    SELECT owner, run_id, event_seq - (%(line)s::text IS NOT NULL)::int, %(artifact)s
                    FROM finished WHERE %(artifact)s::text IS NOT NULL
                )
                SELECT 1 FROM finished""",
            {
                "owner": owner,
                "run_id": run_id,
                "attempt": attempt,
                "status": status,
                "line": final_line,
                "artifact": artifact_line,
            },
        ) as cursor:
            finished = await cursor.fetchone() is not None
        if finished:
            self._publish(owner, run_id)
        return finished

    async def requeue(
        self,
        owner: str,
        run_id: str,
        *,
        payload_update: dict[str, Any] | None = None,
        expected_seq: int | None = None,
    ) -> bool:
        async with self._query(
            """UPDATE weaver_runs SET status = 'queued', payload = payload || %s
                WHERE owner = %s AND run_id = %s AND status = 'awaiting_approval'
                    AND NOT cancel_requested AND (%s::bigint IS NULL OR event_seq=%s)""",
            (Jsonb(payload_update or {}), owner, run_id, expected_seq, expected_seq),
        ) as cursor:
            return cursor.rowcount > 0

    async def request_cancel(
        self, owner: str, run_id: str, *, final_line: str | None = None
    ) -> bool:
        """Cancel an idle run immediately or record cancellation for its worker."""
        async with self._query(
            """WITH updated AS (
                    UPDATE weaver_runs SET cancel_requested = TRUE,
                        status = CASE WHEN status = 'running' THEN status ELSE 'cancelled' END,
                        event_seq = event_seq + CASE
                            WHEN status <> 'running' AND %(line)s::text IS NOT NULL THEN 1 ELSE 0 END
                    WHERE owner = %(owner)s AND run_id = %(run_id)s
                        AND status IN ('queued', 'running', 'awaiting_approval')
                    RETURNING owner, run_id, event_seq, status
                ), final_event AS (
                    INSERT INTO weaver_run_events (owner, run_id, seq, raw_line)
                    SELECT owner, run_id, event_seq, %(line)s FROM updated
                    WHERE status = 'cancelled' AND %(line)s IS NOT NULL
                )
                SELECT 1 FROM updated""",
            {"owner": owner, "run_id": run_id, "line": final_line},
        ) as cursor:
            changed = await cursor.fetchone() is not None
        if changed:
            self._publish(owner, run_id)
        return changed
