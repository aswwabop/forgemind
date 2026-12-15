"""Synchronous, read-only client for the ForgeMind v1 operator API."""

import json
import math
import re
from collections.abc import Callable, Iterator
from http.client import HTTPConnection, HTTPException
from threading import TIMEOUT_MAX
from typing import Protocol, TypeVar
from urllib.parse import quote, urlencode

from .readmodel import (
    DEFAULT_EVENT_PAGE_SIZE, MAX_EVENT_PAGE_SIZE, EventPage, EventSnapshot,
    GraphNode, GraphSnapshot, TaskSnapshot,
)
from .service import (
    DEFAULT_PORT, MAX_GRAPH_EDGES, MAX_GRAPH_NODES, MAX_HTTP_CURSOR_BYTES, MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES, TOKEN_ENV, _credential,
)

__all__ = [
    "Client", "Transport", "LocalTransport", "TaskSnapshot", "GraphSnapshot",
    "GraphNode", "EventSnapshot", "ClientError", "InputError", "AuthorizationError",
    "NotFoundError", "StaleCursorError", "UnavailableError", "ProtocolError",
]


class Transport(Protocol):
    """GET a relative target with a timeout in seconds. Return status and body.

    Raise TimeoutError for a timeout or OSError for a connection failure.
    """

    def __call__(self, target: str, /, *, timeout: float) -> tuple[int, bytes]: ...


