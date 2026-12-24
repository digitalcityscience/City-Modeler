"""Fetching 3D Tiles: HTTP(S) or local files, a disk cache, and authentication (3DT-1).

Authentication rules:

- Credentials are sent only to the endpoint's own origin (scheme + host + port of the root
  tileset URL). Child tilesets and content on another origin are fetched without them, and a
  redirect to another origin drops them.
- Credentials are never sent over plain HTTP, except to localhost.
- Secrets live in ``citydb.credentials`` (session memory, and the OS keychain on request); this
  module receives them at call time and never writes them anywhere. Error texts are redacted.
- Authenticated responses are cached apart from public ones, in a folder named by a salted,
  slow hash of (origin, method, secret): another credential or OS user never reads them.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import secrets as _secrets
import shutil
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import unquote, urlparse


class Unsupported(Exception):
    """A structure or format this reader does not handle; ``code`` is stable for reports/tests."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail = code, detail


AUTH_NONE, AUTH_BASIC, AUTH_BEARER, AUTH_HEADERS = "NONE", "BASIC", "BEARER", "HEADERS"
AUTH_KINDS = (AUTH_NONE, AUTH_BASIC, AUTH_BEARER, AUTH_HEADERS)
USER_AGENT = "City-Modeler-3DTiles/1"
CREDENTIAL_KEY_PREFIX = "3dtiles"


def origin(url: str) -> str:
    """``scheme://host:port`` (default ports made explicit), lower case; '' for files."""
    u = urlparse(url)
    if u.scheme not in ("http", "https"):
        return ""
    port = u.port or (443 if u.scheme == "https" else 80)
    return f"{u.scheme}://{(u.hostname or '').lower()}:{port}"


def credential_key(endpoint_url: str, kind: str, header_name: str = "") -> str:
    """Key of a secret in ``citydb.credentials``: per origin and method (never per path)."""
    extra = f"|{header_name.strip().lower()}" if kind == AUTH_HEADERS else ""
    return f"{CREDENTIAL_KEY_PREFIX}|{origin(endpoint_url)}|{kind}{extra}"


@dataclass
class Auth:
    """Credentials for one endpoint origin. ``repr`` hides the secrets."""
    kind: str = AUTH_NONE
    username: str = ""
    password: str = field(default="", repr=False)
    token: str = field(default="", repr=False)
    headers: dict = field(default_factory=dict, repr=False)   # name -> value (custom headers)

    def secret_values(self) -> list:
        return [v for v in (self.password, self.token, *self.headers.values()) if v]

    def http_headers(self) -> dict:
        if self.kind == AUTH_BASIC:
            raw = f"{self.username}:{self.password}".encode()
            return {"Authorization": "Basic " + base64.b64encode(raw).decode()}
        if self.kind == AUTH_BEARER:
            return {"Authorization": f"Bearer {self.token}"}
        if self.kind == AUTH_HEADERS:
            return {k: v for k, v in self.headers.items() if k}
        return {}

    def validate(self) -> None:
        if self.kind not in AUTH_KINDS:
            raise ValueError(f"unknown authentication method {self.kind!r}")
        if self.kind == AUTH_BASIC and not (self.username and self.password):
            raise ValueError("Basic authentication needs a user name and a password")
        if self.kind == AUTH_BEARER and not self.token:
            raise ValueError("Bearer authentication needs a token")
        if self.kind == AUTH_HEADERS:
            if not self.headers or not all(k.strip() and v for k, v in self.headers.items()):
                raise ValueError("Custom header authentication needs a header name and a value")
            bad = [k for k in self.headers if not _token_chars(k)]
            if bad:
                raise ValueError(f"not a valid HTTP header name: {bad[0]!r}")

    # stored form in the credential store (one string per origin + method)
    def to_secret(self) -> str:
        if self.kind == AUTH_BASIC:
            return json.dumps({"u": self.username, "p": self.password})
        if self.kind == AUTH_BEARER:
            return self.token
        if self.kind == AUTH_HEADERS:
            return json.dumps(self.headers)
        return ""

    @classmethod
    def from_secret(cls, kind: str, secret: str) -> "Auth":
        if kind == AUTH_BASIC:
            d = json.loads(secret)
            return cls(kind, username=d.get("u", ""), password=d.get("p", ""))
        if kind == AUTH_BEARER:
            return cls(kind, token=secret)
        if kind == AUTH_HEADERS:
            return cls(kind, headers=dict(json.loads(secret)))
        return cls()


