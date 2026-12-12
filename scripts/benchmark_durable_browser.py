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


def serve(port: int):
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
        for chunk in CHUNKS:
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
def backend(code, log):
    dsn = os.environ["WEAVER_TEST_POSTGRES_DSN"]
    schema = "durable_browser_" + uuid4().hex
    port = free_port()
    with psycopg.connect(dsn, autocommit=True) as db, TemporaryDirectory() as data:
        db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            scoped = make_conninfo(dsn, options=f"-c search_path={schema}")
            with log.open("w", encoding="utf-8") as output:
                app = subprocess.Popen(
                    [sys.executable, "-m", "scripts.benchmark_durable_browser", "--serve", str(port)],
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
                wait_until_listening(app, port, log)
                with psycopg.connect(scoped, autocommit=True) as reader:
                    yield port, reader
            finally:
                stop_app(app)
        finally:
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


class DurableBenchmark(ChatBenchmark):
    old_backend: Path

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
        expect(self.status).to_have_text("Completed", timeout=60_000)
        page.wait_for_function("window.finished > 0")
        elapsed = page.evaluate("window.finished")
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
            backend(self.old_backend, self.output / "old-api.log") as before,
            backend(current, self.output / "new-api.log") as after,
        ):
            times = {"before": [], "after": []}
            for i in range(6):
                for label, origin, api in (("before", old, before), ("after", new, after)):
                    elapsed = self.measure_turn(origin, *api)
                    if i:
                        times[label].append(elapsed)
            for label, values in times.items():
                print(f"{label} ms: median {median(values):.1f}, range {min(values):.1f}..{max(values):.1f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, nargs="?")
    parser.add_argument("--serve", type=int)
    args = parser.parse_args()
    if args.serve:
        serve(args.serve)
    elif args.baseline:
        DurableBenchmark.baseline = args.baseline.resolve()
        DurableBenchmark.old_backend = DurableBenchmark.baseline / "backend"
        suite = unittest.TestSuite([DurableBenchmark("compare")])
        raise SystemExit(not unittest.TextTestRunner().run(suite).wasSuccessful())
    else:
        parser.error("Baseline build directory required")
