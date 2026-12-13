"""Compare two production builds using the same local chat fixture and browser."""

import argparse
import os
import subprocess
import unittest
from pathlib import Path
from statistics import median

from playwright.sync_api import expect

from scripts.web_e2e import (
    BOOKMARK,
    WEB,
    ChatBrowserTests,
    free_port,
    stop_app,
    wait_until_listening,
)


class ChatBenchmark(ChatBrowserTests):
    baseline: Path
    trace_enabled = False

    def measure(self, origin):
        # route_request uses self.origin to allow only the current local build.
        self.origin = origin
        page = self.page
        page.goto(origin, wait_until="domcontentloaded")
        page.evaluate("""() => {
            localStorage.clear()
            const now = Date.now()
            const history = Array.from({length: 1000}, (_, i) => ({
                id: String(i), title: 'Research session ' + i,
                updatedAt: now - i, createdAt: now - i, tags: []
            }))
            localStorage.setItem('weaver-history', JSON.stringify(history))
        }""")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function(
            """() => document.querySelector('[aria-label="Research session 0"]')?.offsetHeight > 0"""
        )
        load_ms = page.evaluate("""() => new Promise(resolve => requestAnimationFrame(() =>
            requestAnimationFrame(() => resolve(performance.now()))))""")
        self.assertEqual(1000, page.evaluate("JSON.parse(localStorage.getItem('weaver-history')).length"))
        scripts = page.evaluate("""() => performance.getEntriesByType('resource')
            .filter(e => e.name.includes('/chunks/') && e.name.endsWith('.js'))
            .reduce((sum, e) => sum + e.encodedBodySize, 0)""")
        self.assertGreater(scripts, 0)
        self.choose_agent()
        prompt = f"Remember receipt {BOOKMARK}"
        # Time propagation through React's delegated input handler, excluding paint.
        self.input.evaluate("""el => {
            window.keyTimes = []
            let start
            el.addEventListener('input', () => { start = performance.now() }, {capture: true})
            window.addEventListener('input', event => {
                if (event.target === el) window.keyTimes.push(performance.now() - start)
            })
        }""")
        self.input.press_sequentially(prompt)
        expect(self.input).to_have_value(prompt)
        key_times = page.evaluate("window.keyTimes")
        self.assertEqual(len(key_times), len(prompt))
        submissions = len(self.fixture.submissions)
        page.evaluate("""() => {
            document.addEventListener('keydown', () => window.started = performance.now(),
                {once: true, capture: true})
            window.answerTime = new Promise(resolve => {
                const observer = new MutationObserver(() => {
                    const list = document.querySelector('[data-testid="virtuoso-item-list"]')
                    if (list?.innerText.includes('Receipt saved')) {
                        observer.disconnect()
                        requestAnimationFrame(() => requestAnimationFrame(() =>
                            resolve(performance.now() - window.started)))
                    }
                })
                observer.observe(document.body, {subtree: true, childList: true, characterData: true})
            })
        }""")
        self.input.press("Enter")
        expect(page.get_by_text("Receipt saved", exact=True)).to_be_visible(timeout=25_000)
        answer_ms = page.evaluate("window.answerTime")
        expect(self.status).to_have_text("Completed")
        self.assertEqual(len(self.fixture.submissions), submissions + 1)
        self.assertEqual(self.fixture.submissions[-1].request["messages"][-1]["content"], prompt)
        return load_ms, median(key_times), answer_ms, scripts

    def start_baseline(self):
        port = free_port()
        log = self.output / "baseline.log"
        with log.open("w", encoding="utf-8") as output:
            app = subprocess.Popen(
                [
                    "node", "node_modules/next/dist/bin/next", "start", str(self.baseline),
                    "--hostname", "127.0.0.1", "--port", str(port),
                ],
                cwd=WEB,
                env={**os.environ, "NODE_PATH": str(WEB / "node_modules")},
                stdout=output,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        self.addCleanup(stop_app, app)
        wait_until_listening(app, port, log)
        return f"http://127.0.0.1:{port}"

    def compare(self):
        builds = {"before": self.start_baseline(), "after": self.origin}
        samples = {key: [] for key in builds}
        for i in range(6):
            for key, origin in builds.items():
                sample = self.measure(origin)
                if i:
                    samples[key].append(sample)
        for key, times in samples.items():
            metrics = ("history ms", "input handler ms", "answer ms", "initial JS bytes")
            for label, values in zip(metrics, zip(*times, strict=True), strict=True):
                print(f"{key} {label}: median {median(values):.2f}, range {min(values):.2f}..{max(values):.2f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, help="Directory containing the baseline .next build")
    ChatBenchmark.baseline = parser.parse_args().baseline.resolve()
    suite = unittest.TestSuite([ChatBenchmark("compare")])
    raise SystemExit(not unittest.TextTestRunner().run(suite).wasSuccessful())
