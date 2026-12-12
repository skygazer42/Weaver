import asyncio
import os
import sys
from contextlib import aclosing
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from anyio import CancelScope, create_task_group, wait_all_tasks_blocked
from psycopg import AsyncConnection, OperationalError, sql
from psycopg.conninfo import make_conninfo

from common.durable_streams import DurableStreams
from common.research_streams import run_status_line
from common.run_journal import RunJournal


@pytest.fixture
def event_loop_policy():
    if sys.platform == "win32":
        return asyncio.WindowsSelectorEventLoopPolicy()
    return asyncio.DefaultEventLoopPolicy()


@pytest_asyncio.fixture
async def journal_dsn():
    dsn = os.environ.get("WEAVER_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Set WEAVER_TEST_POSTGRES_DSN to run the PostgreSQL journal tests")

    schema = f"journal_test_{uuid4().hex}"
    async with await AsyncConnection.connect(dsn, autocommit=True) as connection:
        await connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            yield make_conninfo(dsn, options=f"-c search_path={schema}", application_name=schema)
        finally:
            await connection.execute(
                sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema))
            )


@pytest_asyncio.fixture
async def journal(journal_dsn):
    journal = RunJournal(journal_dsn)
    await journal.setup()
    try:
        yield journal
    finally:
        await journal.close()


@pytest.mark.asyncio
async def test_session_list_pages_through_postgres_checkpoints(journal):
    from langgraph.checkpoint.base import empty_checkpoint
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from common.session_manager import SessionManager

    saver = AsyncPostgresSaver(journal.pool)
    await saver.setup()
    for thread, user, status in [
        ("report", "alice", "completed"),
        ("draft", "alice", "completed"),
        ("draft", "alice", "running"),
        ("private-1", "bob", "completed"),
        ("private-2", "bob", "completed"),
    ]:
        checkpoint = empty_checkpoint()
        values = {"input": thread, "user_id": user, "status": status}
        versions = dict.fromkeys(values, checkpoint["id"])
        checkpoint.update(channel_values=values, channel_versions=versions)
        await saver.aput(
            {"configurable": {"thread_id": thread, "checkpoint_ns": ""}},
            checkpoint,
            {},
            versions,
        )

    sessions = await asyncio.to_thread(
        SessionManager(saver).list_sessions,
        limit=1,
        user_id_filter="alice",
        status_filter="completed",
    )
    assert [session.thread_id for session in sessions] == ["report"]


@pytest.mark.asyncio
async def test_worker_recovers_persisted_run_after_postgres_disconnect(journal, journal_dsn):
    run = await journal.submit("alice", "request", "thread-a", {})
    async with await AsyncConnection.connect(journal_dsn, autocommit=True) as control:
        killed = await control.execute(
            """SELECT pg_terminate_backend(pid, 1000) FROM pg_stat_activity
                WHERE application_name=%s AND pid <> pg_backend_pid()""",
            (control.info.parameter_status("application_name"),),
        )
        terminated = await killed.fetchall()
        assert terminated and all(row[0] for row in terminated)

    completed = run_status_line("completed")

    async def source(record):
        assert record.thread_id == run.thread_id
        yield completed

    streams = DurableStreams(journal, source)
    try:
        async with asyncio.timeout(10):
            async with aclosing(streams.subscribe(run)) as replay:
                frames = [frame async for frame in replay]
        assert '"status": "completed"' in "".join(frames)
        assert (await journal.get(run.owner, run.run_id)).status == "completed"
    finally:
        await streams.close()


@pytest.mark.asyncio
async def test_project_schedule_claim_is_atomic_and_skips_missed_intervals(journal, journal_dsn):
    first = datetime.now(UTC) - timedelta(days=16)
    await journal.create_project_schedule(
        "alice", "workspace", "schedule", {"workflow": "release-brief"}, 7, first
    )
    assert await journal.project_schedules("bob", "workspace") == []
    assert await journal.project_schedules("alice", "another") == []
    assert await journal.set_project_schedule_enabled("bob", "workspace", "schedule", False) is None
    [due] = await journal.due_project_schedules()
    second = RunJournal(journal_dsn)
    await second.setup()
    try:
        results = await asyncio.gather(
            journal.enqueue_project_schedule(due, "task-a", "thread-a", {"project_task": {}}),
            second.enqueue_project_schedule(due, "task-b", "thread-b", {"project_task": {}}),
        )
        [winner] = [run for run in results if run is not None]
        [plan] = await second.project_schedules("alice", "workspace")
        assert plan["last_task_id"] == winner.run_id.rsplit(":", 1)[1]
        assert plan["next_run_at"] == first + timedelta(days=21)
        assert await second.due_project_schedules() == []
        assert await second.delete_project_schedule("alice", "workspace", "schedule")
        assert await journal.get("alice", winner.run_id) == winner
    finally:
        await second.close()


