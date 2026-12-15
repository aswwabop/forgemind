"""Offline boundary contracts using synthetic data and ordinary API calls."""

import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict
from http.client import HTTPResponse
from io import BytesIO, StringIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

from forgemind.client import Client, InputError, ProtocolError, StaleCursorError
from forgemind.core.models import Task, TaskEvent
from forgemind.readmodel import ReadService
from forgemind.service import MAX_HTTP_CURSOR_BYTES, MAX_REQUEST_BYTES, _Handler
from forgemind.storage import SqliteTaskRepository


PRIVATE = "synthetic-private-detail"


def response(data):
    return 200, json.dumps(data).encode()


class ClientBudgets(unittest.TestCase):
    def test_target_limit_uses_encoded_size_before_transport(self):
        transport = Mock()
        client = Client(transport)
        with patch("forgemind.client.MAX_REQUEST_BYTES", 20):
            for read in (client.get_task, client.get_graph, lambda t: next(client.iter_events(t))):
                with self.assertRaisesRegex(InputError, "^too_large$"):
                    read("雪雪")
        with self.assertRaisesRegex(InputError, "^too_large$"):
            client.get_task("a" * (MAX_REQUEST_BYTES + 1))
        transport.assert_not_called()

    def test_graph_totals_match_service_budgets(self):
        repo = SqliteTaskRepository()
        self.addCleanup(repo.close)
        task = Task(prompt=PRIVATE)
        repo.create(task)
        snapshot = asdict(ReadService(repo).get_task(task.id))
        nodes = [dict(name=name, parents=parents, task=snapshot) for name, parents in
                 (("a", []), ("b", ["a"]), ("c", ["a", "b"]))]
        client = Client(Mock(return_value=response(dict(graph_id="g", nodes=nodes))))
        with patch.multiple("forgemind.client", MAX_GRAPH_NODES=3, MAX_GRAPH_EDGES=3):
            graph = client.get_graph("g")
            self.assertEqual(graph.nodes[-1].parents, ("a", "b"))
        for budget in (dict(MAX_GRAPH_NODES=2), dict(MAX_GRAPH_EDGES=2)):
            with self.subTest(budget=budget), patch.multiple("forgemind.client", **budget):
                with self.assertRaisesRegex(ProtocolError, "^invalid_graph$"):
                    client.get_graph("g")

    def test_page_metadata_budget_checked_before_delivery(self):
        event = dict(id="e", type="task.running", created_at=1, reason_code=None)
        page = dict(task_version=1, events=[event], next_cursor="a" * (MAX_HTTP_CURSOR_BYTES + 1))
        transport = Mock(return_value=response(page))
        with self.assertRaisesRegex(ProtocolError, "^invalid_page$"):
            next(Client(transport).iter_events("t"))
        transport.assert_called_once()


class HttpContracts(unittest.TestCase):
    """Route synthetic GETs through the same handler as the loopback listener."""

    def setUp(self):
        self.repo = SqliteTaskRepository()
        self.addCleanup(self.repo.close)
        self.repo.create(Task(id="t", prompt=PRIVATE, result=PRIVATE, feedback=PRIVATE))
        self.reads = ReadService(self.repo)
        self.server = SimpleNamespace(
            reads=self.reads, authority="127.0.0.1:8765", origin="http://127.0.0.1:8765",
            _authorization="Bearer synthetic-operator", _cursor_key=bytes(range(32)),
        )

    def get(self, target, *, authorized=True, origin=None, stream=None):
        self.assertNotIn("synthetic-operator", target)
        lines = ["GET " + target + " HTTP/1.1", "Host: " + self.server.authority]
        if authorized:
            lines.append("Authorization: " + self.server._authorization)
        if origin:
            lines.append("Origin: " + origin)
        peer, wire = Mock(), BytesIO()
        raw = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
        peer.makefile.return_value = (stream or BytesIO)(raw)
        peer.sendall.side_effect = wire.write
        diagnostics = StringIO()
        with redirect_stdout(diagnostics), redirect_stderr(diagnostics):
            _Handler(peer, ("127.0.0.1", 0), self.server)
        self.assertEqual(diagnostics.getvalue(), "")
        self.assertNotIn(b"synthetic-operator", wire.getvalue())
        self.assertNotIn(PRIVATE.encode(), wire.getvalue())
        wire.seek(0)
        peer.makefile.return_value = wire
        with HTTPResponse(peer) as reply:
            reply.begin()
            self.assertEqual(reply.getheader("Content-Type"), "application/json")
            self.assertEqual(reply.getheader("Cache-Control"), "no-store")
            self.assertEqual(reply.getheader("X-Content-Type-Options"), "nosniff")
            self.assertEqual(reply.getheader("Referrer-Policy"), "no-referrer")
            self.assertEqual(reply.getheader("Cross-Origin-Resource-Policy"), "same-origin")
            self.assertIn("frame-ancestors 'none'", reply.getheader("Content-Security-Policy"))
            self.assertIsNone(reply.getheader("Access-Control-Allow-Origin"))
            return reply.status, reply.read()

    def test_authentication_precedes_all_data_reads(self):
        reads = self.server.reads = Mock(spec=ReadService)
        for target in ("/v1/tasks/t", "/v1/tasks/t/events", "/v1/graph?graph_id=g"):
            with self.subTest(target=target):
                status, body = self.get(target, authorized=False)
                self.assertEqual((status, json.loads(body)), (401, {"error": "unauthorized"}))
                self.assertEqual(self.get(target, origin="null")[0], 403)
        self.assertEqual(reads.mock_calls, [])

    def test_operator_labels_are_json_data_and_identifiers_are_literal(self):
        label = "R&D <draft> / 雪"
        self.repo.create_graph("g/a", {label: Task(prompt=PRIVATE)}, {label: ()})
        client = Client(lambda target, **kw: self.get(target, origin=self.server.origin))
        self.assertEqual(client.get_graph("g/a").nodes[0].name, label)
        self.assertEqual(client.get_task("t"), self.reads.get_task("t"))

    def test_stored_failure_is_redacted_and_restart_requires_fresh_iterator(self):
        for reason in ("review rejected", PRIVATE):
            self.repo.record_event(TaskEvent("t", "task.failed", actor=PRIVATE,
                                             payload={"reason": reason, "draft": PRIVATE}))
        client = Client(lambda target, **kw: self.get(target))
        events = client.iter_events("t", 1)
        self.assertEqual(next(events).reason_code, "review_rejected")
        self.server._cursor_key = bytes(reversed(range(32)))
        with self.assertRaises(StaleCursorError):
            next(events)
        self.assertEqual(tuple(client.iter_events("t", 1)), self.reads.get_events("t").events)

    def test_fixed_error_for_read_failure(self):
        with patch.object(self.repo, "get", side_effect=RuntimeError(PRIVATE)):
            status, body = self.get("/v1/tasks/t")
        self.assertEqual((status, json.loads(body)), (503, {"error": "read_failed"}))

    def test_one_deadline_across_header_reads(self):
        class Fragmented(BytesIO):
            def read1(self, size):
                return super().read1(min(size, 3))

        self.assertEqual(self.get("/v1/tasks/t", stream=Fragmented)[0], 200)
        with patch("forgemind.service.monotonic", side_effect=[0, 1, 6]):
            status, body = self.get("/v1/tasks/t", stream=Fragmented)
        self.assertEqual((status, json.loads(body)), (408, {"error": "request_timeout"}))
