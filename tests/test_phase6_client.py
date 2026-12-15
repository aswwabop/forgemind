import json
import unittest
from dataclasses import FrozenInstanceError
from http import HTTPStatus
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from forgemind.bootstrap import build_controller
from forgemind.client import (
    AuthorizationError, Client, InputError, LocalTransport, NotFoundError, ProtocolError,
    StaleCursorError, UnavailableError,
)
from forgemind.core.models import TaskEvent
from forgemind.gateway.mock import MockGateway
from forgemind.readmodel import EventSnapshot, ReadService, TaskSnapshot
from forgemind.scheduler import Scheduler
from forgemind.service import MAX_RESPONSE_BYTES, _Handler, _query


PRIVATE = "SYNTHETIC_PRIVATE_DIAGNOSTIC"
TASK = dict(
    id="t", status="created", version=0, expert_id=None, attempts=0, revisions=0,
    input_tokens=0, output_tokens=0, deadline_at=None, retry_at=None,
)
EVENT = dict(id="e", type="task.assigned", created_at=7.5, reason_code=None)
PAGE = dict(task_version=1, events=[EVENT], next_cursor=None)
NODE = dict(name="root", parents=[], task=TASK)
GRAPH = dict(graph_id="g", nodes=[NODE])


def ok(data):
    return 200, json.dumps(data).encode()


