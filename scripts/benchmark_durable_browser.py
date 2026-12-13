"""Compare production UIs and durable workers using a deterministic model stream."""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import psycopg
from playwright.sync_api import expect
from psycopg import sql
from psycopg.conninfo import make_conninfo

from scripts.benchmark_chat_browser import ChatBenchmark
from scripts.web_e2e import free_port, stop_app, wait_until_listening

PROMPT = "Compare regional energy storage costs"
CHUNKS = [f"region {i} " for i in range(512)]
AUTH = {"Authorization": "Bearer benchmark-fixture", "X-Weaver-User": "bench"}


def serve(port: int, interval_ms: int):
    import uvicorn

    import main
    from common import durable_streams, run_journal

    expected = Path.cwd() / "common"
    for component in (durable_streams, run_journal):
        if Path(component.__file__).resolve().parent != expected.resolve():
            raise RuntimeError(f"{component.__name__} did not load from {expected}")

    async def source(prompt, **_):
        if prompt != PROMPT:
            raise ValueError("Unexpected benchmark request")
        loop = asyncio.get_running_loop()
        start = loop.time()
        for index, chunk in enumerate(CHUNKS):
            # Use a fixed schedule. A slow consumer can catch up with buffered tokens.
            remaining = start + index * interval_ms / 1000 - loop.time()
            if remaining > 0:
                await asyncio.sleep(remaining)
            yield "0:" + json.dumps({"type": "text", "data": {"content": chunk}}) + "\n"
        yield '0:{"type":"done","data":{}}\n'

    async def noop():
        pass

    main.startup_event = main.shutdown_event = noop
    main.stream_agent_events = source
    main.settings.database_url = os.environ["WEAVER_TEST_POSTGRES_DSN"]
    main.settings.internal_api_key = "benchmark-fixture"
    main.settings.auth_user_header = "X-Weaver-User"
    main.settings.openai_api_key = "fixture"
    main.settings.primary_model = "fixture-model"
    server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="warning"))
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(server.serve())