@pytest.mark.asyncio
async def test_disconnected_subscriber_keeps_shared_postgres_connection_usable(
    journal, journal_dsn
):
    run = await journal.submit("alice", "request", "thread-a", {})
    attempt = await journal.claim(run.owner, run.run_id)
    assert attempt is not None
    completed = run_status_line("completed")
    assert await journal.finish(run.owner, run.run_id, attempt, "completed", final_line=completed)

    async def source(_record):
        yield completed

    streams = DurableStreams(journal, source)

    async def read_stream(*, task_status):
        with CancelScope() as scope:
            task_status.started(scope)
            async with aclosing(streams.subscribe(run)) as events:
                await anext(events)

    try:
        async with (
            await AsyncConnection.connect(journal_dsn, autocommit=True) as blocker,
            create_task_group() as clients,
        ):
            async with blocker.transaction():
                await blocker.execute("LOCK TABLE weaver_run_events IN ACCESS EXCLUSIVE MODE")
                client = await clients.start(read_stream)
                async with asyncio.timeout(5):
                    while True:
                        cursor = await blocker.execute("""SELECT EXISTS (
                            SELECT 1 FROM pg_locks
                            WHERE relation='weaver_run_events'::regclass AND NOT granted
                        )""")
                        if (await cursor.fetchone())[0]:
                            break
                        await asyncio.sleep(0.01)
                client.cancel()
                await wait_all_tasks_blocked()
        assert await journal.events_after(run.owner, run.run_id, 0) == [(1, completed)]
    finally:
        await streams.close()


@pytest.mark.asyncio
async def test_text_bursts_preserve_first_token_and_approval_boundary(journal, monkeypatch):
    key = ("alice", "burst")
    run = await journal.submit(*key, "thread-burst", {})
    first_received = asyncio.Event()
    lines = [f'0:{{"type":"text","data":{{"content":"{i}"}}}}\n' for i in range(520)]
    prompt = '0:{"type":"interrupt","data":{"message":"Continue?"}}\n'
    batches = []
    append_many = journal.append_many

    async def track(owner, run_id, attempt, batch):
        batches.append(len(batch))
        return await append_many(owner, run_id, attempt, batch)

    monkeypatch.setattr(journal, "append_many", track)

    async def source(_):
        yield lines[0]
        await first_received.wait()
        for line in lines[1:]:
            yield line
        yield prompt
        assert (await journal.events_after(*key, len(lines) + 1)) == [(len(lines) + 2, prompt)]

    streams = DurableStreams(journal, source)
    try:
        streams.schedule(run)
        async with asyncio.timeout(15), aclosing(streams.subscribe(run)) as events:
            assert "running" in await anext(events)
            assert "id: 2\n" in await anext(events)
            first_received.set()
            rest = [frame async for frame in events]
        assert "awaiting_approval" in rest[-1]
        assert [int(f.splitlines()[0][4:]) for f in rest] == list(range(3, len(lines) + 4))
        assert max(batches) > 1
        expected = [run_status_line("running"), *lines, prompt, run_status_line("awaiting_approval")]
        assert await journal.events_after(*key, 0) == list(enumerate(expected, 1))
    finally:
        await streams.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect", [True, False])
async def test_failed_writer_stops_a_stalled_source(journal, monkeypatch, disconnect):
    key = ("alice", "stalled")
    await journal.submit(*key, "thread-stalled", {})
    run, attempt = await journal.claim_run(*key, running_line=run_status_line("running"))
    stopped = asyncio.Event()

    async def fail_write(*_):
        if disconnect:
            raise OperationalError("connection lost")
        return None

    async def source(_):
        try:
            yield '0:{"type":"text","data":{"content":"first"}}\n'
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(journal, "append_many", fail_write)
    streams = DurableStreams(journal, source)
    task = asyncio.create_task(streams._execute(run, attempt))
    try:
        done, _ = await asyncio.wait({task}, timeout=3)
        assert task in done, "Writer failed but the stalled source was still running"
        if disconnect:
            with pytest.raises(OperationalError):
                await task
        else:
            await task
        assert stopped.is_set()
        assert (await journal.get(*key)).status == "running"
        assert await journal.events_after(*key, 0) == [(1, run_status_line("running"))]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await streams.close()


@pytest.mark.asyncio
async def test_text_burst_is_replayable_on_source_failure(journal):
    key = ("alice", "partial")
    run = await journal.submit(*key, "thread-partial", {})
    lines = [f'0:{{"type":"text","data":{{"content":"part {i}"}}}}\n' for i in range(20)]

    async def source(_):
        for line in lines:
            yield line
        raise ValueError("Source interrupted")

    streams = DurableStreams(journal, source)
    try:
        streams.schedule(run)
        async with asyncio.timeout(10):
            frames = [frame async for frame in streams.subscribe(run)]
        assert "failed" in frames[-1]
        assert [line for _, line in await journal.events_after(*key, 1)] == [
            *lines, run_status_line("failed")
        ]
    finally:
        await streams.close()


