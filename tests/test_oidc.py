"""Single sign-on (web/oidc.py + the /auth/* routes) against a fake OIDC provider."""
import base64
import http.client
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import pytest

from helmreview.web.oidc import OIDC, OIDCError
from helmreview.web.server import make_server


def _jwt(claims: dict) -> str:
    def enc(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"


class FakeIdP:
    """Discovery + token endpoint. The test sets the claims the next token carries."""

    def __init__(self):
        self.claims: dict = {}
        self.token_status = 200
        self.last: dict = {}
        idp = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, data):
                body = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.endswith("/.well-known/openid-configuration"):
                    return self._json(200, {"issuer": idp.issuer,
                                            "authorization_endpoint": idp.base + "/authorize",
                                            "token_endpoint": idp.base + "/token",
                                            "end_session_endpoint": idp.base + "/end"})
                return self._json(404, {})

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                idp.last = {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode()).items()}
                if idp.token_status != 200:
                    return self._json(idp.token_status, {"error": "invalid_grant"})
                return self._json(200, {"access_token": "at", "id_token": _jwt(idp.claims)})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.issuer = self.base + "/application/o/helmreview/"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class StubApp:
    """Only what the auth paths of the handler touch."""

    def __init__(self, oidc):
        self.token = "tok-123"
        self.oidc = oidc
        self.sso_header = ""
        self.trusted_proxies = []

    def check_token(self, candidate):
        return candidate == self.token

    def sso_user(self, peer, headers):
        return None


@pytest.fixture
def idp():
    i = FakeIdP()
    yield i
    i.close()


@pytest.fixture
def port(idp):
    oidc = OIDC(idp.issuer, "helmreview", "s3cret", "http://helmreview.test", ["homelab-admins"],
                cookie="helmreview_session")
    srv = make_server(StubApp(oidc), "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def get(port, path, cookie="", bearer=""):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {}
    if cookie:
        headers["Cookie"] = cookie
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    c.request("GET", path, headers=headers)
    r = c.getresponse()
    r.read()
    return r.status, dict(r.getheaders())


def login(idp, port, groups=("homelab-admins",), nonce=None, iss=None, aud="helmreview", exp=None):
    status, h = get(port, "/auth/login")
    assert status == 302
    q = parse_qs(urlparse(h["Location"]).query)
    assert q["code_challenge_method"] == ["S256"]
    assert q["redirect_uri"] == ["http://helmreview.test/auth/callback"]
    idp.claims = {"iss": iss or idp.issuer, "aud": aud, "exp": exp or time.time() + 300,
                  "nonce": nonce or q["nonce"][0], "preferred_username": "akadmin",
                  "groups": list(groups)}
    return get(port, "/auth/callback?" + urlencode({"code": "c0de", "state": q["state"][0]})), q


def test_index_sends_browser_to_login(port):
    status, h = get(port, "/")
    assert status == 302 and h["Location"] == "/auth/login"


def test_full_login_and_logout(port, idp):
    (status, h), _ = login(idp, port)
    assert status == 302 and h["Location"] == "/"
    cookie = h["Set-Cookie"].split(";")[0]
    assert cookie.startswith("helmreview_session=") and "SameSite=Lax" in h["Set-Cookie"]
    assert idp.last["code_verifier"] and idp.last["code"] == "c0de"
    assert get(port, "/api/__no_such_route__")[0] == 401
    assert get(port, "/api/__no_such_route__", cookie)[0] != 401
    status, h = get(port, "/auth/logout", cookie)
    assert status == 302 and h["Location"] == idp.base + "/end"
    assert get(port, "/api/__no_such_route__", cookie)[0] == 401


def test_state_is_single_use(port, idp):
    (status, _), q = login(idp, port)
    assert status == 302
    assert get(port, "/auth/callback?" + urlencode({"code": "c0de", "state": q["state"][0]}))[0] == 403


@pytest.mark.parametrize("kw", [{"groups": ("users",)}, {"nonce": "evil"}, {"iss": "http://evil/"},
                                {"aud": "other"}, {"exp": 1}])
def test_bad_tokens_are_refused(port, idp, kw):
    (status, h), _ = login(idp, port, **kw)
    assert status == 403 and "Set-Cookie" not in h


def test_token_endpoint_error(port, idp):
    idp.token_status = 400
    (status, _), _ = login(idp, port)
    assert status == 403


def test_bearer_token_still_works(port):
    assert get(port, "/api/__no_such_route__", bearer="tok-123")[0] != 401


def test_open_redirect_blocked(idp):
    o = OIDC(idp.issuer, "helmreview", "s", "http://x")
    o.login_url("//evil.example/")
    assert next(iter(o._pending.values()))["next"] == "/"


def test_from_env(monkeypatch, tmp_path):
    assert OIDC.from_env("HELMREVIEW", "c") is None
    monkeypatch.setenv("HELMREVIEW_OIDC_ISSUER", "https://idp/application/o/helmreview/")
    with pytest.raises(OIDCError):
        OIDC.from_env("HELMREVIEW", "c")
    sf = tmp_path / "secret"
    sf.write_text("from-file\n")
    monkeypatch.setenv("HELMREVIEW_OIDC_CLIENT_ID", "helmreview")
    monkeypatch.setenv("HELMREVIEW_OIDC_CLIENT_SECRET_FILE", str(sf))
    monkeypatch.setenv("HELMREVIEW_PUBLIC_URL", "https://helmreview.example/")
    monkeypatch.setenv("HELMREVIEW_OIDC_ALLOWED_GROUPS", "a, b")
    o = OIDC.from_env("HELMREVIEW", "c")
    assert o.client_secret == "from-file" and o.allowed_groups == ["a", "b"]
    assert o.redirect_uri == "https://helmreview.example/auth/callback"
    assert "Secure" in o.cookie_header("x")