@contextmanager
def backend(code, log, interval_ms):
    dsn = os.environ["WEAVER_TEST_POSTGRES_DSN"]
    schema = "durable_browser_" + uuid4().hex
    port = free_port()
    with psycopg.connect(dsn, autocommit=True) as db, TemporaryDirectory() as data:
        db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            scoped = make_conninfo(dsn, options=f"-c search_path={schema}")
            with log.open("w", encoding="utf-8") as output:
                app = subprocess.Popen(
                    [
                        sys.executable, "-m", "scripts.benchmark_durable_browser",
                        "--serve", str(port), "--interval-ms", str(interval_ms),
                    ],
                    env={
                        **os.environ,
                        "WEAVER_DATA_DIR": data,
                        "WEAVER_TEST_POSTGRES_DSN": scoped,
                        "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
                        "PYTHONUTF8": "1",
                    },
                    cwd=code,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            try:
                wait_until_listening(app, port, log, service="FastAPI", timeout=180)
                with psycopg.connect(scoped, autocommit=True) as reader:
                    yield port, reader
            finally:
                stop_app(app)
        finally:
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


class DurableBenchmark(ChatBenchmark):
    old_backend: Path
    interval_ms: int = 0

    def route_request(self, route):
        url = urlsplit(route.request.url)
        if url.path == "/api/chat/sse":
            self.run_id = parse_qs(url.query)["research_id"][0]
            route.continue_(url=url._replace(netloc=f"127.0.0.1:{self.port}").geturl(),
                            headers={**route.request.headers, **AUTH})
        else:
            super().route_request(route)

    def measure_turn(self, origin, port, db):
        self.origin, self.port, self.run_id = origin, port, None
        page = self.page
        page.goto(origin, wait_until="domcontentloaded")
        page.evaluate("localStorage.clear()")
        page.reload(wait_until="domcontentloaded")
        expect(page.get_by_text("No recent chats", exact=True)).to_be_visible()
        self.choose_agent()
        self.input.fill(PROMPT)
        page.evaluate("""() => {
            document.addEventListener('keydown', () => window.started = performance.now(),
              {once: true, capture: true})
            const observer = new MutationObserver(() => {
              const text = document.querySelector('[data-testid="virtuoso-item-list"]')?.textContent
              const status = document.querySelector('[aria-label="Run status"]')?.textContent
              if (text?.includes('region 0') && !window.firstScheduled) {
                window.firstScheduled = true
                requestAnimationFrame(() => requestAnimationFrame(() => {
                  window.firstText = performance.now() - window.started
                }))
              }
              if (text?.includes('region 511') && status === 'Completed') {
                observer.disconnect()
                requestAnimationFrame(() => requestAnimationFrame(() => {
                  window.finished = performance.now() - window.started
                }))
              }
            })
            observer.observe(document.body, {subtree: true, childList: true, characterData: true})
        }""")
        self.input.press("Enter")
        try:
            expect(self.status).to_have_text(
                "Completed", timeout=180_000 + self.interval_ms * len(CHUNKS)
            )
        except AssertionError:
            progress = db.execute(
                "SELECT status, event_seq FROM weaver_runs WHERE owner=%s AND run_id=%s",
                (AUTH["X-Weaver-User"], self.run_id),
            ).fetchone()
            shown = page.get_by_test_id("virtuoso-item-list").text_content() or ""
            print(f"Database progress {progress}, displayed chunks {shown.count('region ')}", flush=True)
            raise
        page.wait_for_function("window.finished > 0")
        elapsed = page.evaluate("[window.firstText, window.finished]")
        self.assertGreater(elapsed[0], 0)
        self.assertLessEqual(elapsed[0], elapsed[1])
        answer = "".join(CHUNKS).strip()
        expect(page.get_by_test_id("virtuoso-item-list")).to_contain_text(answer)
        rows = db.execute(
            "SELECT seq, raw_line FROM weaver_run_events WHERE owner=%s AND run_id=%s ORDER BY seq",
            (AUTH["X-Weaver-User"], self.run_id),
        ).fetchall()
        self.assertEqual([seq for seq, _ in rows], list(range(1, len(CHUNKS) + 4)))
        self.assertEqual(json.loads(rows[0][1][2:])["data"]["status"], "running")
        self.assertEqual([json.loads(line[2:])["data"]["content"] for _, line in rows[1:-2]], CHUNKS)
        self.assertEqual(json.loads(rows[-2][1][2:])["type"], "done")
        self.assertEqual(json.loads(rows[-1][1][2:])["data"]["status"], "completed")
        page.reload(wait_until="domcontentloaded")
        page.get_by_role("button", name=PROMPT, exact=True).click()
        expect(page.get_by_test_id("virtuoso-item-list")).to_contain_text(answer)
        return elapsed

    def compare(self):
        for filename in ("run_journal.py", "durable_streams.py"):
            if not (self.old_backend / "common" / filename).is_file():
                raise FileNotFoundError(f"Missing baseline module: {self.old_backend / 'common' / filename}")
        old = self.start_baseline()
        new = self.origin
        current = Path(__file__).resolve().parents[1]
        with (
            backend(self.old_backend, self.output / "old-api.log", self.interval_ms) as before,
            backend(current, self.output / "new-api.log", self.interval_ms) as after,
        ):
            times = {"before": [], "after": []}
            for i in range(6):
                for label, origin, api in (("before", old, before), ("after", new, after)):
                    elapsed = self.measure_turn(origin, *api)
                    print(f"round {i} {label}: first {elapsed[0]:.1f} ms, complete {elapsed[1]:.1f} ms", flush=True)
                    if i:
                        times[label].append(elapsed)
            print(f"{len(CHUNKS)} chunks at {self.interval_ms} ms intervals")
            for label, samples in times.items():
                for metric, values in zip(("first", "complete"), zip(*samples, strict=True), strict=True):
                    print(f"{label} {metric} ms: median {median(values):.1f}, range {min(values):.1f}..{max(values):.1f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, nargs="?")
    parser.add_argument("--serve", type=int)
    parser.add_argument("--interval-ms", type=int, default=0, help="Delay between generated chunks")
    args = parser.parse_args()
    if args.interval_ms < 0:
        parser.error("The interval must be non-negative")
    if args.serve:
        serve(args.serve, args.interval_ms)
    elif args.baseline:
        DurableBenchmark.interval_ms = args.interval_ms
        DurableBenchmark.baseline = args.baseline.resolve()
        DurableBenchmark.old_backend = DurableBenchmark.baseline / "backend"
        suite = unittest.TestSuite([DurableBenchmark("compare")])
        raise SystemExit(not unittest.TextTestRunner().run(suite).wasSuccessful())
    else:
        parser.error("Baseline build directory required")