class ClientTests(unittest.TestCase):
    def test_task_ignores_additions_and_preserves_unknown_status(self):
        new = dict(TASK, version=42, status="waiting_for_input")
        transport = Mock(return_value=ok(dict(new, api_version="v1.2", future=[PRIVATE])))
        task = Client(transport, timeout=2).get_task("t")
        transport.assert_called_once_with("/v1/tasks/t", timeout=2)
        self.assertEqual(task, TaskSnapshot(**new))
        with self.assertRaises(FrozenInstanceError):
            task.status = "completed"

    def test_nested_additions_are_discarded_and_collections_are_immutable(self):
        node = dict(NODE, future=PRIVATE, task=dict(TASK, new=PRIVATE))
        graph = dict(GRAPH, nodes=[node], extra=PRIVATE)
        page = dict(PAGE, future=PRIVATE, events=[dict(EVENT, extra=PRIVATE)])
        client = Client(Mock(side_effect=[ok(graph), ok(page)]))
        result = client.get_graph("g")
        self.assertIsInstance(result.nodes, tuple)
        self.assertEqual(result.nodes[0].parents, ())
        self.assertEqual(result.nodes[0].task, TaskSnapshot(**TASK))
        with self.assertRaises(FrozenInstanceError):
            result.nodes[0].name = "new"
        event, = client.iter_events("t")
        self.assertEqual(event, EventSnapshot(**EVENT))
        with self.assertRaises(FrozenInstanceError):
            event.id = "new"

    def test_task_path_is_one_segment(self):
        task_id = "雪/100%?+#"
        transport = Mock(return_value=ok(dict(TASK, id=task_id)))
        self.assertEqual(Client(transport).get_task(task_id).id, task_id)
        self.assertEqual(transport.call_args.args[0], "/v1/tasks/%E9%9B%AA%2F100%25%3F%2B%23")

    def test_page_two_timeout_is_lazy_and_never_retried(self):
        transport = Mock(side_effect=[ok(dict(PAGE, next_cursor="a/+&=?")), TimeoutError(PRIVATE)])
        events = Client(transport, timeout=0.25).iter_events("a/b")
        transport.assert_not_called()
        self.assertEqual(next(events), EventSnapshot(**EVENT))
        self.assertEqual(transport.call_count, 1)
        with self.assertRaisesRegex(UnavailableError, "^timeout$") as caught:
            next(events)
        self.assertIsNone(caught.exception.__context__)
        self.assertIsNone(caught.exception.status)
        self.assertEqual(transport.call_args_list, [
            call("/v1/tasks/a%2Fb/events?limit=50", timeout=0.25),
            call("/v1/tasks/a%2Fb/events?limit=50&cursor=a%2F%2B%26%3D%3F", timeout=0.25),
        ])
        self.assertEqual(list(events), [])

    def test_cursor_cycle_rejected_before_yielding_duplicate_page(self):
        for cursors in [("a", "a"), ("a", "b", "a")]:
            with self.subTest(cursors=cursors):
                transport = Mock(side_effect=[ok(dict(PAGE, next_cursor=c)) for c in cursors])
                events = Client(transport).iter_events("t", 1)
                for _ in cursors[:-1]:
                    self.assertEqual(next(events).id, "e")
                with self.assertRaisesRegex(ProtocolError, "^repeated_cursor$"):
                    next(events)
                self.assertEqual(transport.call_count, len(cursors))

    def test_empty_history_stops_after_one_read(self):
        transport = Mock(return_value=ok(dict(PAGE, task_version=0, events=[])))
        self.assertEqual(list(Client(transport).iter_events("t")), [])
        self.assertEqual(transport.call_count, 1)

    def test_status_mapping_ignores_untrusted_error_bodies(self):
        for status, error, code in [
            (400, InputError, "invalid_request"), (413, InputError, "too_large"),
            (401, AuthorizationError, "unauthorized"), (403, AuthorizationError, "forbidden"),
            (404, NotFoundError, "not_found"), (409, StaleCursorError, "stale_cursor"),
            (503, UnavailableError, "unavailable"), (408, UnavailableError, "timeout"),
            (302, ProtocolError, "unexpected_status"),
        ]:
            with self.subTest(status=status):
                transport = Mock(return_value=(status, PRIVATE.encode()))
                with self.assertRaises(error) as caught:
                    list(Client(transport).iter_events("t"))
                self.assertEqual((caught.exception.code, caught.exception.status), (code, status))
                self.assertEqual(str(caught.exception), code)
                self.assertEqual(transport.call_count, 1)

    def test_malformed_json_and_wrong_shapes_are_sanitized(self):
        for body in [b"", b"[]", b"null", b"\xff", b'{"' + PRIVATE.encode(), b"{}{}"]:
            with self.subTest(body=body):
                with self.assertRaisesRegex(ProtocolError, "^invalid_response$") as caught:
                    Client(Mock(return_value=(200, body))).get_task("t")
                self.assertIsNone(caught.exception.__context__)
                self.assertIsNone(caught.exception.__cause__)

    def test_reject_incompatible_major_on_every_endpoint(self):
        for marker in [
            dict(api_major=2), dict(api_major=True), dict(api_version="v2.0"),
            dict(api_version=True), dict(api_major=1, api_version=2),
        ]:
            with self.subTest(marker=marker):
                replies = [ok(dict(d, **marker)) for d in (TASK, GRAPH, PAGE)]
                client = Client(Mock(side_effect=replies))
                with self.assertRaises(ProtocolError):
                    client.get_task("t")
                with self.assertRaises(ProtocolError):
                    client.get_graph("g")
                with self.assertRaises(ProtocolError):
                    next(client.iter_events("t"))

    def test_missing_required_fields_including_nested_and_nullable(self):
        for record, wrap, read in [
            (TASK, lambda d: d, lambda c: c.get_task("t")),
            (GRAPH, lambda d: d, lambda c: c.get_graph("g")),
            (NODE, lambda d: dict(GRAPH, nodes=[d]), lambda c: c.get_graph("g")),
            (TASK, lambda d: dict(GRAPH, nodes=[dict(NODE, task=d)]), lambda c: c.get_graph("g")),
            (PAGE, lambda d: d, lambda c: list(c.iter_events("t"))),
            (EVENT, lambda d: dict(PAGE, events=[d]), lambda c: list(c.iter_events("t"))),
        ]:
            for key in record:
                with self.subTest(record=record, missing=key):
                    partial = record.copy()
                    del partial[key]
                    with self.assertRaises(ProtocolError):
                        read(Client(Mock(return_value=ok(wrap(partial)))))