def _token_chars(name: str) -> bool:
    import re
    return bool(re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name))


def redact(text: str, auth: Auth | None) -> str:
    """``text`` without any secret or auth header value of ``auth``."""
    out = str(text)
    if auth is not None:
        for v in sorted([*auth.secret_values(), *auth.http_headers().values()], key=len, reverse=True):
            if v:
                out = out.replace(v, "***")
    return out


# ----------------------------------------------------------------------------- cache

def default_cache_root() -> str:
    from ..browse.index_cache import default_cache_dir
    return os.path.join(os.path.dirname(default_cache_dir()), "tiles")


def _salt(root: str) -> bytes:
    path = os.path.join(root, ".salt")
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        if len(data) >= 16:
            return data
    except OSError:
        pass
    os.makedirs(root, exist_ok=True)
    data = _secrets.token_bytes(32)
    with open(path, "wb") as fh:
        fh.write(data)
    return data


def cache_namespace(root: str, endpoint_url: str, auth: Auth | None) -> str:
    """'public', or 'auth-<hash>' that only the same origin + method + secret reproduces."""
    if auth is None or auth.kind == AUTH_NONE:
        return "public"
    material = f"{origin(endpoint_url)}|{auth.kind}|{auth.username}|{auth.to_secret()}".encode()
    return "auth-" + hashlib.pbkdf2_hmac("sha256", material, _salt(root), 100_000)[:12].hex()


def _cache_path(root: str, namespace: str, url: str) -> str:
    u = urlparse(url)
    parts = [p for p in unquote(u.path).split("/") if p not in ("", ".", "..")]
    name = os.path.join(root, namespace, (u.hostname or "local").lower() + (f"_{u.port}" if u.port else ""), *parts)
    if u.query:
        name += "_q" + hashlib.sha1(u.query.encode()).hexdigest()[:10]
    return name


# ----------------------------------------------------------------------------- fetch

class _ScopedRedirect(urllib.request.HTTPRedirectHandler):
    """Follows redirects; the auth headers come back only on the endpoint's own origin."""

    def __init__(self, allowed_origin: str, headers: dict):
        super().__init__()
        self.allowed_origin, self.auth_headers = allowed_origin, headers

    def redirect_request(self, req, fp, code, msg, hdrs, newurl):
        new = super().redirect_request(req, fp, code, msg, hdrs, newurl)
        same = origin(newurl) == self.allowed_origin
        secure = urlparse(newurl).scheme == "https" or _local_http(newurl)
        if new is not None and self.auth_headers and same and secure:
            for k, v in self.auth_headers.items():
                new.add_unredirected_header(k, v)
        return new


def _local_http(url: str) -> bool:
    return (urlparse(url).hostname or "") in ("localhost", "127.0.0.1", "::1")


