"""Named Ollama servers (amd / nvidia): config, CLI and the web UI picker."""

import argparse
import shutil
import subprocess
import threading
from pathlib import Path

import mock_ollama
import pytest
import requests

from helmreview import servers
from helmreview.cli import _apply_cli
from helmreview.config import load_config
from helmreview.web.server import ApiError, WebApp, build_argv, make_server

SAMPLE = Path(__file__).resolve().parent.parent / "examples" / "sample-repo"
TOKEN = "s3cret-token"
POST = {"X-Helmreview": "1", "Authorization": f"Bearer {TOKEN}"}
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def test_parse_servers_forms():
    want = {"amd": "http://192.168.1.206:11434", "nvidia": "http://192.168.1.177:11434"}
    assert servers.parse_servers("amd=192.168.1.206:11434, nvidia=http://192.168.1.177:11434/") == want
    assert servers.parse_servers(["amd=http://192.168.1.206:11434",
                                  {"name": "nvidia", "url": "http://192.168.1.177:11434"}]) == want
    assert servers.parse_servers({"amd": {"url": "http://192.168.1.206:11434"},
                                  "nvidia": "http://192.168.1.177:11434"}) == want
    # junk is dropped, not passed on
    assert servers.parse_servers("--evil=http://x,noequals,ok=") == {}
    assert servers.parse_servers(None) == {}


def test_resolve():
    srv = {"amd": "http://a:11434"}
    assert servers.resolve(srv, "", "http://default:11434") == "http://default:11434"
    assert servers.resolve(srv, "amd", "http://default:11434") == "http://a:11434"
    with pytest.raises(ValueError, match="unknown Ollama server 'nvidia'"):
        servers.resolve(srv, "nvidia", "")


@pytest.fixture()
def home(monkeypatch, tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    for var in ("OLLAMA_HOST", "OLLAMA_SERVERS", "OLLAMA_SERVER",
                "HELMREVIEW_OLLAMA_SERVERS", "HELMREVIEW_OLLAMA_SERVER"):
        monkeypatch.delenv(var, raising=False)
    return h


def test_config_env_and_default(home, monkeypatch, tmp_path):
    monkeypatch.setenv("OLLAMA_SERVERS", "amd=http://a:11434,nvidia=http://n:11434")
    monkeypatch.setenv("OLLAMA_SERVER", "nvidia")
    cfg, warnings = load_config(tmp_path)
    assert not warnings
    assert cfg.ollama_server == "nvidia" and cfg.ollama_host == "http://n:11434"
    # the tool-specific variable wins
    monkeypatch.setenv("HELMREVIEW_OLLAMA_SERVER", "amd")
    cfg, _ = load_config(tmp_path)
    assert cfg.ollama_host == "http://a:11434"
    # an unknown default warns and falls back to ollama_host
    monkeypatch.setenv("HELMREVIEW_OLLAMA_SERVER", "intel")
    cfg, warnings = load_config(tmp_path)
    assert cfg.ollama_server == "" and cfg.ollama_host == "http://localhost:11434"
    assert any("intel" in w for w in warnings)


def test_repo_config_cannot_add_servers(home, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".helmreview.yml").write_text(
        "ollama_servers: {evil: http://evil:11434}\nollama_server: evil\n")
    cfg, warnings = load_config(repo)
    assert cfg.ollama_servers == {} and cfg.ollama_host == "http://localhost:11434"
    assert sum("ignored in a repo config" in w for w in warnings) == 2


def test_cli_server_flag(home, monkeypatch, tmp_path):
    (home / ".helmreview.yml").write_text(
        "ollama_servers:\n  amd: http://a:11434\n  nvidia: http://n:11434\nollama_server: amd\n")
    cfg, _ = load_config(tmp_path)
    assert cfg.ollama_host == "http://a:11434"
    _apply_cli(cfg, argparse.Namespace(server="nvidia"))
    assert cfg.ollama_host == "http://n:11434" and cfg.ollama_server == "nvidia"
    with pytest.raises(SystemExit, match="unknown Ollama server"):
        _apply_cli(cfg, argparse.Namespace(server="nope"))


def test_build_argv_server():
    assert "--server=nvidia" in build_argv("scan", Path("/r"), {"server": "nvidia"})
    with pytest.raises(ApiError):
        build_argv("scan", Path("/r"), {"server": "--host=http://evil"})


@pytest.fixture()
def two_ollamas(home, monkeypatch):
    a, url_a = mock_ollama.start()
    n, url_n = mock_ollama.start()
    monkeypatch.setenv("OLLAMA_SERVERS", f"amd={url_a},nvidia={url_n},down=http://127.0.0.1:9")
    monkeypatch.setenv("OLLAMA_SERVER", "amd")
    yield url_a, url_n
    a.shutdown()
    n.shutdown()


@pytest.fixture()
def repos(tmp_path):
    root = tmp_path / "repos"
    repo = root / "infra"
    shutil.copytree(SAMPLE, repo)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return root


def test_web_server_picker(two_ollamas, repos, tmp_path):
    url_a, url_n = two_ollamas
    state = tmp_path / "state"
    app = WebApp([repos], TOKEN, state_dir=state)
    srv = make_server(app, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        st = requests.get(f"{base}/api/status", headers=AUTH).json()
        assert st["server"] == "amd" and st["default_server"] == "amd"
        assert st["server_source"] == "config" and st["ollama_host"] == url_a
        by_name = {s["name"]: s for s in st["servers"]}
        assert set(by_name) == {"amd", "nvidia", "down"}
        assert by_name["amd"]["ollama"] and by_name["amd"]["selected"]
        assert by_name["down"]["ollama"] is None and by_name["down"]["error"]

        r = requests.post(f"{base}/api/settings", json={"server": "nvidia"}, headers=POST)
        assert r.status_code == 200
        assert r.json() == {"server": "nvidia", "server_source": "ui", "persisted": True}
        st = requests.get(f"{base}/api/status", headers=AUTH).json()
        assert st["server"] == "nvidia" and st["ollama_host"] == url_n
        assert st["server_source"] == "ui"
        job = app.start_job("0:infra", "scan", {"no_llm": True})
        assert "--server=nvidia" in job.argv
        # only configured names; never a URL from the browser
        for bad in ("intel", "http://evil:11434", "--host=x"):
            assert requests.post(f"{base}/api/settings", json={"server": bad},
                                 headers=POST).status_code == 400
        assert requests.post(f"{base}/api/settings", json={"server": "amd"},
                             headers=AUTH).status_code == 403
        with pytest.raises(ApiError):
            app.start_job("0:infra", "fix", {"server": "intel"})
    finally:
        for j in list(app.jobs.values()):
            app.cancel_job(j.id)
        srv.shutdown()
    again = WebApp([repos], TOKEN, state_dir=state)
    assert again.effective_server() == "nvidia"
    assert again.set_server("")["server"] == "amd"