class ClientError(Exception):
    """An SDK failure with a fixed code and optional HTTP status."""

    def __init__(self, code: str, status: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


class InputError(ClientError):
    """The request was invalid or exceeded a service limit."""


class AuthorizationError(ClientError):
    """The service denied access."""


class NotFoundError(ClientError):
    """The requested resource does not exist."""


class StaleCursorError(ClientError):
    """Refresh history from the beginning."""


class UnavailableError(ClientError):
    """The read failed temporarily. The caller controls retries."""


class ProtocolError(ClientError):
    """The service response violated the v1 contract."""


_ERRORS = {
    400: (InputError, "invalid_request"),
    401: (AuthorizationError, "unauthorized"),
    403: (AuthorizationError, "forbidden"),
    404: (NotFoundError, "not_found"),
    408: (UnavailableError, "timeout"),
    409: (StaleCursorError, "stale_cursor"),
    413: (InputError, "too_large"),
    503: (UnavailableError, "unavailable"),
}


class LocalTransport:
    """Connect directly to the loopback console without proxies or redirects."""

    def __init__(self, *, port: int = DEFAULT_PORT, token_env: str = TOKEN_ENV) -> None:
        if type(port) is not int or not 1 <= port <= 65535:
            raise InputError("invalid_port")
        self._port = port
        try:
            token = _credential(token_env)
        except (TypeError, ValueError):
            token = None
        if token is None:
            raise AuthorizationError("invalid_credential")
        self._authorization = "Bearer " + token

    def __call__(self, target: str, *, timeout: float) -> tuple[int, bytes]:
        connection = HTTPConnection("127.0.0.1", self._port, timeout=timeout)
        try:
            connection.request("GET", target, headers={"Authorization": self._authorization})
            with connection.getresponse() as response:
                if response.status != 200:
                    return response.status, b""
                length = response.length
                if length is not None and length > MAX_RESPONSE_BYTES:
                    raise ProtocolError("invalid_response")
                body = response.read(MAX_RESPONSE_BYTES + 1)
                # read(n) can return a short prefix on a truncated connection.
                if len(body) > MAX_RESPONSE_BYTES or (length is not None and len(body) != length):
                    raise ProtocolError("invalid_response")
                return response.status, body
        finally:
            connection.close()


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError
    value.encode("utf-8")  # JSON escapes can represent lone surrogates.
    return value


def _identifier(value: str) -> str:
    if isinstance(value, str) and len(value) > MAX_REQUEST_BYTES:
        raise InputError("too_large")
    try:
        return _text(value)
    except ValueError:
        pass
    raise InputError("invalid_id")


def _count(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError
    return value


def _timestamp(value: object) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError
    return float(value)


def _array(value: object) -> list:
    if not isinstance(value, list):
        raise ValueError
    return value


_T = TypeVar("_T")


def _nullable(value: object, parse: Callable[[object], _T]) -> _T | None:
    return None if value is None else parse(value)


def _task(data: dict) -> TaskSnapshot:
    return TaskSnapshot(
        id=_text(data["id"]),
        status=_text(data["status"]),
        version=_count(data["version"]),
        expert_id=_nullable(data["expert_id"], _text),
        attempts=_count(data["attempts"]),
        revisions=_count(data["revisions"]),
        input_tokens=_count(data["input_tokens"]),
        output_tokens=_count(data["output_tokens"]),
        deadline_at=_nullable(data["deadline_at"], _timestamp),
        retry_at=_nullable(data["retry_at"], _timestamp),
    )


def _graph(data: dict) -> GraphSnapshot:
    rows = _array(data["nodes"])
    if len(rows) > MAX_GRAPH_NODES:
        raise ProtocolError("invalid_graph")
    nodes = []
    edges = 0
    for node in rows:
        parents = _array(node["parents"])
        edges += len(parents)
        if edges > MAX_GRAPH_EDGES:
            raise ProtocolError("invalid_graph")
        nodes.append(GraphNode(
            name=_text(node["name"]),
            parents=tuple(_text(parent) for parent in parents),
            task=_task(node["task"]),
        ))
    return GraphSnapshot(_text(data["graph_id"]), tuple(nodes))


def _page(data: dict, limit: int) -> EventPage:
    rows = _array(data["events"])
    cursor = _nullable(data["next_cursor"], _text)
    if len(rows) > limit or (
        cursor is not None and (not rows or len(cursor.encode()) > MAX_HTTP_CURSOR_BYTES)
    ):
        raise ProtocolError("invalid_page")
    events = tuple(
        EventSnapshot(
            id=_text(event["id"]),
            type=_text(event["type"]),
            created_at=_timestamp(event["created_at"]),
            reason_code=_nullable(event["reason_code"], _text),
        )
        for event in rows
    )
    return EventPage(_count(data["task_version"]), events, cursor)


def _invalid_number(value: str) -> None:
    raise ValueError


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def _check_version(data: dict) -> None:
    # The route specifies v1. A task's own version is its commit counter.
    major = data.get("api_major", 1)
    version = data.get("api_version", 1)
    if type(major) is not int or major != 1:
        raise ProtocolError("unsupported_version")
    if type(version) is int and version == 1:
        return
    if isinstance(version, str) and re.fullmatch(r"v?1(?:\.[0-9]+)*", version):
        return
    raise ProtocolError("unsupported_version")


def _decode(body: bytes, parse: Callable[[dict], _T]) -> _T:
    if not isinstance(body, bytes) or len(body) > MAX_RESPONSE_BYTES:
        raise ProtocolError("invalid_response")
    try:
        data = json.loads(body.decode("utf-8"), parse_constant=_invalid_number,
                          object_pairs_hook=_unique_fields)
        if not isinstance(data, dict):
            raise ValueError
        _check_version(data)
        return parse(data)
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        pass
    # Do not chain server data or JSON diagnostics into the public error.
    raise ProtocolError("invalid_response")


class Client:
    """Read v1 snapshots through an injected transport or the local console."""

    def __init__(self, transport: Transport | None = None, *, timeout: float = 5.0) -> None:
        if type(timeout) not in (int, float) or not 0 < timeout <= TIMEOUT_MAX:
            raise InputError("invalid_timeout")
        if transport is not None and not callable(transport):
            raise InputError("invalid_transport")
        self._timeout = float(timeout)
        self._transport = LocalTransport() if transport is None else transport

    def _get(self, target: str, parse: Callable[[dict], _T]) -> _T:
        # Encoded targets are ASCII. The service budget also includes headers.
        if len(target) > MAX_REQUEST_BYTES:
            raise InputError("too_large")
        try:
            response = self._transport(target, timeout=self._timeout)
        except TimeoutError:
            code = "timeout"
        except (OSError, HTTPException):
            code = "unavailable"
        else:
            if not isinstance(response, tuple) or len(response) != 2:
                raise ProtocolError("invalid_response")
            status, body = response
            if not isinstance(status, int) or not 100 <= status <= 599:
                raise ProtocolError("invalid_status")
            if status != 200:
                error, code = _ERRORS.get(status, (ProtocolError, "unexpected_status"))
                raise error(code, status)
            return _decode(body, parse)
        raise UnavailableError(code)

    def get_task(self, task_id: str) -> TaskSnapshot:
        """Fetch a single task at its last committed version."""
        target = "/v1/tasks/" + quote(_identifier(task_id), safe="")
        task = self._get(target, _task)
        if task.id != task_id:
            raise ProtocolError("wrong_task")
        return task

    def get_graph(self, graph_id: str) -> GraphSnapshot:
        """Fetch one graph, preserving its node and parent order."""
        target = "/v1/graph?" + urlencode({"graph_id": _identifier(graph_id)})
        graph = self._get(target, _graph)
        if graph.graph_id != graph_id:
            raise ProtocolError("wrong_graph")
        return graph

    def iter_events(
        self, task_id: str, page_size: int = DEFAULT_EVENT_PAGE_SIZE,
    ) -> Iterator[EventSnapshot]:
        """Yield events in journal order, fetching each page only as needed."""
        if type(page_size) is not int or not 1 <= page_size <= MAX_EVENT_PAGE_SIZE:
            raise InputError("invalid_limit")
        path = "/v1/tasks/" + quote(_identifier(task_id), safe="") + "/events?"
        params = {"limit": str(page_size)}
        seen: set[str] = set()
        while True:
            page = self._get(path + urlencode(params), lambda data: _page(data, page_size))
            cursor = page.next_cursor
            if cursor in seen:
                raise ProtocolError("repeated_cursor")
            yield from page.events
            if cursor is None:
                return
            seen.add(cursor)
            params["cursor"] = cursor
