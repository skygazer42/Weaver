"""Exercise durable chat against an isolated schema on a local test database."""

import argparse
import asyncio
import json
import os
import sys
from contextlib import aclosing, asynccontextmanager
from statistics import median
from time import perf_counter
from uuid import uuid4

from psycopg import AsyncConnection, sql
from psycopg.conninfo import make_conninfo

from common.chat_stream_translate import translate_legacy_line_to_sse
from common.durable_streams import DurableStreams
from common.research_streams import run_status_line
from common.run_journal import RunJournal


@asynccontextmanager
async def journal_fixture():
    dsn = os.environ["WEAVER_TEST_POSTGRES_DSN"]
    schema = "bench_" + uuid4().hex
    name = sql.Identifier(schema)
    async with await AsyncConnection.connect(dsn, autocommit=True) as conn:
        await conn.execute(sql.SQL("CREATE SCHEMA {}").format(name))
        journal = RunJournal(make_conninfo(dsn, options="-c search_path=" + schema))
        try:
            await journal.setup()
            yield journal
        finally:
            await journal.close()
            await conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(name))


async def seed(journal, count):
    async with journal.pool.connection() as conn:
        await conn.execute(
            """INSERT INTO weaver_runs (owner, run_id, thread_id, payload, status, created_at)
               SELECT 'alice', i::text, 'thread-' || i,
                   jsonb_build_object('request', jsonb_build_object(
                       'conversation_id', 'chat-' || i,
                       'messages', jsonb_build_array(jsonb_build_object(
                           'role', 'user', 'content', repeat(md5(i::text), 32))))),
                   'completed', now() - i * interval '1 minute'
               FROM generate_series(1, %s) AS i""",
            (count,),
        )
        await conn.execute("ANALYZE weaver_runs")
    for i in range(16):
        request = {"conversation_id": "target", "messages": [{"role": "user", "content": str(i)}]}
        key = ("alice", f"target-{i}")
        await journal.submit(*key, f"target-{i}", {"request": request})
        attempt = await journal.claim(*key)
        line = "0:" + json.dumps({"type": "completion", "data": {"content": f"reply-{i}"}}) + "\n"
        await journal.append(*key, attempt, line)
        await journal.finish(*key, attempt, "completed", final_line=run_status_line("completed"))


async def read_history(journal):
    start = perf_counter()
    turns = await journal.conversation_turns("alice", "target")
    elapsed = perf_counter() - start
    expected = [([{"role": "user", "content": str(i)}], f"reply-{i}") for i in range(16)]
    if turns != expected:
        raise AssertionError("Wrong conversation, missing turns or changed reply order")
    return elapsed * 1000


async def delivery(journal, streams, index):
    key = ("alice", f"live-{index}")
    record = await journal.submit(*key, f"live-thread-{index}", {"request": {"messages": []}})
    attempt = await journal.claim(*key)
    if not attempt:
        raise AssertionError("Could not claim live fixture")
    await journal.append(*key, attempt, run_status_line("running"))
    async with aclosing(streams.subscribe(record)) as subscription:
        if "id: 1\n" not in await anext(subscription):
            raise AssertionError("Running event missing")
        read = asyncio.create_task(anext(subscription))
        # Stagger the producer within the old 200 ms poll interval.
        await asyncio.sleep((20 + index * 37 % 160) / 1000)
        seq = await journal.append(*key, attempt, '0:{"type":"text","data":{"content":"hello"}}' + "\n")
        committed = perf_counter()
        frame = await asyncio.wait_for(read, timeout=3)
        elapsed = perf_counter() - committed
        if seq != 2 or "id: 2\n" not in frame or "hello" not in frame:
            raise AssertionError("Text event lost or out of order")
        await journal.finish(*key, attempt, "completed", final_line=run_status_line("completed"))
        if "id: 3\n" not in await anext(subscription) or await anext(subscription, None) is not None:
            raise AssertionError("Unexpected terminal sequence")
    return elapsed * 1000


async def stream_turn(journal, streams, lines, index):
    key = ("alice", f"reply-{index}")
    start = perf_counter()
    record = await journal.submit(*key, f"thread-reply-{index}", {"request": {"messages": []}})
    streams.schedule(record)
    frames = []
    first_text = None
    async with asyncio.timeout(60), aclosing(streams.subscribe(record)) as events:
        async for frame in events:
            if first_text is None and "event: text\n" in frame:
                first_text = perf_counter() - start
            frames.append(frame)
    elapsed = perf_counter() - start
    expected = list(enumerate([run_status_line("running"), *lines, run_status_line("completed")], 1))
    if await journal.events_after(*key, 0) != expected:
        raise AssertionError("Journal payload or sequence mismatch")
    if first_text is None or frames != [
        translate_legacy_line_to_sse(line, seq=seq) for seq, line in expected
    ]:
        raise AssertionError("Subscriber payload or sequence mismatch")
    return first_text * 1000, elapsed * 1000


async def main(args):
    lines = [
        "0:" + json.dumps({"type": "text", "data": {"content": f"token {n} "}}) + "\n"
        for n in range(args.chunks)
    ]
    lines.append("0:" + json.dumps({"type": "done", "data": {}}) + "\n")

    async def source(_):
        for line in lines:
            yield line

    async with journal_fixture() as journal:
        await seed(journal, args.history)
        streams = DurableStreams(journal, source)
        try:
            results = {"history": [], "delivery": [], "first_text": [], "stream": []}
            for i in range(args.runs + 1):
                history = await read_history(journal)
                latency = await delivery(journal, streams, i)
                first, elapsed = await stream_turn(journal, streams, lines, i)
                if i:
                    results["history"].append(history)
                    results["delivery"].append(latency)
                    results["first_text"].append(first)
                    results["stream"].append(elapsed)
            for metric, times in results.items():
                print(json.dumps({"metric": metric, "runs": args.runs, "background": args.history, "chunks": args.chunks,
                                  "median_ms": median(times), "min_ms": min(times), "max_ms": max(times)}))
        finally:
            await streams.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", type=int, default=50000)
    parser.add_argument("--runs", type=int, default=7)
    parser.add_argument("--chunks", type=int, default=512)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main(parser.parse_args()))
