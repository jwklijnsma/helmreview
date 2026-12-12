"""Optional OIDC login (authentik or any OpenID Connect provider) for the web UI.

Standard library + requests only. Authorization code flow with PKCE, `state` and `nonce`.
The ID token comes straight from the provider's token endpoint over TLS with the client
secret, so its signature is not checked again (OpenID Connect Core 3.1.3.7, rule 6); issuer,
audience, expiry and nonce are.

Configured by environment (PREFIX = HELMREVIEW):
  PREFIX_OIDC_ISSUER              e.g. https://authentik.example.com/application/o/helmreview/
  PREFIX_OIDC_CLIENT_ID
  PREFIX_OIDC_CLIENT_SECRET       or PREFIX_OIDC_CLIENT_SECRET_FILE
  PREFIX_PUBLIC_URL               the URL users open, e.g. https://fixplan.example.com
  PREFIX_OIDC_ALLOWED_GROUPS      optional, comma separated: only members may log in
  PREFIX_OIDC_SESSION_HOURS       optional, default 12

Sessions live in memory: a restart means logging in again (one click with an IdP session).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
from urllib.parse import urlencode

import requests

PENDING_SECONDS = 600
MAX_PENDING = 1000


class OIDCError(Exception):
    pass


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _jwt_payload(token: str) -> dict:
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError) as exc:
        raise OIDCError("malformed ID token") from exc


class OIDC:
    def __init__(self, issuer: str, client_id: str, client_secret: str, public_url: str,
                 allowed_groups: list[str] | None = None, session_hours: float = 12,
                 cookie: str = "oidc_session", timeout: float = 10):
        self.issuer = issuer if issuer.endswith("/") else issuer + "/"
        self.client_id = client_id
        self.client_secret = client_secret
        self.public_url = public_url.rstrip("/")
        self.redirect_uri = self.public_url + "/auth/callback"
        self.allowed_groups = [g for g in (allowed_groups or []) if g]
        self.session_seconds = int(session_hours * 3600)
        self.cookie = cookie
        self.timeout = timeout
        self._meta: dict | None = None
        self._pending: dict[str, dict] = {}
        self._sessions: dict[str, dict] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, prefix: str, cookie: str) -> OIDC | None:
        env = os.environ
        issuer = env.get(f"{prefix}_OIDC_ISSUER", "").strip()
        if not issuer:
            return None
        secret = env.get(f"{prefix}_OIDC_CLIENT_SECRET", "").strip()
        secret_file = env.get(f"{prefix}_OIDC_CLIENT_SECRET_FILE", "").strip()
        if not secret and secret_file:
            with open(secret_file, encoding="utf-8") as f:
                secret = f.read().strip()
        client_id = env.get(f"{prefix}_OIDC_CLIENT_ID", "").strip()
        public_url = env.get(f"{prefix}_PUBLIC_URL", "").strip()
        missing = [n for n, v in (("CLIENT_ID", client_id), ("CLIENT_SECRET", secret),
                                  ("PUBLIC_URL", public_url)) if not v]
        if missing:
            raise OIDCError(f"{prefix}_OIDC_ISSUER is set but not: "
                            + ", ".join(f"{prefix}_{m}" if m == "PUBLIC_URL" else f"{prefix}_OIDC_{m}"
                                        for m in missing))
        groups = [g.strip() for g in env.get(f"{prefix}_OIDC_ALLOWED_GROUPS", "").split(",")]
        hours = float(env.get(f"{prefix}_OIDC_SESSION_HOURS", "12") or 12)
        return cls(issuer, client_id, secret, public_url, groups, hours, cookie)

    # -- provider metadata -------------------------------------------------------------
    def metadata(self) -> dict:
        if self._meta is None:
            r = requests.get(self.issuer + ".well-known/openid-configuration", timeout=self.timeout)
            r.raise_for_status()
            meta = r.json()
            if meta.get("issuer", "").rstrip("/") != self.issuer.rstrip("/"):
                raise OIDCError("issuer in the discovery document does not match")
            self._meta = meta
        return self._meta

    # -- login ---------------------------------------------------------------------------
    def login_url(self, next_path: str = "/") -> str:
        state, nonce, verifier = (secrets.token_urlsafe(24), secrets.token_urlsafe(24),
                                  secrets.token_urlsafe(48))
        now = time.time()
        with self._lock:
            for k in [k for k, v in self._pending.items() if v["t"] < now - PENDING_SECONDS]:
                del self._pending[k]
            if len(self._pending) >= MAX_PENDING:
                raise OIDCError("too many logins in progress")
            self._pending[state] = {"nonce": nonce, "verifier": verifier, "t": now,
                                    "next": next_path if next_path.startswith("/") and
                                    not next_path.startswith("//") else "/"}
        challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
        query = urlencode({"response_type": "code", "client_id": self.client_id,
                           "redirect_uri": self.redirect_uri, "scope": "openid profile email",
                           "state": state, "nonce": nonce, "code_challenge": challenge,
                           "code_challenge_method": "S256"})
        return f"{self.metadata()['authorization_endpoint']}?{query}"

    def callback(self, params: dict) -> tuple[str, str]:
        """Finish a login: returns (session id, path to go to)."""
        if params.get("error"):
            raise OIDCError(f"login refused: {str(params['error'])[:80]}")
        state, code = params.get("state", ""), params.get("code", "")
        with self._lock:
            pending = self._pending.pop(state, None)
        if not pending or pending["t"] < time.time() - PENDING_SECONDS:
            raise OIDCError("login expired or not started here, try again")
        if not code:
            raise OIDCError("no authorization code")
        r = requests.post(self.metadata()["token_endpoint"], timeout=self.timeout,
                          auth=(self.client_id, self.client_secret),
                          data={"grant_type": "authorization_code", "code": code,
                                "redirect_uri": self.redirect_uri,
                                "code_verifier": pending["verifier"]})
        if r.status_code != 200:
            raise OIDCError(f"token endpoint answered {r.status_code}")
        claims = _jwt_payload(r.json().get("id_token", ""))
        aud = claims.get("aud")
        auds = aud if isinstance(aud, list) else [aud]
        if str(claims.get("iss", "")).rstrip("/") != self.issuer.rstrip("/"):
            raise OIDCError("ID token from another issuer")
        if self.client_id not in auds:
            raise OIDCError("ID token for another client")
        if float(claims.get("exp", 0)) < time.time():
            raise OIDCError("ID token expired")
        if claims.get("nonce") != pending["nonce"]:
            raise OIDCError("nonce mismatch")
        groups = claims.get("groups") or []
        if self.allowed_groups and not set(self.allowed_groups) & set(groups):
            raise OIDCError("your account is not in a group that may use this app")
        sid = secrets.token_urlsafe(32)
        user = claims.get("preferred_username") or claims.get("email") or claims.get("sub", "")
        with self._lock:
            now = time.time()
            for k in [k for k, v in self._sessions.items() if v["exp"] < now]:
                del self._sessions[k]
            self._sessions[sid] = {"user": str(user)[:120], "exp": now + self.session_seconds}
        return sid, pending["next"]

    # -- sessions ------------------------------------------------------------------------
    def user(self, sid: str | None) -> str | None:
        if not sid:
            return None
        with self._lock:
            s = self._sessions.get(sid)
            if not s:
                return None
            if s["exp"] < time.time():
                del self._sessions[sid]
                return None
            return s["user"]

    def logout(self, sid: str | None) -> str:
        """End the local session; returns where to send the browser."""
        if sid:
            with self._lock:
                self._sessions.pop(sid, None)
        try:
            end = self.metadata().get("end_session_endpoint")
        except (requests.RequestException, OIDCError, ValueError):
            end = None
        return end or "/"

    def cookie_header(self, sid: str, max_age: int | None = None) -> str:
        secure = "; Secure" if self.public_url.startswith("https://") else ""
        age = self.session_seconds if max_age is None else max_age
        # Lax, not Strict: the browser comes back from the provider on a cross-site redirect
        return f"{self.cookie}={sid}; Path=/; HttpOnly; SameSite=Lax; Max-Age={age}{secure}"
