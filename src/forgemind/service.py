"""Opt-in, single-operator HTTP view of the ForgeMind read model."""

import hmac
import json
import os
import re
from dataclasses import asdict, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore
from time import monotonic
from types import MappingProxyType
from urllib.parse import parse_qsl, unquote

from . import _console
from .readmodel import DEFAULT_EVENT_PAGE_SIZE, MAX_CURSOR_BYTES, InvalidCursor, ReadService
from .storage.sqlite import MAX_EVENT_PAGE_SIZE, GraphLimits, GraphTooLarge

TOKEN_ENV = "FORGEMIND_OPERATOR_TOKEN"
DEFAULT_PORT = 8765
MAX_REQUEST_BYTES = 16 * 1024
MAX_GRAPH_NODES = 500
MAX_GRAPH_EDGES = 2000
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_CONNECTIONS = 8
MAX_HTTP_CURSOR_BYTES = MAX_CURSOR_BYTES + 65  # separator and SHA-256 in hex
# JSON reads also work when the console has no registered static assets.
_ASSET_PATHS = ("/", "/console.css", "/console.js", "/manifest.webmanifest",
                "/sw.js", "/offline.html", "/icon-192.png", "/icon-512.png")
ASSETS = MappingProxyType({
    path: asset for path, asset in getattr(_console, "ASSETS", {}).items()
    if path in _ASSET_PATHS
})


class _Problem(Exception):
    def __init__(self, status: int, code: str) -> None:
        self.status = status
        self.code = code


def _credential(token_env: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", token_env):
        raise ValueError("invalid operator token variable name")
    token = os.environ.get(token_env, "")
    if not re.fullmatch(r"[!-~]{1,1024}", token):
        raise ValueError("operator token missing or invalid")
    return token


def _parameters(query: str, allowed: set[str]) -> dict[str, str]:
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True,
                          errors="strict", max_num_fields=len(allowed))
    except ValueError:
        raise _Problem(400, "invalid_query") from None
    result = {}
    for key, value in pairs:
        if key not in allowed or key in result or not value.strip() or "\0" in value:
            raise _Problem(400, "invalid_query")
        result[key] = value
    return result


def _seal(key: bytes, task_id: str, cursor: str) -> str:
    # Task identifiers cannot contain NUL. Keep the MAC key independent of auth.
    message = task_id.encode() + b"\0" + cursor.encode("ascii")
    return cursor + "." + hmac.new(key, message, "sha256").hexdigest()


def _unseal(key: bytes, task_id: str, token: str) -> str:
    cursor, _, tag = token.rpartition(".")
    if (not token.isascii() or len(tag) != 64 or len(cursor) > MAX_CURSOR_BYTES
            or not hmac.compare_digest(_seal(key, task_id, cursor), token)):
        raise _Problem(409, "stale_cursor")
    return cursor


def _query(reads: ReadService, target: str, *, cursor_key: bytes | None = None,
           db_path: str | None = None) -> bytes:
    """Direct reads keep repository cursors. HTTP always supplies a private key."""
    path, _, query = target.partition("?")
    if path == "/v1/agents":
        _parameters(query, set())
        from . import agents as _agents

        result = {"providers": _agents.status()}
        if db_path is not None:
            with _agents.Supervisor(db_path, read_only=True) as supervisor:
                result = supervisor.progress()
        body = json.dumps(result, separators=(",", ":")).encode("ascii")
        if len(body) > MAX_RESPONSE_BYTES:
            raise _Problem(413, "response_too_large")
        return body
    if path == "/v1/graph":
        graph_id = _parameters(query, {"graph_id"}).get("graph_id")
        if graph_id is None:
            raise _Problem(400, "missing_graph_id")
        limits = GraphLimits(MAX_GRAPH_NODES, MAX_GRAPH_EDGES, MAX_RESPONSE_BYTES)
        try:
            result = reads.get_graph(graph_id, limits=limits)
        except GraphTooLarge:
            raise _Problem(413, "graph_too_large") from None
        if (len(result.nodes) > MAX_GRAPH_NODES or
                sum(len(node.parents) for node in result.nodes) > MAX_GRAPH_EDGES):
            raise _Problem(413, "graph_too_large")
    else:
        match = re.fullmatch(r"/v1/tasks/([^/]*)(/events)?", path)
        if not match:
            raise _Problem(404, "not_found")
        try:
            task_id = unquote(match[1], errors="strict")
        except UnicodeError:
            raise _Problem(400, "invalid_task_id") from None
        if not task_id.strip() or "\0" in task_id:
            raise _Problem(400, "invalid_task_id")
        if match[2]:
            params = _parameters(query, {"cursor", "limit"})
            limit = params.get("limit", str(DEFAULT_EVENT_PAGE_SIZE))
            if not re.fullmatch(r"[1-9][0-9]{0,2}", limit) or int(limit) > MAX_EVENT_PAGE_SIZE:
                raise _Problem(400, "invalid_limit")
            cursor = params.get("cursor")
            if cursor_key is not None and cursor is not None:
                cursor = _unseal(cursor_key, task_id, cursor)
            result = reads.get_events(task_id, cursor=cursor, limit=int(limit))
            if cursor_key is not None and result.next_cursor is not None:
                token = _seal(cursor_key, task_id, result.next_cursor)
                result = replace(result, next_cursor=token)
        else:
            _parameters(query, set())
            result = reads.get_task(task_id)
    encoder = json.JSONEncoder(allow_nan=False, separators=(",", ":"))
    body = bytearray()
    for chunk in encoder.iterencode(asdict(result)):
        # Default ensure_ascii means every character consumes exactly one byte.
        if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
            code = "graph_too_large" if path == "/v1/graph" else "response_too_large"
            raise _Problem(413, code)
        body.extend(chunk.encode("ascii"))
    return bytes(body)