@pytest.mark.asyncio
async def test_subscribers_replay_gaps_and_keep_commits_owner_scoped(journal, monkeypatch):
    key = ("alice", "shared")
    run = await journal.submit(*key, "alice-task", {})
    attempt = await journal.claim(*key)
    await journal.submit("bob", "shared", "bob-task", {})
    other = await journal.claim("bob", "shared")
    await journal.append(*key, attempt, run_status_line("running"))

    async def source(_):
        yield run_status_line("failed")

    pages = []
    read_page = journal.replay_page

    async def track_page(owner, run_id, after):
        pages.append(after)
        return await read_page(owner, run_id, after)

    monkeypatch.setattr(journal, "replay_page", track_page)
    streams = DurableStreams(journal, source)
    try:
        async with aclosing(streams.subscribe(run)) as fast, aclosing(streams.subscribe(run)) as slow:
            assert "id: 1\n" in await anext(fast)
            assert "id: 1\n" in await anext(slow)
            await journal.append("bob", "shared", other, '0:{"type":"text","data":"private"}')
            assert await journal.append(*key, "stale", run_status_line("failed")) is None
            for i in range(2, 5):
                await journal.append(*key, attempt, f'0:{{"type":"text","data":"answer-{i}"}}')
                frame = await anext(fast)
                assert f"id: {i}\n" in frame and f"answer-{i}" in frame
            assert pages == [0, 0]
            assert "id: 2\n" in await anext(slow)
            assert pages == [0, 0, 1]
            assert await journal.finish(
                *key, attempt, "completed", final_line=run_status_line("completed")
            )
            assert [f.splitlines()[0] async for f in slow] == ["id: 3", "id: 4", "id: 5"]
            assert [f.splitlines()[0] async for f in fast] == ["id: 5"]
        assert not journal._subscribers
    finally:
        await streams.close()


@pytest.mark.asyncio
async def test_remote_writer_and_large_terminal_replay(journal, journal_dsn):
    key = ("alice", "remote")
    run = await journal.submit(*key, "remote-task", {})
    attempt = await journal.claim(*key)
    await journal.append(*key, attempt, run_status_line("running"))

    async def source(_):
        yield run_status_line("failed")

    writer = RunJournal(journal_dsn)
    await writer.setup()
    streams = DurableStreams(journal, source)
    try:
        async with asyncio.timeout(15), aclosing(streams.subscribe(run)) as live:
            assert "id: 1\n" in await anext(live)
            for i in range(129):
                await writer.append(*key, attempt, f'0:{{"type":"text","data":"line-{i}"}}')
            assert await writer.finish(
                *key, attempt, "completed", final_line=run_status_line("completed")
            )
            frames = [frame async for frame in live]
            assert [int(f.splitlines()[0][4:]) for f in frames] == list(range(2, 132))
            assert "completed" in frames[-1]
            assert [f async for f in streams.subscribe(run, 128)] == frames[-3:]
            assert [f async for f in streams.subscribe(run, 131)] == []
    finally:
        await streams.close()
        await writer.close()


@pytest.mark.asyncio
async def test_submit_keeps_first_payload_and_scopes_run_ids_by_owner(journal):
    alice = await journal.submit("alice", "request", "thread-a", {"query": "first"})
    duplicate = await journal.submit("alice", "request", "new-thread", {"query": "retry"})
    bob = await journal.submit("bob", "request", "thread-b", {"query": "other"})

    assert duplicate == alice
    assert alice.thread_id == "thread-a"
    assert alice.payload == {"query": "first"}
    assert alice.status == "queued"
    assert await journal.get_by_thread("thread-a") == alice
    assert await journal.get_by_thread("new-thread") is None
    assert await journal.get("bob", "request") == bob
    assert await journal.get("carol", "request") is None
    attempt = await journal.claim("alice", "request")
    assert attempt is not None
    assert await journal.append("bob", "request", attempt, "wrong owner") is None
    assert await journal.append("alice", "request", attempt, '0:"first"\n') == 1
    assert await journal.events_after("bob", "request", 0) == []
    assert await journal.events_after("alice", "request", 0) == [(1, '0:"first"\n')]


