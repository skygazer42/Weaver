"""Browser acceptance tests for chat and the resumable SSE contract."""

import json
import os
import socket
import subprocess
import time
import unittest
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Condition, Event, Thread
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"
BOOKMARK = "JUNIPER-472"
TOOL_CALL = {"id": "write-1", "name": "write_note", "args": {"path": "fixture.txt"}}
TOOL = {"name": "lookup_receipt", "toolCallId": "lookup-1", "status": "running"}
ARTIFACT_PATH = "/api/tool-artifacts/fixture-output"
ARTIFACT_CONTENT = "x" * 80_000 + "-tail-marker"


def mcp_response(enabled=False, servers=None):
    servers = servers or {}
    return {
        "enabled": enabled, "servers": servers, "mcpServers": servers,
        "loaded_tools": 0, "config_path": "config/mcp.json",
        "server_statuses": [
            {
                "id": name, "type": server["type"], "enabled": server["enabled"],
                "status": "connected" if enabled and server["enabled"] else "disabled",
                "error": None, "tool_count": 0, "tools": [],
            }
            for name, server in servers.items()
        ],
    }


class Run:
    def __init__(self, run_id, request):
        self.id = run_id
        self.thread_id = f"thread_{run_id}"
        self.request = request
        self.events = []
        self.changed = Condition()
        self.closed = False
        self.release_post = Event()
        self.cancelled = Event()
        self.approvals = []
        self.decision_requests = 0
        self.tool_executions = 0
        self.cursors = []

    def emit(self, kind, data, closed=False):
        with self.changed:
            self.events.append((kind, data))
            self.closed = closed
            self.changed.notify_all()

    def finish(self, reply):
        self.emit("text", {"content": reply})
        self.emit("run_status", {"status": "completed"})
        self.emit("done", {}, closed=True)


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Last-Event-ID")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Expose-Headers", "X-Thread-ID")
        super().end_headers()

    def send_json(self, status, payload):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(payload).encode())

    def do_OPTIONS(self):
        self.send_response(204)
        self.end_headers()

    def stream(self, run, cursor):
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("X-Thread-ID", run.thread_id)
            self.end_headers()
            while True:
                with run.changed:
                    run.changed.wait_for(
                        lambda start=cursor: len(run.events) > start or run.closed, timeout=10
                    )
                    events = run.events[cursor:]
                    closed = run.closed
                for kind, data in events:
                    cursor += 1
                    payload = json.dumps({"type": kind, "data": data})
                    self.wfile.write(f"id: {cursor}\nevent: {kind}\ndata: {payload}\n\n".encode())
                    self.wfile.flush()
                if closed or not events:
                    return
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def do_GET(self):
        if self.path == "/api/mcp/config":
            self.send_json(self.server.mcp_get_status, self.server.mcp_config)
            return
        if self.path == ARTIFACT_PATH:
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Disposition", 'attachment; filename="fixture-output.txt"')
            self.end_headers()
            self.wfile.write(ARTIFACT_CONTENT.encode())
            return
        if self.path.startswith("/api/chat/sse/"):
            run = self.server.runs.get(self.path.rsplit("/", 1)[1])
            if run is not None:
                cursor = int(self.headers.get("Last-Event-ID", 0))
                run.cursors.append(cursor)
                # Replay the last text frame once to exercise client-side deduplication.
                if cursor and run.request["messages"][-1]["content"] == "Hold the response":
                    cursor -= 1
                self.stream(run, cursor)
                return
        self.send_json(404, {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        url = urlparse(self.path)
        if url.path == "/api/mcp/config":
            self.server.mcp_submissions.append(body)
            if self.server.mcp_post_status != 200:
                self.send_json(self.server.mcp_post_status, {"detail": "MCP reload failed"})
                return
            self.server.mcp_config = mcp_response(body["enable"], body["mcpServers"])
            self.send_json(200, self.server.mcp_config)
            return
        if url.path == "/api/interrupt/resume":
            run = next(
                (run for run in self.server.runs.values() if run.thread_id == body["thread_id"]),
                None,
            )
            if run is None:
                self.send_json(404, {})
                return
            run.decision_requests += 1
            if run.approvals or body["payload"].get("interrupt_ids") != [f"{run.id}-approval"]:
                self.send_json(409, {})
                return
            approved = body["payload"]["tool_approved"]
            run.approvals.append(approved)
            run.emit("run_status", {"status": "running"})
            run.tool_executions += int(approved)
            run.finish("Tool approved and executed" if approved else "Tool rejected")
            self.send_json(202, {"status": "running", "run_id": run.id, "thread_id": run.thread_id})
            return
        keys = parse_qs(url.query).get("research_id")
        if url.path != "/api/chat/sse" or not keys:
            self.send_json(404, {})
            return
        run = Run(keys[0], body)
        self.server.runs[run.id] = run
        self.server.submissions.append(run)
        self.server.run_started.set()
        prompt = body["messages"][-1]["content"]
        run.emit("run_status", {"status": "queued"})
        run.emit("run_status", {"status": "running"})
        if prompt.startswith("Remember"):
            run.finish("Receipt saved")
        elif prompt.startswith("Which receipt"):
            history = body["messages"][:-1]
            found = any(m["role"] == "user" and BOOKMARK in m["content"] for m in history)
            run.finish(f"The receipt is {BOOKMARK}" if found else "Receipt history was missing")
        elif prompt.startswith("Await approval"):
            run.emit(
                "interrupt",
                {
                    "prompts": [{"message": "Write a local note?", "tool_calls": [TOOL_CALL]}],
                    "interrupt_ids": [f"{run.id}-approval"],
                },
            )
            run.emit("run_status", {"status": "awaiting_approval"}, closed=True)
        elif prompt == "Hold the response":
            run.release_post.wait(timeout=20)
        elif prompt == "Read large result":
            run.emit("tool", {**TOOL, "status": "completed"})
            run.emit(
                "artifact",
                {
                    "id": "fixture-output",
                    "type": "tool_output",
                    "title": "Receipt lookup output",
                    "content": "Receipt preview",
                    "tool_call_id": "lookup-1",
                    "download_url": ARTIFACT_PATH,
                },
            )
            run.finish("Lookup finished")
        elif prompt == "Research the missing evidence":
            run.emit(
                "sources",
                {"items": [{"title": "Search log", "url": "https://example.org/search-log"}]},
            )
            run.emit("run_status", {"status": "insufficient_evidence"})
            run.emit("done", {}, closed=True)
        self.stream(run, 0)

    def do_DELETE(self):
        run = self.server.runs.get(self.path.rsplit("/", 1)[1])
        if run is None:
            self.send_json(404, {})
            return
        run.cancelled.set()
        run.emit("run_status", {"status": "cancelled"})
        run.emit("cancelled", {"message": "Task was cancelled"})
        run.emit("done", {}, closed=True)
        self.send_json(202, {"status": "cancelling"})


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def wait_until_listening(app, port, log, *, service="Next.js", timeout=30):
    deadline = time.monotonic() + timeout
    while app.poll() is None and time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return
        except OSError:
            time.sleep(0.1)
    code = app.poll()
    reason = f"exited with code {code}" if code is not None else f"timed out after {timeout}s"
    raise RuntimeError(f"{service} startup {reason}. See {log}")


def stop_app(app):
    if app.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(app.pid), "/T", "/F"], capture_output=True, check=False
        )
    else:
        app.terminate()
    app.wait(timeout=15)


