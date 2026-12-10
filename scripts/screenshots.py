#!/usr/bin/env python3
"""Regenerate the screenshots in docs/assets/screenshots/.

Starts the real web UI on made-up sample repositories (copies of examples/sample-repo
with neutral names) and the fake Ollama from the tests, then photographs it with
Playwright. Nothing touches your network, your repos or a real model.

    pip install playwright && playwright install chromium
    python3 scripts/screenshots.py [--chrome PATH]
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

import mock_ollama

OUT = ROOT / "docs" / "assets" / "screenshots"
PKG = "helmreview"
# Made-up names only: never use real project, host or company names here.
MAIN = "acme-charts"
OTHERS = ["acme-apps", "acme-platform"]
SLOW = "acme-platform"          # scanned slowly so the jobs panel shows a running job
COMMIT_MSG = "webapp chart and raw manifests"


class _Mock(mock_ollama._Handler):
    """The test mock, with a release-like version and an optional slow repo."""

    def do_GET(self):
        if self.path == "/api/version":
            return self._send(200, {"version": "0.12.6"})
        return super().do_GET()

    def do_POST(self):
        if SLOW_ON.is_set():
            time.sleep(30)
        return super().do_POST()


SLOW_ON = threading.Event()


def start_mock() -> tuple[object, str]:
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Mock)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def make_repo(path: Path, msg: str) -> None:
    shutil.copytree(ROOT / "examples" / "sample-repo", path)
    env = {**os.environ, "GIT_AUTHOR_NAME": "Example", "GIT_AUTHOR_EMAIL": "dev@example.org",
           "GIT_COMMITTER_NAME": "Example", "GIT_COMMITTER_EMAIL": "dev@example.org"}
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", msg]):
        subprocess.run(["git", *cmd], cwd=path, check=True, env=env)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--chrome", help="Chromium/Chrome binary (default: Playwright's)")
    a = ap.parse_args()
    from playwright.sync_api import sync_playwright

    tmp = Path(tempfile.gettempdir()) / "srv"    # shown in the UI as /tmp/srv/git/<repo>
    shutil.rmtree(tmp, ignore_errors=True)
    repos = tmp / "git"
    make_repo(repos / MAIN, COMMIT_MSG)
    for name in OTHERS:
        make_repo(repos / name, "Initial commit")

    ollama, url = start_mock()
    os.environ.update({"OLLAMA_HOST": url, "HOME": str(tmp / "home")})
    (tmp / "home").mkdir()
    port = 18765
    srv = subprocess.Popen([sys.executable, "-m", PKG, "serve", "--root", str(repos), "--no-auth",
                            "--port", str(port), "--upload-dir", str(tmp / "uploads")],
                           env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
    base = f"http://127.0.0.1:{port}"
    OUT.mkdir(parents=True, exist_ok=True)

    def shot(page, name):
        page.evaluate("document.querySelectorAll('.toasts').forEach(e => e.style.display = 'none')")
        time.sleep(0.6)
        page.screenshot(path=str(OUT / f"{name}.png"))
        print(f"  {(OUT / name).relative_to(ROOT)}.png")

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=a.chrome) if a.chrome else p.chromium.launch()
            pg = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
            for _ in range(50):
                try:
                    pg.goto(base + "/")
                    break
                except Exception:  # noqa: BLE001 - server not up yet
                    time.sleep(0.2)
            repo = pg.locator(".repo-list >> text=" + MAIN)
            repo.click()
            pg.click(".actions >> text=Scan")
            pg.wait_for_selector(".finding", timeout=40_000)
            shot(pg, "findings")

            pg.click(".seg >> text=Model")
            pg.locator(".finding").first.click()
            pg.wait_for_selector(".f-detail")
            shot(pg, "finding-detail")

            pg.click(".actions >> text=Preview fixes")
            pg.click(".tabs >> text=Fixes")
            pg.wait_for_selector(".diff-file", timeout=40_000)
            pg.mouse.wheel(0, -5000)
            shot(pg, "fixes")
            pg.locator(".diff-file").first.scroll_into_view_if_needed()
            pg.mouse.wheel(0, 400)
            shot(pg, "fix-diff")

            pg.locator(".repo-list >> text=" + OTHERS[0]).click()
            pg.click(".actions >> text=Scan")
            pg.click(".tabs >> text=Findings")
            pg.wait_for_selector(".finding", timeout=40_000)
            SLOW_ON.set()
            pg.locator(".repo-list >> text=" + SLOW).click()
            pg.click(".actions >> text=Scan")
            pg.click(".tabs >> text=Fixes")
            time.sleep(3)
            pg.click(".jobs-pill")
            pg.wait_for_selector(".jobs-panel")
            pg.locator(".jobs-panel .job-row >> text=Log").first.click()
            pg.wait_for_selector(".jobs-panel .log")
            shot(pg, "jobs")
            browser.close()
    finally:
        SLOW_ON.clear()
        srv.terminate()
        ollama.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