class Fetcher:
    """GET with cache. Thread-safe enough for one worker; counts requests and bytes."""

    def __init__(self, endpoint_url: str, auth: Auth | None = None, cache_root: str | None = None,
                 timeout: float = 60.0, use_cache: bool = True, cancelled=lambda: False):
        self.endpoint_url = endpoint_url
        self.allowed_origin = origin(endpoint_url)
        self.auth = auth if auth is not None and auth.kind != AUTH_NONE else None
        if self.auth is not None:
            self.auth.validate()
            if urlparse(endpoint_url).scheme != "https" and not _local_http(endpoint_url):
                raise ValueError("credentials are only sent over HTTPS (or to localhost); "
                                 "use an https:// endpoint URL")
        self.cache_root = cache_root or default_cache_root()
        self.use_cache = use_cache
        self.timeout, self.cancelled = timeout, cancelled
        self._ns_auth = cache_namespace(self.cache_root, endpoint_url, self.auth) if use_cache else ""
        self.stats = {"requests": 0, "bytes_downloaded": 0, "cache_hits": 0, "bytes_cached": 0,
                      "authenticated_requests": 0}

    def sends_auth_to(self, url: str) -> bool:
        return self.auth is not None and origin(url) == self.allowed_origin

    def namespace_for(self, url: str) -> str:
        return self._ns_auth if self.sends_auth_to(url) else "public"

    def get(self, url: str, *, cache: bool = True) -> bytes:
        if self.cancelled():
            raise InterruptedError("cancelled")
        u = urlparse(url)
        if u.scheme in ("", "file"):
            path = unquote(u.path) if u.scheme == "file" else url
            if os.name == "nt" and len(path) > 2 and path[0] == "/" and path[2] == ":":
                path = path[1:]
            try:
                with open(path, "rb") as fh:
                    return fh.read()
            except OSError as exc:
                raise Unsupported("FETCH_FAILED", f"{url}: {exc.strerror}") from None
        if u.scheme not in ("http", "https"):
            raise Unsupported("URL_SCHEME", u.scheme)
        target = _cache_path(self.cache_root, self.namespace_for(url), url) if self.use_cache and cache else None
        if target and os.path.isfile(target):
            self.stats["cache_hits"] += 1
            with open(target, "rb") as fh:
                data = fh.read()
            self.stats["bytes_cached"] += len(data)
            return data
        data = self._download(url)
        if target:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            tmp = target + ".part"
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, target)
        return data

    def _download(self, url: str) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        headers = self.auth.http_headers() if self.sends_auth_to(url) else {}
        for k, v in headers.items():
            req.add_unredirected_header(k, v)   # a redirect never carries them on by itself
        opener = urllib.request.build_opener(_ScopedRedirect(self.allowed_origin, headers))
        try:
            with opener.open(req, timeout=self.timeout) as r:
                data = r.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise Unsupported("AUTH_REQUIRED" if headers == {} else "AUTH_REJECTED",
                                  f"HTTP {exc.code} for {redact(url, self.auth)}") from None
            raise Unsupported("HTTP_ERROR", f"HTTP {exc.code} for {redact(url, self.auth)}") from None
        except (urllib.error.URLError, OSError) as exc:
            raise Unsupported("FETCH_FAILED", redact(f"{url}: {getattr(exc, 'reason', exc)}", self.auth)) from None
        self.stats["requests"] += 1
        self.stats["bytes_downloaded"] += len(data)
        if data[:2] == b"\x1f\x8b":   # VC Map hosts serve pre-gzipped files without Content-Encoding
            try:
                data = gzip.decompress(data)
            except (OSError, EOFError) as exc:
                raise Unsupported("FETCH_FAILED", redact(f"{url}: broken gzip ({exc})", self.auth)) from None
        if headers:
            self.stats["authenticated_requests"] += 1
        return data

    def get_json(self, url: str) -> dict:
        data = self.get(url)
        try:
            return json.loads(data.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise Unsupported("TILESET_NOT_JSON", f"{url}: {exc}") from None

    def root_tileset(self) -> dict:
        """The root tileset, always fetched fresh; a changed version clears that tileset's cache."""
        data = self.get(self.endpoint_url, cache=False)
        try:
            js = json.loads(data.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise Unsupported("TILESET_NOT_JSON", f"{self.endpoint_url}: {exc}") from None
        if not isinstance(js, dict) or "root" not in js:
            raise Unsupported("TILESET_NO_ROOT", self.endpoint_url)
        if self.use_cache and urlparse(self.endpoint_url).scheme in ("http", "https"):
            self._check_version(js)
        return js

    def _check_version(self, js: dict) -> None:
        asset = js.get("asset") or {}
        version = json.dumps([asset.get("version"), asset.get("tilesetVersion"),
                              js.get("geometricError")], sort_keys=True)
        folder = os.path.dirname(_cache_path(self.cache_root, self.namespace_for(self.endpoint_url),
                                             self.endpoint_url))
        marker = os.path.join(folder, ".tileset_version")
        try:
            with open(marker, encoding="utf-8") as fh:
                old = fh.read()
        except OSError:
            old = None
        if old is not None and old != version:
            shutil.rmtree(folder, ignore_errors=True)
        if old != version:
            os.makedirs(folder, exist_ok=True)
            with open(marker, "w", encoding="utf-8") as fh:
                fh.write(version)
