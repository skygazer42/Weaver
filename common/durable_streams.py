"""Claim durable runs, publish replay events and cancel work across API processes."""

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing

from anyio import CancelScope
from psycopg import OperationalError

from common.chat_stream_translate import translate_legacy_line_to_sse
from common.research_streams import MAX_STREAMS, run_status_line, status_from_line
from common.run_journal import RunJournal, RunRecord
from common.sse import format_sse_comment

logger = logging.getLogger(__name__)
_ACTIVE = {"queued", "running"}
_MAX_TEXT_EVENTS = 128
_MAX_TEXT_BYTES = 64 * 1024


class _LeaseLost(Exception):
    """This attempt must no longer publish events or transition the run."""


class DurableStreams:
    def __init__(
        self,
        journal: RunJournal,
        source: Callable[[RunRecord], AsyncGenerator[str, None]],
        *,
        enqueue_due: Callable[[RunJournal], Awaitable[None]] | None = None,
    ) -> None:
        self.journal = journal
        self.source = source
        self._enqueue_due = enqueue_due
        self._tasks: dict[tuple[str, str], asyncio.Task] = {}
        self._closing = False
        self._poller = asyncio.create_task(self._poll())

    def schedule(self, record: RunRecord) -> None:
        key = (record.owner, record.run_id)
        if not self._closing and key not in self._tasks and len(self._tasks) < MAX_STREAMS:
            task = asyncio.create_task(self._run(record))
            self._tasks[key] = task
            task.add_done_callback(lambda _: self._tasks.pop(key, None))

    async def _poll(self) -> None:
        while True:
            if self._enqueue_due is not None:
                try:
                    await self._enqueue_due(self.journal)
                except Exception:
                    logger.exception("Could not enqueue scheduled project tasks")
            try:
                for record in await self.journal.runnable(MAX_STREAMS):
                    self.schedule(record)
            except Exception:
                logger.exception("Could not poll durable runs")
            await asyncio.sleep(1)

    async def _run(self, record: RunRecord) -> None:
        try:
            claimed = await self.journal.claim_run(
                record.owner, record.run_id, running_line=run_status_line("running")
            )
            if claimed is not None:
                await self._execute(*claimed)
        except Exception:
            logger.exception("Durable run %s stopped before committing its result", record.run_id)

    async def _execute(self, record: RunRecord, attempt: str) -> None:
        key = (record.owner, record.run_id)
        if record.cancel_requested:
            await self.journal.finish(
                *key, attempt, "cancelled", final_line=run_status_line("cancelled")
            )
            return
        state = "completed"
        artifact = None
        work = asyncio.create_task(self._write_events(record, attempt))
        monitor = asyncio.create_task(self._monitor(record, attempt, work))
        try:
            state, artifact = await work
        except _LeaseLost:
            return
        except asyncio.CancelledError:
            if self._closing:
                raise
            current = await self.journal.get(*key)
            if current is None or not current.cancel_requested:
                return
            state = "cancelled"
        except OperationalError:
            # The lease lets another attempt recover after a database connection failure.
            raise
        except Exception:
            logger.exception("Durable run %s failed", record.run_id)
            state = "failed"
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
        if not self._closing and not await self.journal.finish(
            *key,
            attempt,
            state,
            final_line=run_status_line(state),
            artifact_line=artifact if state == "completed" else None,
        ):
            current = await self.journal.get(*key)
            if current and current.cancel_requested:
                await self.journal.finish(
                    *key, attempt, "cancelled", final_line=run_status_line("cancelled")
                )

    async def _write_events(self, record: RunRecord, attempt: str) -> tuple[str, str | None]:
        state = "completed"
        artifact = None
        key = (record.owner, record.run_id, attempt)
        pending: list[str] = []
        size = 0
        writer: asyncio.Task[None] | None = None
        producer = asyncio.current_task()
        assert producer is not None

        def wake_on_failure(task: asyncio.Task[None]) -> None:
            # The source may be blocked on a model response indefinitely.
            # The finally block below forwards the original database exception.
            if writer is task and not task.cancelled() and task.exception() is not None:
                producer.cancel()

        async def drain_text() -> None:
            nonlocal size
            while pending:
                batch = tuple(pending)
                pending.clear()
                size = 0
                if await self.journal.append_many(*key, batch) is None:
                    raise _LeaseLost

        try:
            async with aclosing(self.source(record)) as source:
                async for line in source:
                    if self._closing:
                        break
                    if not line.startswith("0:"):
                        continue
                    kind = json.loads(line[2:]).get("type")
                    # Only text can run ahead of a write. Flush before advancing
                    # past a tool, approval or terminal event.
                    if writer and (writer.done() or kind != "text"):
                        await writer
                        writer = None
                    if kind == "text":
                        pending.append(line)
                        size += len(line.encode())
                        if writer is None:
                            writer = asyncio.create_task(drain_text())
                            writer.add_done_callback(wake_on_failure)
                        if len(pending) >= _MAX_TEXT_EVENTS or size >= _MAX_TEXT_BYTES:
                            await writer
                            writer = None
                        continue
                    if record.payload.get("project_task") and kind == "artifact":
                        artifact = line
                        continue
                    if await self.journal.append(*key, line) is None:
                        raise _LeaseLost
                    state = status_from_line(line, state)
        finally:
            if writer:
                writer.remove_done_callback(wake_on_failure)
                if self._closing:
                    writer.cancel()
                await writer
        return state, artifact

    async def _monitor(self, record: RunRecord, attempt: str, task: asyncio.Task) -> None:
        key = (record.owner, record.run_id)
        try:
            while not task.done():
                await asyncio.sleep(1)
                if not await self.journal.renew(*key, attempt):
                    task.cancel()
                    return
        except Exception:
            task.cancel()
            logger.exception("Could not renew durable run %s", record.run_id)

    async def subscribe(self, record: RunRecord, after: int = 0):
        key = (record.owner, record.run_id)
        keepalive_at = time.monotonic()
        # Listen before taking the snapshot so commits during replay cannot be lost.
        with self.journal.subscribe(*key) as updates:
            while True:
                # Finish in-flight reads even if the client disconnects.
                with CancelScope(shield=True):
                    status, last_seq, events = await self.journal.replay_page(*key, after)
                for seq, line in events:
                    after = seq
                    frame = translate_legacy_line_to_sse(line, seq=seq)
                    if frame:
                        yield frame
                        keepalive_at = time.monotonic()
                if events and after < last_seq:
                    continue
                if status not in _ACTIVE:
                    return
                if time.monotonic() - keepalive_at >= 15:
                    yield format_sse_comment()
                    keepalive_at = time.monotonic()

                # A slow reader can skip a wakeup, never an event. Other processes
                # still use the journal and need no process-local registration.
                while True:
                    try:
                        async with asyncio.timeout(0.2):
                            update = await updates.get()
                    except TimeoutError:
                        break
                    if update is None or update[0] > after + 1:
                        break
                    first, lines = update
                    for seq, line in enumerate(lines, first):
                        if seq <= after:
                            continue
                        after = seq
                        frame = translate_legacy_line_to_sse(line, seq=after)
                        if frame:
                            yield frame
                            keepalive_at = time.monotonic()

    async def close(self) -> None:
        self._closing = True
        tasks = [self._poller, *self._tasks.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