class ServiceContractTests(unittest.TestCase):
    def test_default_page_boundaries_and_early_stop_with_real_journal(self):
        muse = build_controller()
        self.addCleanup(muse.repo.close)
        task_id = muse.submit(PRIVATE).id
        for index in range(101):
            muse.repo.record_event(TaskEvent(
                task_id=task_id, type="task.assigned", created_at=101 - index,
            ))
        reads = ReadService(muse.repo)
        expected = reads.get_events(task_id, limit=200).events
        self.assertEqual(len(expected), 101)
        transport = Mock(side_effect=lambda target, *, timeout: (200, _query(reads, target)))
        client = Client(transport)
        events = client.iter_events(task_id)
        for index, event in enumerate(expected):
            self.assertEqual(next(events), event)
            self.assertEqual(transport.call_count, 1 + index // 50)
        self.assertEqual(list(events), [])
        self.assertEqual(transport.call_count, 3)
        partial = client.iter_events(task_id)
        self.assertEqual(next(partial), expected[0])
        partial.close()
        self.assertEqual(transport.call_count, 4)

    def test_console_json_matches_projected_repository_reads(self):
        graph_id = "接続/α + β?&=#%"
        muse = build_controller(gateway=MockGateway([PRIVATE, "rejected: " + PRIVATE]))
        self.addCleanup(muse.repo.close)
        scheduler = Scheduler(muse)
        scheduler.submit(graph_id, {"start/雪": PRIVATE, "join": PRIVATE}, {"join": ["start/雪"]})
        scheduler.run(graph_id)
        reads = ReadService(muse.repo)

        def transport(target, *, timeout):
            self.assertTrue(target.isascii())
            body = _query(reads, target)
            self.assertNotIn(PRIVATE.encode(), body)
            return 200, body

        client = Client(transport)
        graph = client.get_graph(graph_id)
        self.assertEqual(graph, reads.get_graph(graph_id))
        for node in graph.nodes:
            task_id = node.task.id
            self.assertEqual(client.get_task(task_id), reads.get_task(task_id))
            events = tuple(client.iter_events(task_id, page_size=2))
            self.assertEqual(events, reads.get_events(task_id).events)
        self.assertEqual(reads.get_graph(graph_id), graph)

    def test_local_transport_round_trip_through_http_handler(self):
        # Exercise the HTTP request and response parsers without opening a socket.
        muse = build_controller()
        self.addCleanup(muse.repo.close)
        task_id = muse.submit(PRIVATE).id
        server = SimpleNamespace(
            reads=ReadService(muse.repo), authority="127.0.0.1:8123",
            origin="http://127.0.0.1:8123", _authorization="Bearer synthetic",
        )
        request = BytesIO()

        def respond(mode):
            request.seek(0)
            response = BytesIO()
            peer = Mock()
            peer.makefile.return_value = request
            peer.sendall.side_effect = response.write
            _Handler(peer, ("127.0.0.1", 0), server)
            response.seek(0)
            return response

        with patch.dict("os.environ", {"TEST_SDK_OPERATOR": "synthetic"}):
            transport = LocalTransport(port=8123, token_env="TEST_SDK_OPERATOR")
        with patch("socket.create_connection") as connect:
            sock = connect.return_value
            sock.sendall.side_effect = request.write
            sock.makefile.side_effect = respond
            result = Client(transport, timeout=1.25).get_task(task_id)
            self.assertEqual(result, server.reads.get_task(task_id))
            self.assertEqual(connect.call_args.args[:2], (("127.0.0.1", 8123), 1.25))
            sock.close.assert_called_once()


class BoundaryTests(unittest.TestCase):
    def test_bad_arguments_fail_before_transport(self):
        transport = Mock()
        for value in (0, -1, True, 10**400, float("inf"), float("nan"), None, "1"):
            with self.subTest(timeout=value), self.assertRaisesRegex(InputError, "invalid_timeout"):
                Client(transport, timeout=value)
        client = Client(transport)
        for size in (True, 0, 201, -1, 3.5, "1", None):
            with self.subTest(size=size), self.assertRaisesRegex(InputError, "invalid_limit"):
                next(client.iter_events("t", size))
        for name in ("", " \t", "a\0b", None, 1, "\ud800"):
            for read in (client.get_task, client.get_graph, lambda v: next(client.iter_events(v))):
                with self.subTest(name=name, read=read), self.assertRaisesRegex(
                    InputError, "invalid_id"
                ):
                    read(name)
        transport.assert_not_called()

    def test_malformed_transport_response_and_status(self):
        for response in [None, (), (200,), (True, b""), (200.0, b""), (600, b""), (200, "{}")]:
            with self.subTest(response=response), self.assertRaises(ProtocolError):
                Client(Mock(return_value=response)).get_task("t")
        transport = Mock(return_value=(HTTPStatus.NOT_FOUND, b""))
        with self.assertRaises(NotFoundError):
            Client(transport).get_task("t")

    def test_ambiguous_oversized_or_excessively_nested_json(self):
        body = ok(TASK)[1]
        for malformed in [
            b'{"id":"other",' + body[1:],
            b'{"extra":NaN,' + body[1:],
            b'{"extra":Infinity,' + body[1:],
            b"[" * 2000 + b"]" * 2000,
            body.ljust(MAX_RESPONSE_BYTES + 1),
        ]:
            with self.assertRaisesRegex(ProtocolError, "^invalid_response$"):
                Client(Mock(return_value=(200, malformed))).get_task("t")
        client = Client(Mock(return_value=(200, body.ljust(MAX_RESPONSE_BYTES))))
        self.assertEqual(client.get_task("t"), TaskSnapshot(**TASK))

    def test_invalid_values_in_task_graph_and_page(self):
        for changes in [
            dict(version=True), dict(attempts=-1), dict(output_tokens=1.5),
            dict(input_tokens="5"), dict(revisions=None), dict(expert_id=[]),
            dict(deadline_at=True), dict(deadline_at=10**400), dict(retry_at="1"),
            dict(status=""), dict(status="\udfff"), dict(status={}), dict(id="different"),
        ]:
            with self.subTest(task=changes), self.assertRaises(ProtocolError):
                Client(Mock(return_value=ok(dict(TASK, **changes)))).get_task("t")
        for changes in [
            dict(graph_id="different"), dict(nodes=""), dict(nodes=[None]),
            dict(nodes=[dict(NODE, parents="start")]), dict(nodes=[dict(NODE, parents=[1])]),
            dict(nodes=[dict(NODE, task=[])]),
        ]:
            with self.subTest(graph=changes), self.assertRaises(ProtocolError):
                Client(Mock(return_value=ok(dict(GRAPH, **changes)))).get_graph("g")
        for changes in [
            dict(task_version=True), dict(next_cursor=""), dict(next_cursor=12),
            dict(events={}), dict(events=[dict(EVENT, reason_code=1)]),
            dict(events=[dict(EVENT, created_at=None)]), dict(events=[EVENT, EVENT]),
            dict(events=[], next_cursor="no-progress"),
        ]:
            with self.subTest(page=changes), self.assertRaises(ProtocolError):
                next(Client(Mock(return_value=ok(dict(PAGE, **changes)))).iter_events("t", 1))

    def test_later_malformed_event_invalidates_whole_page(self):
        transport = Mock(return_value=ok(dict(PAGE, events=[EVENT, {}])))
        with self.assertRaises(ProtocolError):
            next(Client(transport).iter_events("t"))

    def test_live_journal_preserves_order_and_accepts_new_task_versions(self):
        transport = Mock(side_effect=[
            ok(dict(PAGE, next_cursor="opaque")),
            ok(dict(PAGE, task_version=2, events=[dict(EVENT, id="later", created_at=3)])),
        ])
        client = Client(transport)
        self.assertEqual([e.id for e in client.iter_events("t", 200)], ["e", "later"])
        self.assertEqual(transport.call_args_list, [
            call("/v1/tasks/t/events?limit=200", timeout=5),
            call("/v1/tasks/t/events?limit=200&cursor=opaque", timeout=5),
        ])

    def test_stale_cursor_on_page_two_requires_new_iterator(self):
        transport = Mock(side_effect=[ok(dict(PAGE, next_cursor="opaque")), (409, b""), ok(PAGE)])
        client = Client(transport)
        events = client.iter_events("t")
        self.assertEqual(next(events).id, "e")
        with self.assertRaises(StaleCursorError):
            next(events)
        self.assertEqual(transport.call_count, 2)
        self.assertEqual(list(client.iter_events("t")), [EventSnapshot(**EVENT)])
        self.assertEqual(transport.call_args_list[0], transport.call_args_list[-1])


class LocalTransportTests(unittest.TestCase):
    def setUp(self):
        with patch.dict("os.environ", {"FORGEMIND_OPERATOR_TOKEN": PRIVATE}):
            self.client = Client(timeout=0.5)

    def test_missing_or_invalid_credential_does_not_reach_network(self):
        with patch("socket.create_connection") as connect:
            for invalid in ("", "bad value", "\n", "雪", "a" * 1025):
                with self.subTest(length=len(invalid)), patch.dict(
                    "os.environ", {"FORGEMIND_OPERATOR_TOKEN": invalid}
                ), self.assertRaises(AuthorizationError) as caught:
                    Client()
                self.assertEqual(caught.exception.args, ("invalid_credential",))
                self.assertIsNone(caught.exception.__context__)
            for port in (0, -1, 65536, True, 81.0):
                with self.subTest(port=port), self.assertRaises(InputError):
                    LocalTransport(port=port)
            connect.assert_not_called()

    def test_loopback_uses_header_only_and_never_follows_redirects(self):
        self.assertNotIn(PRIVATE, repr(self.client))
        with patch("socket.create_connection") as connect:
            sock = connect.return_value
            sock.makefile.return_value = BytesIO(
                b"HTTP/1.1 302 Found\r\nLocation: /redirect\r\nContent-Length: 0\r\n\r\n"
            )
            with self.assertRaises(ProtocolError) as caught:
                self.client.get_task("t")
            self.assertEqual(caught.exception.status, 302)
            self.assertNotIn(PRIVATE, repr(caught.exception))
            self.assertEqual(connect.call_count, 1)
            self.assertEqual(connect.call_args.args[:2], (("127.0.0.1", 8765), 0.5))
            request = b"".join(args.args[0] for args in sock.sendall.call_args_list)
            self.assertTrue(request.startswith(b"GET /v1/tasks/t HTTP/1.1\r\n"))
            self.assertIn(b"\r\nAuthorization: Bearer " + PRIVATE.encode() + b"\r\n", request)
            self.assertEqual(request.count(PRIVATE.encode()), 1)
            sock.close.assert_called_once()

    def test_truncated_or_oversized_response_cannot_return_partial_task(self):
        body = ok(TASK)[1]
        for length in (len(body) + 1, MAX_RESPONSE_BYTES + 1):
            with self.subTest(length=length), patch("socket.create_connection") as connect:
                sock = connect.return_value
                sock.makefile.return_value = BytesIO(
                    f"HTTP/1.1 200 OK\r\nContent-Length: {length}\r\n\r\n".encode() + body
                )
                with self.assertRaises(ProtocolError):
                    self.client.get_task("t")
                sock.close.assert_called_once()

    def test_connection_failure_is_private_and_not_retried(self):
        for error, code in [(ConnectionRefusedError(PRIVATE), "unavailable"),
                            (TimeoutError(PRIVATE), "timeout")]:
            with self.subTest(code=code), patch(
                "socket.create_connection", side_effect=error
            ) as connect:
                with self.assertRaises(UnavailableError) as caught:
                    self.client.get_task("t")
                self.assertEqual(caught.exception.args, (code,))
                self.assertIsNone(caught.exception.__context__)
                self.assertIsNone(caught.exception.__cause__)
                connect.assert_called_once()

    def test_socket_timeout_while_reading_closes_connection(self):
        with patch("socket.create_connection") as connect:
            sock = connect.return_value
            sock.makefile.return_value.readline.side_effect = TimeoutError(PRIVATE)
            with self.assertRaisesRegex(UnavailableError, "^timeout$"):
                self.client.get_task("t")
            sock.close.assert_called_once()
