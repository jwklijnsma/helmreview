"""Named Ollama servers, so you can choose which GPU box runs the model (e.g. amd / nvidia).

Configure them once and pick one per run (``--server amd``) or in the web UI:

    # ~/.helmreview.yml
    ollama_servers:
      amd: http://192.168.1.206:11434
      nvidia: http://192.168.1.177:11434
    ollama_server: amd            # the default; empty = use ollama_host

or with the environment: ``OLLAMA_SERVERS="amd=http://...:11434,nvidia=http://...:11434"``
and ``OLLAMA_SERVER=amd`` (the tool-specific ``<TOOL>_OLLAMA_SERVERS`` wins over both).
"""

from __future__ import annotations

import json
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")


def normalise_host(host: str) -> str:
    host = (host or "").strip().rstrip("/")
    if host and "://" not in host:
        host = "http://" + host
    return host.replace("://0.0.0.0", "://127.0.0.1")


def parse_servers(value) -> dict[str, str]:
    """Read servers from a dict ``{name: url}``, a list of ``name=url`` / ``{name, url}``,
    or a string ``"amd=http://a:11434,nvidia=http://b:11434"``. Bad entries are dropped."""
    if not value:
        return {}
    items: list[tuple] = []
    if isinstance(value, dict):
        for name, url in value.items():
            if isinstance(url, dict):
                url = url.get("url") or url.get("host")
            items.append((name, url))
    else:
        if isinstance(value, str):
            value = re.split(r"[,;\s]+", value)
        for entry in value:
            if isinstance(entry, dict):
                items.append((entry.get("name"), entry.get("url") or entry.get("host")))
                continue
            name, sep, url = str(entry).partition("=")
            if sep:
                items.append((name, url))
    out: dict[str, str] = {}
    for name, url in items:
        name = str(name or "").strip()
        url = normalise_host(str(url or ""))
        if SERVER_NAME_RE.match(name) and url:
            out[name] = url
    return out


def resolve(servers: dict[str, str], name: str, fallback_host: str) -> str:
    """The URL for server ``name``; ``fallback_host`` when no server is selected.
    Raises ValueError for a name that is not configured."""
    name = (name or "").strip()
    if not name:
        return fallback_host
    if name not in servers:
        known = ", ".join(sorted(servers)) or "none configured"
        raise ValueError(f"unknown Ollama server '{name}' (known: {known})")
    return servers[name]


def _probe(url: str, api_key: str, timeout: float) -> dict:
    req = urllib.request.Request(url.rstrip("/") + "/api/version")
    if api_key:
        req.add_header("Authorization", f"Bearer {api_key}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
        return {"ollama": str(data.get("version") or "?")}
    except Exception as exc:  # noqa: BLE001 - report any connection problem
        return {"ollama": None, "error": f"{exc.__class__.__name__}: {str(exc)[:120]}"}


def status(servers: dict[str, str], selected: str, api_key: str = "",
           timeout: float = 2.5) -> list[dict]:
    """Every configured server with its Ollama version (or error), probed in parallel."""
    if not servers:
        return []
    names = list(servers)
    with ThreadPoolExecutor(max_workers=min(8, len(names))) as pool:
        results = list(pool.map(lambda n: _probe(servers[n], api_key, timeout), names))
    return [{"name": n, "url": servers[n], "selected": n == selected, **r}
            for n, r in zip(names, results)]