class ChatBrowserTests(unittest.TestCase):
    trace_enabled = True

    @classmethod
    def setUpClass(cls):
        if not (WEB / ".next" / "BUILD_ID").is_file():
            raise RuntimeError(
                "Build the frontend with pnpm -C web build before running browser tests."
            )
        fixture = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        cls.fixture = fixture
        thread = Thread(target=fixture.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(fixture.server_close)
        cls.addClassCleanup(fixture.shutdown)
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        cls.browser = cls.playwright.chromium.launch(
            channel=os.environ.get("WEAVER_E2E_BROWSER_CHANNEL")
        )
        cls.addClassCleanup(cls.browser.close)

        port = free_port()
        cls.origin = f"http://127.0.0.1:{port}"
        cls.output = WEB / "test-results"
        cls.output.mkdir(exist_ok=True)
        log_path = cls.output / "next.log"
        with log_path.open("w", encoding="utf-8") as log:
            app = subprocess.Popen(
                [
                    "node",
                    "node_modules/next/dist/bin/next",
                    "start",
                    "--hostname",
                    "127.0.0.1",
                    "--port",
                    str(port),
                ],
                cwd=WEB,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        cls.addClassCleanup(stop_app, app)
        wait_until_listening(app, port, log_path)

    def setUp(self):
        self.fixture.runs = {}
        self.fixture.submissions = deque()
        self.fixture.run_started = Event()
        self.fixture.mcp_config = mcp_response()
        self.fixture.mcp_get_status = 200
        self.fixture.mcp_post_status = 200
        self.fixture.mcp_submissions = []
        self.context = self.browser.new_context(viewport={"width": 1440, "height": 900})
        self.addCleanup(self.context.close)
        self.context.route("**/*", self.route_request)
        self.context.route_web_socket("**/api/browser/**", lambda socket: socket.close())
        if self.trace_enabled:
            self.context.tracing.start(screenshots=True, snapshots=True)
            self.addCleanup(self.stop_trace)
        self.page = self.context.new_page()
        self.page.goto(self.origin, wait_until="domcontentloaded")
        expect(self.page.get_by_text("No recent chats", exact=True)).to_be_visible()
        self.input = self.page.get_by_role("textbox", name="Ask anything...")
        self.status = self.page.get_by_role("status", name="Run status")

    def route_request(self, route):
        url = urlparse(route.request.url)
        if url.scheme == "http" and url.path.startswith("/api/"):
            target = url._replace(netloc=f"127.0.0.1:{self.fixture.server_port}")
            route.continue_(url=target.geturl())
        elif route.request.url.startswith(f"{self.origin}/"):
            route.continue_()
        else:
            route.abort()

    def stop_trace(self):
        result = self._outcome.result
        trace = self.output / f"{self._testMethodName}.zip"
        if any(test is self for test, _ in result.errors + result.failures):
            self.context.tracing.stop(path=trace)
            for run in self.fixture.runs.values():
                print(f"{run.id=} {run.thread_id=} cursors={run.cursors} events={len(run.events)}")
            print(f"Browser trace: {trace}")
        else:
            trace.unlink(missing_ok=True)
            self.context.tracing.stop()

    def submit(self, prompt):
        self.input.fill(prompt, timeout=5_000)
        self.input.press("Enter")

    def choose_agent(self):
        agent = self.page.get_by_role("button", name="Agent", exact=True)
        agent.click()
        expect(agent).to_have_attribute("aria-pressed", "true")

    def test_preferences_save_without_reloading_untouched_mcp(self):
        self.page.set_default_timeout(5_000)
        responses = (
            ({}, 200),
            ({"fixture": {"type": "stdio", "enabled": True, "command": "fixture-mcp", "args": []}}, 200),
            ({}, 503),
        )
        for servers, status in responses:
            with self.subTest(servers=servers, status=status):
                self.fixture.mcp_config = mcp_response(servers=servers)
                self.fixture.mcp_get_status = status
                self.page.evaluate("localStorage.clear(); localStorage.setItem('weaver-language', 'zh')")
                self.page.emulate_media(color_scheme="dark" if status == 503 else "light")
                self.page.reload(wait_until="domcontentloaded")
                self.page.get_by_role("button", name="切换主题", exact=True).click()
                self.page.get_by_role("button", name="设置", exact=True).last.click()
                dialog = self.page.get_by_role("dialog", name="设置", exact=True)
                if status == 200:
                    dialog.get_by_role("button", name="导入 / JSON", exact=True).click()
                    mcp = dialog.get_by_label("服务器配置 (JSON)")
                    expect(mcp).to_be_enabled()
                    self.assertEqual(json.loads(mcp.input_value())["mcpServers"], servers)
                else:
                    expect(self.page.get_by_text("无法加载 MCP 配置，请检查后端连接后重试。", exact=True)).to_be_visible()  # noqa: RUF001
                    expect(dialog.get_by_role("switch", name="启用 MCP", exact=True)).to_be_disabled()
                dialog.get_by_role("button", name="GPT-4.1", exact=True).click()
                dialog.get_by_role("button", name="English", exact=True).click()
                dialog.get_by_role("button", name="OpenAI").click()
                dialog.locator('input[type="password"]').fill("fixture-key")
                dialog.get_by_role("button", name="保存", exact=True).click()
                expect(dialog).to_have_count(0)
                self.page.reload(wait_until="domcontentloaded")
                self.page.get_by_role("button", name="Settings", exact=True).last.click()
                dialog = self.page.get_by_role("dialog", name="Settings", exact=True)
                expect(dialog.get_by_role("button", name="GPT-4.1", exact=True)).to_have_attribute("aria-pressed", "true")
                expect(dialog.get_by_role("button", name="English", exact=True)).to_have_attribute("aria-pressed", "true")
                dialog.get_by_role("button", name="OpenAI").click()
                expect(dialog.locator('input[type="password"]')).to_have_value("fixture-key")
                dialog.get_by_role("button", name="Cancel", exact=True).click()
                self.assertEqual(self.fixture.mcp_submissions, [])
                self.assertEqual(self.fixture.mcp_config["servers"], servers)

    def test_mcp_validation_retains_drafts_and_only_saves_valid_changes(self):
        self.fixture.mcp_config["servers"] = {}
        self.page.get_by_role("button", name="Settings", exact=True).last.click()
        dialog = self.page.get_by_role("dialog", name="Settings", exact=True)
        dialog.get_by_role("button", name="Import / JSON", exact=True).click()
        mcp = dialog.get_by_label("Servers Configuration (JSON)")
        expect(mcp).to_be_enabled()
        dialog.get_by_role("button", name="GPT-4.1", exact=True).click()
        for invalid in ("{", "null", "[]", '"text"', "42", "false"):
            with self.subTest(invalid=invalid):
                mcp.fill(invalid)
                dialog.get_by_role("button", name="Save", exact=True).click()
                expect(mcp).to_have_value(invalid)
                expect(mcp).to_have_attribute("aria-invalid", "true")
                expect(mcp).to_be_focused()
                expect(dialog.get_by_role("alert")).to_be_visible()
                expect(dialog.get_by_role("button", name="GPT-4.1", exact=True)).to_have_attribute("aria-pressed", "true")
                self.assertEqual(self.fixture.mcp_submissions, [])
        dialog.get_by_role("button", name="Cancel", exact=True).click()
        self.page.get_by_role("button", name="Settings", exact=True).last.click()
        dialog.get_by_role("button", name="Import / JSON", exact=True).click()
        self.assertEqual(json.loads(mcp.input_value()), {"mcpServers": {}})
        expect(dialog.get_by_role("button", name="GPT-4.1", exact=True)).to_have_attribute("aria-pressed", "false")

        draft = '{"fixture": {"command": "fixture-mcp"}}'
        mcp.fill(draft)
        dialog.get_by_role("button", name="GPT-4.1", exact=True).click()
        self.fixture.mcp_post_status = 500
        dialog.get_by_role("button", name="Save", exact=True).click()
        expect(self.page.get_by_text("Could not save MCP configuration. Your changes are still here.", exact=True)).to_be_visible()
        expect(mcp).to_have_value(draft)
        expect(dialog.get_by_role("button", name="Save", exact=True)).to_be_enabled()
        self.assertNotEqual(self.page.evaluate("localStorage.getItem('weaver-model')"), "gpt-4.1")
        self.fixture.mcp_post_status = 200
        dialog.get_by_role("button", name="Save", exact=True).click()
        expect(dialog).to_have_count(0)
        payload = {"enable": False, "mcpServers": {"fixture": {"type": "stdio", "enabled": True, "command": "fixture-mcp", "args": []}}}
        self.assertEqual(self.fixture.mcp_submissions, [payload, payload])
        self.page.get_by_role("button", name="Settings", exact=True).last.click()
        dialog.get_by_role("button", name="Import / JSON", exact=True).click()
        self.assertEqual(json.loads(mcp.input_value()), {"mcpServers": payload["mcpServers"]})
        mcp.fill('{"mcpServers": {}}')
        dialog.get_by_role("button", name="Save", exact=True).click()
        expect(dialog).to_have_count(0)
        self.assertEqual(self.fixture.mcp_submissions[-1], {"enable": False, "mcpServers": {}})
        self.page.get_by_role("button", name="Settings", exact=True).last.click()
        dialog.get_by_role("switch", name="Enable MCP", exact=True).click()
        dialog.get_by_role("button", name="Save", exact=True).click()
        expect(dialog).to_have_count(0)
        self.assertEqual(self.fixture.mcp_submissions[-1], {"enable": True, "mcpServers": {}})
        self.assertEqual(len(self.fixture.mcp_submissions), 4)

    def test_mcp_server_form_updates_the_live_composer_without_reload(self):
        expect(self.page.get_by_role("button", name="Settings", exact=True).last).to_be_enabled()
        self.page.get_by_role("button", name="MCP", exact=True).click()
        popover = self.page.locator("#composer-mcp-options")
        expect(popover.get_by_text("Disabled", exact=True)).to_be_visible()
        popover.get_by_role("button", name="Manage MCP servers…", exact=True).click()
        dialog = self.page.get_by_role("dialog", name="Settings", exact=True)
        dialog.get_by_role("switch", name="Enable MCP", exact=True).click()
        dialog.get_by_role("button", name="Add server", exact=True).click()
        dialog.get_by_label("Server ID", exact=True).fill("context7")
        dialog.get_by_label("Server URL", exact=True).fill("https://example.com/mcp")
        dialog.get_by_role("button", name="Add row", exact=True).click()
        dialog.get_by_label("Headers: Key 1", exact=True).fill("Authorization")
        dialog.get_by_label("Headers: Value 1", exact=True).fill("Bearer fixture")
        dialog.get_by_role("button", name="Save", exact=True).click()
        expect(dialog).to_have_count(0)
        self.assertEqual(self.fixture.mcp_submissions, [{
            "enable": True,
            "mcpServers": {"context7": {
                "type": "streamable_http", "enabled": True,
                "url": "https://example.com/mcp", "headers": {"Authorization": "Bearer fixture"},
            }},
        }])
        self.page.get_by_role("button", name="Show MCP servers", exact=True).click()
        expect(popover.get_by_text("context7", exact=True)).to_be_visible()
        expect(popover.get_by_text("Connected", exact=True)).to_be_visible()
        expect(self.page.get_by_role("button", name="MCP", exact=True)).to_have_attribute("aria-pressed", "true")
        self.page.get_by_role("textbox", name="Ask anything...").click()
        expect(popover).to_have_count(0)
        self.page.reload(wait_until="domcontentloaded")
        expect(self.page.get_by_role("button", name="Settings", exact=True).last).to_be_enabled()
        self.page.get_by_role("button", name="Show MCP servers", exact=True).click()
        expect(popover.get_by_text("context7", exact=True)).to_be_visible()

    def test_mcp_stdio_editor_preserves_arguments_env_and_working_directory(self):
        self.page.get_by_role("button", name="Settings", exact=True).last.click()
        dialog = self.page.get_by_role("dialog", name="Settings", exact=True)
        dialog.get_by_role("switch", name="Enable MCP", exact=True).click()
        dialog.get_by_role("button", name="Add server", exact=True).click()
        dialog.get_by_label("Server ID", exact=True).fill("local-tools")
        dialog.get_by_role("combobox", name="Transport", exact=True).click()
        self.page.get_by_role("option", name="Stdio", exact=True).click()
        dialog.get_by_label("Command", exact=True).fill("npx")
        args = ["-y", "mcp-server", "C:/Program Files/work"]
        dialog.get_by_label("Arguments", exact=True).fill(json.dumps(args))
        dialog.get_by_role("button", name="Add row", exact=True).click()
        dialog.get_by_label("Environment variables: Key 1", exact=True).fill("TOKEN")
        dialog.get_by_label("Environment variables: Value 1", exact=True).fill(" secret ")
        dialog.get_by_label("Working directory (optional)", exact=True).fill("C:/work path")
        dialog.get_by_role("button", name="Apply server", exact=True).click()
        expect(dialog.get_by_text("Not saved", exact=True)).to_be_visible()
        dialog.get_by_role("button", name="Save", exact=True).click()
        expect(dialog).to_have_count(0)
        expected = {
            "type": "stdio", "enabled": True, "command": "npx", "args": args,
            "env": {"TOKEN": " secret "}, "cwd": "C:/work path",
        }
        self.assertEqual(self.fixture.mcp_config["servers"]["local-tools"], expected)
        self.page.get_by_role("button", name="Settings", exact=True).last.click()
        dialog.get_by_role("button", name="Edit server: local-tools", exact=True).click()
        self.assertEqual(json.loads(dialog.get_by_label("Arguments", exact=True).input_value()), args)
        expect(dialog.get_by_label("Environment variables: Value 1", exact=True)).to_have_value(" secret ")
        expect(dialog.get_by_label("Working directory (optional)", exact=True)).to_have_value("C:/work path")
        dialog.get_by_label("Command", exact=True).fill("node")
        dialog.get_by_role("button", name="Save", exact=True).click()
        expect(dialog).to_have_count(0)
        self.assertEqual(self.fixture.mcp_config["servers"]["local-tools"], {**expected, "command": "node"})
        self.page.get_by_role("button", name="Settings", exact=True).last.click()
        dialog.get_by_role("button", name="Delete: local-tools", exact=True).click()
        dialog.get_by_role("button", name="Save", exact=True).click()
        expect(dialog).to_have_count(0)
        self.assertEqual(self.fixture.mcp_config["servers"], {})

    def test_mobile_history_search_reaches_older_chats_and_restores_focus(self):
        page = self.page
        page.set_viewport_size({"width": 390, "height": 844})
        page.evaluate("""() => {
            const now = Date.now()
            localStorage.setItem('weaver-history', JSON.stringify(Array.from({length: 60}, (_, i) => ({
                id: String(i), title: 'Research ' + i, updatedAt: now - i, tags: i === 59 ? ['archive'] : []
            }))))
            localStorage.setItem('session_59', JSON.stringify([
                {id: 'q', role: 'user', content: 'Reopened study'}
            ]))
        }""")
        page.reload(wait_until="domcontentloaded")
        trigger = page.get_by_role("button", name="Expand sidebar")
        expect(trigger).to_have_attribute("aria-expanded", "false")
        expect(self.input).to_be_in_viewport()
        trigger.click()
        drawer = page.get_by_role("dialog", name="Workspace")
        expect(drawer).to_be_visible()
        page.keyboard.press("Escape")
        expect(trigger).to_be_focused()
        trigger.click()
        older = drawer.get_by_role("button", name="Research 59", exact=True)
        expect(older).to_have_count(0)
        search = drawer.get_by_role("searchbox", name="Search conversations")
        search.fill("missing study")
        expect(drawer.get_by_role("status")).to_have_text("No matching conversations")
        search.fill("ARCHIVE")
        older.click()
        expect(drawer).to_be_hidden()
        expect(page.get_by_text("Reopened study", exact=True)).to_be_visible()
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

    def test_sources_include_every_domain_and_clear_combined_filters(self):
        page = self.page
        page.evaluate("""() => {
            localStorage.setItem('weaver-history', JSON.stringify([{ id: 'a', title: 'Evidence' }]))
            localStorage.setItem('session_a', JSON.stringify([{
                id: 'm', role: 'assistant', content: 'Analysis [1]',
                sources: Array.from({length: 7}, (_, i) => ({
                    url: 'https://data' + i + '.example.org', title: 'Report ' + i
                }))
            }]))
        }""")
        page.reload(wait_until="domcontentloaded")
        page.get_by_role("button", name="Evidence", exact=True).click()
        domain = page.get_by_role("combobox", name="Filter sources by domain")
        domain.select_option("data6.example.org")
        expect(page.locator("[data-source-index]")).to_have_count(1)
        expect(page.locator('[data-source-index="7"]')).to_contain_text("Report 6")
        page.get_by_role("searchbox", name="Search by title, domain, or URL").fill("Report 1")
        expect(page.get_by_text("No sources match these filters.")).to_be_visible()
        page.get_by_role("button", name="Clear filters").click()
        expect(domain).to_have_value("")
        expect(page.locator("[data-source-index]")).to_have_count(7)

    def test_project_mobile_report_retry_and_history_refresh_preserve_draft(self):
        page = self.page
        page.set_viewport_size({"width": 390, "height": 844})
        workspace_id = "123456789abc4123a123456789abcdef"
        path = f"/api/workspaces/{workspace_id}"
        tasks = [
            {
                "id": f"{i:032x}",
                "artifact_id": f"aaaaaaaaaaaa40008000{i:012x}",
                "prompt": f"Study {i}",
                "workflow": "requirements-spec",
                "status": "completed",
            }
            for i in range(30)
        ]
        calls = []

        def project_data(route):
            suffix = urlparse(route.request.url).path.removeprefix(path)
            calls.append(suffix)
            status = 200
            if not suffix:
                data = {"id": workspace_id, "name": "Sample", "files": [], "runs": []}
            elif suffix == "/tasks":
                data = tasks
            elif suffix == "/schedules":
                data = []
            elif suffix.startswith("/deliverables/"):
                artifact_id = suffix.rsplit("/", 1)[1]
                index = int(artifact_id[-12:], 16)
                if index in (28, 29) and calls.count(suffix) == 1:
                    status, data = 503, {"detail": "Report unavailable"}
                else:
                    data = {
                        "id": artifact_id, "task_id": tasks[index]["id"],
                        "title": f"Report {index}", "content": f"Findings {index}", "sources": [],
                    }
                    if index == 29:
                        # Old revisions have no inline title or task ID for the original report.
                        data["based_on"] = tasks[28]["artifact_id"]
            else:
                status, data = 404, {}
            route.fulfill(status=status, json=data, headers={"Access-Control-Allow-Origin": "*"})

        page.route("**/api/workspaces/**", project_data)
        page.goto(f"{self.origin}/workspace?workspace_id={workspace_id}")
        expect(page.get_by_role("heading", name="Report 0")).to_be_in_viewport()
        page.get_by_role("button", name="New task", exact=True).click()
        prompt = page.get_by_label("Task prompt")
        prompt.fill("Keep this draft")
        page.get_by_role("button", name="Task history", exact=True).click()
        page.get_by_role("searchbox", name="Search tasks").fill("Study 29")
        page.get_by_role("button", name="Study 29").click()
        expect(page.get_by_role("alert").filter(has_text="Report unavailable")).to_be_visible()
        expect(page.get_by_text("Findings 0")).to_have_count(0)
        page.get_by_role("button", name="Retry", exact=True).click()
        expect(page.get_by_text("Findings 29")).to_be_visible()
        page.get_by_role("button", name="Retry", exact=True).click()
        expect(page.get_by_role("button", name="Report 28", exact=True)).to_be_visible()
        expect(page.get_by_text("Findings 29")).to_be_visible()
        page.get_by_role("button", name="Task history", exact=True).click()
        with page.expect_response("**/tasks"):
            page.get_by_role("button", name="Refresh tasks").click()
        page.get_by_role("button", name="New task", exact=True).click()
        expect(prompt).to_have_value("Keep this draft")
        page.get_by_role("button", name="Task results", exact=True).click()
        expect(page.get_by_text("Findings 29")).to_be_visible()
        self.assertEqual(
            [s for s in calls if s.startswith("/deliverables")],
            [f"/deliverables/{tasks[i]['artifact_id']}" for i in (0, 29, 29, 28, 28)],
        )
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        page.set_viewport_size({"width": 320, "height": 700})
        page.evaluate("localStorage.setItem('weaver-language', 'ja')")
        page.reload(wait_until="domcontentloaded")
        expect(page.get_by_role("heading", name="Report 0")).to_be_visible()
        expect(page.get_by_role("button", name="プロジェクトを編集")).to_be_in_viewport()
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        buttons = page.locator("header").locator("a,button").evaluate_all(
            "els => els.map(el => el.getBoundingClientRect().toJSON())"
        )
        for previous, current in zip(buttons, buttons[1:], strict=False):
            self.assertLessEqual(previous["right"], current["left"])

    def test_command_palette_keyboard_filter_and_reset_without_reload(self):
        page = self.page
        page.set_viewport_size({"width": 390, "height": 844})
        self.input.fill("/")
        menu = page.get_by_role("listbox", name="Commands")
        expect(menu).to_be_in_viewport()
        self.input.press("ArrowDown")
        expect(menu.get_by_role("option", selected=True)).to_contain_text("/ultra")
        self.input.press("Enter")
        expect(menu).to_be_hidden()
        expect(self.input).to_be_focused()
        expect(self.input).to_have_value("")
        expect(page.get_by_role("button", name="Deep Research", exact=True)).to_have_attribute(
            "aria-pressed", "true"
        )
        self.input.fill("/fix")
        expect(menu.get_by_role("option")).to_have_count(1)
        self.input.press("Escape")
        expect(menu).to_be_hidden()
        expect(self.input).to_have_value("/fix")
        self.input.fill("/explain")
        self.input.press("Enter")
        expect(self.input).to_have_value("Please explain this concept\n\n")
        page.evaluate("window.samePage = true")
        self.input.fill("/clear")
        self.input.press("Enter")
        expect(self.input).to_have_value("")
        self.assertTrue(page.evaluate("window.samePage"))
        self.assertEqual(len(self.fixture.submissions), 0)

    def test_voice_capture_stops_and_discards_late_results_across_chats(self):
        page = self.page
        page.evaluate("""() => {
            window.stops = 0
            window.asrCalls = 0
            const stream = { getTracks: () => [{stop() {window.stops++}}] }
            Object.defineProperty(navigator, 'mediaDevices', {
              value: {getUserMedia: async () => stream}
            })
            window.MediaRecorder = class {
              static isTypeSupported() {return true}
              start() {this.state = 'recording'}
              stop() {
                this.state = 'inactive'
                this.ondataavailable({data: new Blob(['sample'])})
                this.onstop()
              }
            }
            const originalFetch = window.fetch
            window.fetch = (url, options) => {
              if (String(url).endsWith('/api/asr/recognize')) {
                window.asrCalls++
                window.requestSignal = options.signal
                return new Promise(resolve => {
                  window.finishASR = () => resolve(Response.json({success:true, text:'Late result'}))
                })
              }
              return originalFetch(url, options)
            }
        }""")
        record = page.get_by_role("button", name="Record voice message")
        stop = page.get_by_role("button", name="Stop recording")
        new_chat = page.get_by_role("button", name="New Investigation")
        record.click()
        expect(stop).to_be_visible()
        new_chat.click()
        page.wait_for_function("window.stops === 1")
        self.assertEqual(page.evaluate("window.asrCalls"), 0)
        record.click()
        stop.click()
        page.wait_for_function("window.asrCalls === 1")
        new_chat.click()
        page.wait_for_function("window.requestSignal.aborted && window.stops === 2")
        self.input.fill("New draft")
        page.evaluate("window.finishASR()")
        expect(self.input).to_have_value("New draft")

    def test_draft_survives_navigation_and_ime_enter_does_not_send(self):
        self.choose_agent()
        self.input.fill("Remember 研究")
        self.input.evaluate("""el => el.dispatchEvent(new KeyboardEvent('keydown', {
            key: 'Enter', code: 'Enter', isComposing: true, bubbles: true, cancelable: true
        }))""")
        self.page.get_by_role("button", name="Library", exact=True).click()
        self.page.get_by_role("button", name="Dashboard", exact=True).click()
        expect(self.input).to_have_value("Remember 研究")
        self.assertEqual(len(self.fixture.submissions), 0)
        self.input.press("End")
        self.input.press("Shift+Enter")
        self.input.press("Enter")
        expect(self.page.get_by_text("Receipt saved", exact=True)).to_be_visible()
        self.assertEqual(len(self.fixture.submissions), 1)
        self.assertEqual(self.fixture.submissions[0].request["messages"][-1]["content"], "Remember 研究")
        expect(self.input).to_have_value("")

    def test_rich_reply_loads_math_code_and_saves_both_visible_replies(self):
        page = self.page
        content = "Study [1] and $x^2$\n\n```python\nprint(42)\n```"
        page.evaluate("""content => {
            localStorage.setItem('weaver-history', JSON.stringify([{id:'rich',title:'Rich reply'}]))
            localStorage.setItem('session_rich', JSON.stringify([
                {id:'a',role:'assistant',content:'Plain text'},
                {id:'b',role:'assistant',content,sources:[{title:'Study',url:'https://example.org/study'}]}
            ]))
        }""", content)
        page.reload(wait_until="domcontentloaded")
        page.get_by_role("button", name="Rich reply", exact=True).click()
        transcript = page.get_by_test_id("virtuoso-item-list")
        expect(transcript.locator(".katex")).to_be_visible()
        code = transcript.get_by_role("code").filter(has_text="print(42)")
        expect(code.locator(".token").first).to_be_visible()
        expect(code).to_have_text("print(42)")
        expect(transcript.get_by_role("button", name="Copy code")).to_be_visible()
        page.evaluate("""() => Object.defineProperty(navigator, 'clipboard', {
            value: {writeText: async () => {throw new Error('Clipboard unavailable')}}
        })""")
        transcript.get_by_role("button", name="Copy code").click()
        expect(page.get_by_text("Could not copy to the clipboard.", exact=True)).to_be_visible()
        expect(transcript.get_by_role("button", name="Copy code")).to_be_visible()
        buttons = transcript.get_by_role("button", name="Save to Library", exact=True)
        expect(buttons).to_have_count(2)
        buttons.last.click()
        buttons.first.click()
        saved = page.evaluate("JSON.parse(localStorage.getItem('weaver-artifacts')).map(x => x.content)")
        self.assertEqual(saved, ["Plain text", content])

    def test_agent_history_survives_reload_and_reopen(self):
        self.choose_agent()
        self.submit(f"Remember receipt {BOOKMARK}")
        expect(self.page.get_by_text("Receipt saved", exact=True)).to_be_visible()
        expect(self.status).to_have_text("Completed")
        self.submit("Which receipt was saved?")
        expect(self.page.get_by_text(f"The receipt is {BOOKMARK}", exact=True)).to_be_visible()
        self.page.reload(wait_until="domcontentloaded")
        self.page.get_by_role("button", name=f"Remember receipt {BOOKMARK}", exact=True).click()
        expect(
            self.page.get_by_role("button", name="Agent", exact=True, pressed=True)
        ).to_be_visible()
        self.submit("Which receipt did I mention first?")
        expect(self.page.get_by_text(f"The receipt is {BOOKMARK}", exact=True).last).to_be_visible()
        expect(self.status).to_have_text("Completed")
        requests = [run.request for run in self.fixture.submissions]
        self.assertEqual(len(requests), 3)
        self.assertTrue(requests[0]["conversation_id"])
        self.assertEqual(
            {request["conversation_id"] for request in requests}, {requests[0]["conversation_id"]}
        )
        self.assertEqual({request["search_mode"] for request in requests}, {"agent"})
        self.assertEqual(len({run.id for run in self.fixture.submissions}), 3)

    def test_reload_flushes_pending_text_and_resumes_at_the_saved_cursor(self):
        self.choose_agent()
        self.submit("Continue the report")
        expect(self.status).to_have_text("Running")
        run = self.fixture.submissions[-1]
        run.emit("text", {"content": "First paragraph"})
        transcript = self.page.get_by_test_id("virtuoso-item-list")
        expect(transcript).to_contain_text("First paragraph")
        # Hold the trailing save until pagehide, even on a slow CI browser.
        self.page.evaluate("""() => {
            const schedule = window.setTimeout
            window.setTimeout = (fn, ms, ...args) =>
                schedule(fn, ms === 250 ? 60000 : ms, ...args)
        }""")
        run.emit("text", {"content": " and second"})
        expect(transcript).to_contain_text("First paragraph and second")
        saved = self.page.evaluate(
            "id => JSON.parse(localStorage.getItem('research_' + id))",
            run.request["conversation_id"],
        )
        self.assertEqual(saved["lastEventId"], 3)
        self.assertEqual(saved["assistant"]["content"], "First paragraph")
        with self.page.expect_request(lambda r: r.method == "GET" and "/api/chat/sse/" in r.url):
            self.page.reload(wait_until="domcontentloaded")
        run.finish(" paragraph")
        expect(self.status).to_have_text("Completed")
        expect(transcript).to_contain_text("First paragraph and second paragraph")
        self.assertEqual(run.cursors, [4])
        self.assertEqual(len(self.fixture.submissions), 1)

    def test_reload_before_headers_reopens_tool_run_and_stops_it(self):
        self.choose_agent()
        with self.page.expect_request(
            lambda request: request.method == "POST" and "/api/chat/sse?" in request.url
        ):
            self.submit("Hold the response")
        self.assertTrue(self.fixture.run_started.wait(timeout=5))
        self.page.reload(wait_until="domcontentloaded")
        expect(self.status).to_have_text("Running")
        run = self.fixture.submissions[0]
        self.addCleanup(run.release_post.set)
        run.emit("tool", TOOL)
        run.emit("text", {"content": "Live tool reply"})
        expect(self.page.get_by_text("Live tool reply", exact=True)).to_be_visible()
        self.page.reload(wait_until="domcontentloaded")
        expect(self.page.get_by_text("Live tool reply", exact=True)).to_be_visible()
        run.emit("status", {"text": "Writing report"})
        expect(self.status.locator("..")).to_contain_text("Writing report")
        self.page.get_by_role("button", name="New Investigation").click()
        expect(self.page.get_by_text("Live tool reply", exact=True)).to_have_count(0)
        run.emit("text", {"content": " with report progress"})
        self.assertFalse(run.cancelled.is_set())
        self.page.get_by_role("button", name="Hold the response", exact=True).click()
        expect(
            self.page.get_by_text("Live tool reply with report progress", exact=True)
        ).to_be_visible()
        with self.page.expect_response(
            lambda response: response.request.method == "DELETE"
        ) as stopped:
            self.page.get_by_role("button", name="Stop generating").click()
        self.assertEqual(stopped.value.status, 202)
        expect(self.status).to_have_text("Cancelled")
        self.assertTrue(run.cancelled.is_set())
        self.assertEqual(len(self.fixture.submissions), 1)
        self.assertEqual(run.cursors, [0, 4, 5])
        expect(
            self.page.get_by_text("Live tool reply with report progress", exact=True)
        ).to_have_count(1)

    def test_approval_and_refusal_survive_reload(self):
        self.choose_agent()
        for approved in (True, False):
            with self.subTest(approved=approved):
                self.submit(f"Await approval {'yes' if approved else 'no'}")
                expect(self.status).to_have_text("Awaiting approval")
                self.page.reload(wait_until="domcontentloaded")
                approval = self.page.get_by_role("region", name="Tool approval required")
                expect(approval.get_by_text("write_note", exact=True)).to_be_visible()
                expect(approval.get_by_text('"path": "fixture.txt"', exact=False)).to_be_visible()
                choice = approval.get_by_role(
                    "button", name="Approve & Continue" if approved else "Reject"
                )
                expect(choice).to_be_enabled()
                choice.evaluate("button => {button.click(); button.click()}")
                expect(self.status).to_have_text("Completed")
                expect(
                    self.page.get_by_text(
                        "Tool approved and executed" if approved else "Tool rejected", exact=True
                    )
                ).to_be_visible()
                run = self.fixture.submissions[-1]
                self.assertEqual(run.approvals, [approved])
                self.assertEqual(run.decision_requests, 1)
                self.assertEqual(run.tool_executions, int(approved))
                self.assertEqual(run.cursors, [4, 4])
                expect(approval).to_have_count(0)

    def test_tool_output_preview_downloads_full_result(self):
        self.choose_agent()
        self.submit("Read large result")
        expect(self.status).to_have_text("Completed")
        panel = self.page.get_by_role("region", name="Artifacts", exact=True)
        expect(panel.get_by_text("Receipt preview", exact=True)).to_be_visible()
        with self.page.expect_download() as download:
            panel.get_by_role("link", name="Download Receipt lookup output").click()
        self.assertEqual(download.value.path().read_text(encoding="utf-8"), ARTIFACT_CONTENT)

    def test_insufficient_evidence_is_retryable_and_keeps_sources(self):
        self.page.get_by_role("button", name="Deep Research", exact=True).last.click()
        self.submit("Research the missing evidence")
        expect(self.status).to_have_text("Insufficient evidence")
        transcript = self.page.get_by_test_id("virtuoso-item-list")
        expect(transcript.get_by_role("link", name="Search log", exact=True)).to_be_visible()
        with self.page.expect_response(
            lambda response: response.request.method == "POST" and "/api/chat/sse?" in response.url
        ):
            self.page.get_by_role("button", name="Retry research").click()
        expect(self.status).to_have_text("Insufficient evidence")
        self.assertEqual(len(self.fixture.submissions), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
