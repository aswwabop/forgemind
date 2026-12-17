import http.client
import importlib.util
import io
import os
import re
import socket
import subprocess
import sys
import unittest
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from forgemind.core.errors import GatewayError
from forgemind.core.models import ModelRequest
from forgemind.gateway.openai_compat import MAX_RESPONSE_BYTES


ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "docs" / "reviews" / "round5_bench.py"


def load_bench():
    spec = importlib.util.spec_from_file_location("round5_bench", BENCH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Round5BenchTests(unittest.TestCase):
    def test_full_script_exits_zero_with_all_fixture_calls_offline(self):
        completed = subprocess.run(
            [sys.executable, str(BENCH)], cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            text=True, capture_output=True, timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertRegex(completed.stdout, r"HTTP fixture: \d+\.\d{2} us/op")
        counters = re.search(r"^HTTP fixture calls: (.+)$", completed.stdout, re.MULTILINE)
        self.assertIsNotNone(counters, completed.stdout)
        self.assertEqual(
            dict(item.split("=") for item in counters.group(1).split()),
            dict(open="1050", read="1050", close="1050", network="0"),
        )
        for label in ("task reads", "approval:", "create and assign:", "events",
                      "history:", "default registry:", "script batch:"):
            self.assertIn(label, completed.stdout)

    def test_fixture_uses_bounded_reads_and_closes_every_response(self):
        bench = load_bench()
        streams = []
        sizes = []
        responses = []
        original_generate = bench.OpenAICompatGateway.generate

        class Stream(io.BytesIO):
            def __init__(self, raw):
                super().__init__(raw)
                streams.append(self)

            def read(self, size=-1):
                sizes.append(size)
                return super().read(size)

        def generate(gateway, request):
            self.assertEqual(gateway.base_url, "https://fixture.invalid")
            self.assertEqual(gateway.api_key, "fixture")
            response = original_generate(gateway, request)
            self.assertEqual(response.text, "x" * 262144)
            responses.append(response.usage)
            return response

        with (
            patch.object(bench.io, "BytesIO", Stream),
            patch.object(bench.OpenAICompatGateway, "generate", generate),
            redirect_stdout(io.StringIO()),
        ):
            calls = bench.measure_http_fixture(ModelRequest("mock", "worker", "fix code"))
        self.assertEqual(calls, dict(open=1050, read=1050, close=1050, network=0))
        self.assertEqual(sizes, [MAX_RESPONSE_BYTES + 1] * 1050)
        self.assertEqual(len(streams), 1050)
        self.assertTrue(all(stream.closed for stream in streams))
        self.assertEqual(len(responses), 1050)
        self.assertTrue(all(usage.input_tokens == 1 for usage in responses))
        self.assertTrue(all(usage.output_tokens == 2 for usage in responses))

    def test_fixture_network_guards_fail_before_real_socket_functions(self):
        bench = load_bench()
        checked = []

        def probe(name, operation, count):
            # These calls hit the fixture's throwing guards. Outer sentinels ensure
            # a missing guard cannot make this test perform real I/O.
            operations = [
                lambda: socket.create_connection(("fixture.invalid", 443)),
                lambda: socket.getaddrinfo("fixture.invalid", 443),
                lambda: socket.socket.connect(None, ("fixture.invalid", 443)),
                lambda: socket.socket.connect_ex(None, ("fixture.invalid", 443)),
                lambda: socket.gethostbyname("fixture.invalid"),
                lambda: socket.gethostbyname_ex("fixture.invalid"),
                lambda: http.client.HTTPConnection.connect(None),
                lambda: http.client.HTTPSConnection("fixture.invalid").connect(),
            ]
            for operation in operations:
                with self.assertRaisesRegex(RuntimeError, "attempted real network access"):
                    operation()
                checked.append(True)

        with (
            patch.object(socket, "create_connection", side_effect=AssertionError("unguarded connect")) as connect,
            patch.object(socket, "getaddrinfo", side_effect=AssertionError("unguarded DNS")) as dns,
            patch.object(socket.socket, "connect", side_effect=AssertionError("unguarded socket")) as raw,
            patch.object(socket.socket, "connect_ex", side_effect=AssertionError("unguarded connect_ex")) as raw_ex,
            patch.object(socket, "gethostbyname", side_effect=AssertionError("unguarded hostname")) as host,
            patch.object(socket, "gethostbyname_ex", side_effect=AssertionError("unguarded hostname_ex")) as host_ex,
            patch.object(http.client.HTTPConnection, "connect", side_effect=AssertionError("unguarded HTTP")) as http_guard,
            patch.object(bench, "measure", probe),
            redirect_stdout(io.StringIO()) as output,
        ):
            with self.assertRaisesRegex(RuntimeError, r"call counts differ: .*'network': 8"):
                bench.measure_http_fixture(ModelRequest("mock", "worker", "fix code"))
            connect.assert_not_called()
            dns.assert_not_called()
            raw.assert_not_called()
            raw_ex.assert_not_called()
            host.assert_not_called()
            host_ex.assert_not_called()
            http_guard.assert_not_called()
        self.assertEqual(checked, [True] * 8)
        self.assertNotIn("HTTP fixture calls:", output.getvalue())

    def test_fixture_rejects_wrong_url_method_and_missing_or_wrong_authorization(self):
        original_request = urllib.request.Request
        for mutation, message in (("url", "unexpected URL"), ("method", "requires POST"),
                                  ("missing_auth", "synthetic Authorization"),
                                  ("wrong_auth", "synthetic Authorization")):
            with self.subTest(mutation=mutation):
                bench = load_bench()

                def mutated_request(*args, **kwargs):
                    req = original_request(*args, **kwargs)
                    if mutation == "url":
                        req.full_url = "https://wrong.invalid/responses"
                    elif mutation == "method":
                        req.method = "GET"
                    else:
                        add_header = req.add_header

                        def mutate_auth(name, value):
                            if name.lower() != "authorization":
                                add_header(name, value)
                            elif mutation == "wrong_auth":
                                add_header(name, "Bearer wrong")

                        req.add_header = mutate_auth
                    return req

                with (
                    patch.object(urllib.request, "Request", mutated_request),
                    redirect_stdout(io.StringIO()) as output,
                ):
                    with self.assertRaisesRegex(RuntimeError, message):
                        bench.measure_http_fixture(ModelRequest("mock", "worker", "fix code"))
                self.assertIn("HTTP fixture failed calls: open=1 read=0 close=0 network=0", output.getvalue())
                self.assertNotIn("HTTP fixture calls:", output.getvalue())

    def test_real_urllib_transport_guard_escapes_gateway_error_translation(self):
        bench = load_bench()
        real_build_opener = urllib.request.build_opener

        def escape_fixture(name, operation, count):
            # Deliberately restore the genuine urllib opener, retaining all fixture
            # transport guards. Outer sentinels keep a missing guard offline.
            with patch.object(urllib.request, "build_opener", real_build_opener):
                operation()

        with (
            patch.object(http.client.HTTPConnection, "connect", side_effect=AssertionError("unguarded HTTP")) as http_guard,
            patch.object(socket, "create_connection", side_effect=AssertionError("unguarded TCP")) as tcp,
            patch.object(socket, "getaddrinfo", side_effect=AssertionError("unguarded DNS")) as dns,
            patch.object(socket.socket, "connect", side_effect=AssertionError("unguarded socket")) as raw,
            patch.object(bench, "measure", escape_fixture),
            redirect_stdout(io.StringIO()) as output,
        ):
            with self.assertRaisesRegex(RuntimeError, "attempted real network access"):
                bench.measure_http_fixture(ModelRequest("mock", "worker", "fix code"))
            for sentinel in (http_guard, tcp, dns, raw):
                sentinel.assert_not_called()
        self.assertIn("HTTP fixture failed calls: open=0 read=0 close=0 network=1", output.getvalue())
        self.assertNotIn("HTTP fixture calls:", output.getvalue())

    def test_fixture_rejects_unbounded_reads_and_close_is_idempotent(self):
        bench = load_bench()
        streams = []
        original_stream = io.BytesIO

        class Stream(original_stream):
            close_calls = 0

            def __init__(self, raw):
                super().__init__(raw)
                streams.append(self)

            def close(self):
                self.close_calls += 1
                super().close()

        def probe(name, operation, count):
            for index in range(bench.REPEATS * count):
                req = urllib.request.Request("https://fixture.invalid/responses", method="POST")
                req.add_header("Authorization", "Bearer fixture")
                response = urllib.request.build_opener().open(req, timeout=1)
                with response:
                    # Catch only in this test so final counters can be inspected.
                    with self.assertRaisesRegex(RuntimeError, r"bounded MAX\+1 read"):
                        response.read((-1, MAX_RESPONSE_BYTES, MAX_RESPONSE_BYTES + 2)[index % 3])
                    response.close()
                    response.close()
                response.close()

        with (
            patch.object(bench.io, "BytesIO", Stream),
            patch.object(bench, "measure", probe),
            redirect_stdout(io.StringIO()),
        ):
            calls = bench.measure_http_fixture(ModelRequest("mock", "worker", "fix code"))
        self.assertEqual(calls, dict(open=1050, read=1050, close=1050, network=0))
        self.assertEqual(len(streams), 1050)
        self.assertTrue(all(stream.closed and stream.close_calls == 1 for stream in streams))

    def test_read_failure_closes_response_and_propagates_with_failure_counters(self):
        bench = load_bench()
        original_stream = io.BytesIO
        streams = []

        class Stream(original_stream):
            close_calls = 0

            def __init__(self, raw):
                super().__init__(raw)
                streams.append(self)

            def read(self, size=-1):
                if size != MAX_RESPONSE_BYTES + 1:
                    raise AssertionError("unbounded read")
                raise OSError("fixture read failed")

            def close(self):
                self.close_calls += 1
                super().close()

        with patch.object(bench.io, "BytesIO", Stream), redirect_stdout(io.StringIO()) as output:
            with self.assertRaisesRegex(GatewayError, "model request or response failed"):
                bench.measure_http_fixture(ModelRequest("mock", "worker", "fix code"))
        self.assertEqual(len(streams), 1)
        self.assertTrue(streams[0].closed)
        self.assertEqual(streams[0].close_calls, 1)
        self.assertIn("HTTP fixture failed calls: open=1 read=1 close=1 network=0", output.getvalue())
        self.assertNotIn("HTTP fixture calls:", output.getvalue())

    def test_corrupt_response_json_exits_nonzero_without_success_counters(self):
        code = """
import io
import runpy
import sys
from unittest.mock import patch
from forgemind.core.models import ModelRequest
namespace = runpy.run_path(sys.argv[1])
fixture = namespace['measure_http_fixture']
stream = io.BytesIO
with patch.object(io, 'BytesIO', side_effect=lambda raw: stream(b'{')):
    fixture(ModelRequest('mock', 'worker', 'fix code'))
"""
        completed = subprocess.run(
            [sys.executable, "-c", code, str(BENCH)], cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            text=True, capture_output=True, timeout=15,
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("GatewayError: model request or response failed", completed.stderr)
        self.assertIn("HTTP fixture failed calls: open=1 read=1 close=1 network=0", completed.stdout)
        self.assertNotIn("HTTP fixture calls:", completed.stdout)

    def test_incorrect_fixture_counts_exit_nonzero(self):
        code = """
import runpy
import sys
from unittest.mock import patch
from forgemind.core.models import ModelRequest
namespace = runpy.run_path(sys.argv[1])
fixture = namespace['measure_http_fixture']
with patch.dict(fixture.__globals__, measure=lambda *args: None):
    fixture(ModelRequest('mock', 'worker', 'fix code'))
"""
        completed = subprocess.run(
            [sys.executable, "-c", code, str(BENCH)], cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            text=True, capture_output=True, timeout=15,
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("HTTP fixture call counts differ", completed.stderr)
        self.assertNotIn("HTTP fixture calls:", completed.stdout)