@pytest.mark.asyncio
async def test_recovery_fences_expired_attempt_and_keeps_durable_event_sequence(
    journal, journal_dsn
):
    run = await journal.submit("alice", "request", "thread-a", {"query": "first"})
    restarted = RunJournal(journal_dsn)
    await restarted.setup()
    try:
        attempts = await asyncio.gather(
            journal.claim("alice", "request"), restarted.claim("alice", "request")
        )
        (attempt,) = [attempt for attempt in attempts if attempt is not None]
        assert await journal.renew("alice", "request", attempt)
        assert await journal.runnable(10) == []
        assert await journal.append("alice", "request", attempt, "first") == 1

        await journal.close()
        async with await AsyncConnection.connect(journal_dsn, autocommit=True) as connection:
            await connection.execute(
                "UPDATE weaver_runs SET lease_until = clock_timestamp() - interval '1 second'"
            )

        assert await restarted.append("alice", "request", attempt, "stale") is None
        assert not await restarted.renew("alice", "request", attempt)
        assert not await restarted.finish("alice", "request", attempt, "failed")
        [recoverable] = await restarted.runnable(10)
        assert recoverable.thread_id == run.thread_id
        assert recoverable.payload == {"query": "first"}
        recovered_attempt = await restarted.claim("alice", "request")
        assert recovered_attempt is not None and recovered_attempt != attempt
        assert await restarted.append("alice", "request", attempt, "stale") is None
        assert await restarted.append("alice", "request", recovered_attempt, "second") == 2
        assert await restarted.finish(
            "alice", "request", recovered_attempt, "completed", final_line="complete"
        )
        assert await restarted.events_after("alice", "request", 1) == [
            (2, "second"),
            (3, "complete"),
        ]
        assert (await restarted.get("alice", "request")).status == "completed"
        assert await restarted.runnable(10) == []
    finally:
        await restarted.close()


@pytest.mark.asyncio
async def test_requeue_is_a_single_transition_and_preserves_approval_for_recovery(journal):
    await journal.submit("alice", "request", "thread-a", {"query": "first"})
    attempt = await journal.claim("alice", "request")
    assert attempt is not None
    assert await journal.finish("alice", "request", attempt, "awaiting_approval")

    assert await journal.requeue("alice", "request", payload_update={"approval": "approved"})
    assert not await journal.requeue("alice", "request", payload_update={"approval": "denied"})
    [run] = await journal.runnable(10)
    assert run.status == "queued"
    assert run.thread_id == "thread-a"
    assert run.payload == {"query": "first", "approval": "approved"}
    line = run_status_line("running")
    current, resumed = await journal.claim_run("alice", "request", running_line=line)
    assert current.payload == run.payload
    assert current.status == "running" and current.event_seq == 1
    assert await journal.claim_run("alice", "request", running_line=line) is None
    assert await journal.append_many("alice", "request", attempt, ("stale", "events")) is None
    assert await journal.append_many("alice", "request", resumed, ("a", "b")) == 3
    assert await journal.events_after("alice", "request", 0) == [(1, line), (2, "a"), (3, "b")]


@pytest.mark.asyncio
async def test_conversation_turns_use_only_the_owners_committed_reports(journal):
    import json

    for owner, run_id, answer in (
        ("alice", "first", "First"),
        ("alice", "second", "Second"),
        ("bob", "first", "Private"),
    ):
        request = {
            "conversation_id": "shared-id",
            "messages": [{"role": "user", "content": f"Ask {answer}"}],
        }
        await journal.submit(owner, run_id, f"{owner}-{run_id}", {"request": request})
        attempt = await journal.claim(owner, run_id)
        assert attempt is not None
        frame = "0:" + json.dumps({"type": "completion", "data": {"content": answer}}) + "\n"
        await journal.append(owner, run_id, attempt, frame)
        await journal.finish(owner, run_id, attempt, "completed")
    turns = await journal.conversation_turns("alice", "shared-id")
    assert [answer for _, answer in turns] == ["First", "Second"]
    assert [messages[-1]["content"] for messages, _ in turns] == ["Ask First", "Ask Second"]


@pytest.mark.asyncio
async def test_cancel_is_owner_scoped_and_persists_worker_intent(journal):
    await journal.submit("alice", "running", "thread-a", {})
    await journal.submit("alice", "queued", "thread-b", {})
    attempt = await journal.claim("alice", "running")
    assert attempt is not None

    assert not await journal.request_cancel("bob", "running")
    assert await journal.request_cancel("alice", "running")
    run = await journal.get("alice", "running")
    assert run.status == "running" and run.cancel_requested
    assert not await journal.renew("alice", "running", attempt)
    assert not await journal.finish("alice", "running", attempt, "completed")
    assert await journal.finish("alice", "running", attempt, "cancelled", final_line="cancelled")
    assert await journal.events_after("alice", "running", 0) == [(1, "cancelled")]

    assert await journal.request_cancel("alice", "queued", final_line="cancelled")
    queued = await journal.get("alice", "queued")
    assert queued.status == "cancelled" and queued.cancel_requested
    assert await journal.events_after("alice", "queued", 0) == [(1, "cancelled")]
    assert not await journal.request_cancel("alice", "queued", final_line="cancelled")
    assert await journal.claim("alice", "queued") is None