class ConsoleServer(ThreadingHTTPServer):
    """Own the listener and workers. The caller owns the read service."""

    daemon_threads = False  # Join readers before the caller closes its repository.
    request_queue_size = MAX_CONNECTIONS

    def __init__(self, reads: ReadService, *, port: int = DEFAULT_PORT,
                 token_env: str = TOKEN_ENV, db_path: str | None = None) -> None:
        self.db_path = db_path
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("invalid port")
        self._authorization = "Bearer " + _credential(token_env)
        self._cursor_key = os.urandom(32)
        self.reads = reads
        self._slots = BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(("127.0.0.1", port), _Handler)
        self.authority = "127.0.0.1" + (f":{self.server_port}" if self.server_port != 80 else "")
        self.origin = "http://" + self.authority

    def process_request(self, request, client_address):
        # Admit before spawning a thread, including for idle or incomplete requests.
        if not self._slots.acquire(blocking=False):
            try:
                request.settimeout(0.1)
                request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nCache-Control: no-store\r\n"
                                b"Connection: close\r\nContent-Length: 0\r\n\r\n")
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address):
        # socketserver's default traceback can include private data.
        pass


class _Handler(BaseHTTPRequestHandler):
    server: ConsoleServer
    timeout = 5
    default_request_version = "HTTP/1.0"

    def log_message(self, *args):
        # The standard access log includes the raw target, even for parse errors.
        pass

    def _respond(self, status, body, content_type="application/json", cache="no-store"):
        self.send_response_only(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", cache)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; "
                         "style-src 'self'; connect-src 'self'; img-src 'self'; "
                         "manifest-src 'self'; worker-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'")
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        if status == 405:
            self.send_header("Allow", "GET")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _request(self) -> tuple[str, dict[str, str]]:
        # One origin-form request per connection. Bound the whole header block
        # before decoding, including the request line. Never accept a body.
        deadline = monotonic() + self.timeout
        block = bytearray()
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            self.connection.settimeout(remaining)
            # read1 performs at most one raw read before we recheck the deadline.
            start = max(0, len(block) - 3)
            chunk = self.rfile.read1(MAX_REQUEST_BYTES + 1 - len(block))
            if not chunk:
                raise _Problem(400, "invalid_request")
            block.extend(chunk)
            if len(block) > MAX_REQUEST_BYTES:
                raise _Problem(413, "request_too_large")
            end = block.find(b"\r\n\r\n", start)
            if end >= 0:
                break
        if end + 4 != len(block) or not block.isascii():
            raise _Problem(400, "invalid_request")
        lines = block[:end].decode("ascii").split("\r\n")
        request = re.fullmatch(r"([A-Z]+) (/[!-~]*) HTTP/1\.[01]", lines[0])
        if not request:
            raise _Problem(400, "invalid_request")
        self.command, target = request.groups()
        headers = {}
        for line in lines[1:]:
            name, sep, value = line.partition(":")
            name = name.lower()
            if (not sep or not re.fullmatch(r"[a-z0-9-]+", name) or name in headers
                    or not re.fullmatch(r"[\t -~]*", value)):
                raise _Problem(400, "invalid_header")
            headers[name] = value.strip(" \t")
        if "transfer-encoding" in headers or "expect" in headers:
            raise _Problem(400, "invalid_request")
        if headers.get("content-length", "0") != "0":
            raise _Problem(413, "request_too_large")
        return target, headers

    def _get(self) -> tuple[bytes, str, str]:
        target, headers = self._request()
        if headers.get("host") != self.server.authority:
            raise _Problem(403, "invalid_host")
        origin = self.server.origin
        if (headers.get("origin", origin) != origin
                or headers.get("sec-fetch-site", "none") not in ("none", "same-origin")
                or not headers.get("referer", origin + "/").startswith(origin + "/")):
            raise _Problem(403, "forbidden_origin")
        if self.command != "GET":
            raise _Problem(405, "method_not_allowed")
        if target in ASSETS:
            # Fixed unauthenticated shell: revalidate, but storable by the
            # service worker. Operator data below stays no-store.
            body, content_type = ASSETS[target]
            return body, content_type, "no-cache"
        if not hmac.compare_digest(headers.get("authorization", ""), self.server._authorization):
            raise _Problem(401, "unauthorized")
        if target.startswith("//") or re.search(r"[#\\]|%(?![0-9a-fA-F]{2})", target):
            raise _Problem(400, "invalid_target")
        # Only event requests need the server's per-instance signing key.
        key = self.server._cursor_key if target.partition("?")[0].endswith("/events") else None
        return (_query(self.server.reads, target, cursor_key=key,
                       db_path=getattr(self.server, "db_path", None)),
                "application/json", "no-store")

    def handle(self):
        self.command = None
        self.request_version = self.default_request_version
        try:
            body, content_type, cache = self._get()
        except _Problem as error:
            status, code = error.status, error.code
        except InvalidCursor:
            status, code = 400, "invalid_cursor"
        except KeyError:
            status, code = 404, "not_found"
        except TimeoutError:
            status, code = 408, "request_timeout"
        except Exception:
            status, code = 503, "read_failed"
        else:
            self._respond(200, body, content_type, cache)
            return
        self.connection.settimeout(self.timeout)
        self._respond(status, json.dumps({"error": code}).encode())
