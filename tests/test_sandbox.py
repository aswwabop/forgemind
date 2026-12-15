import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, Mock, patch

from forgemind.sandbox import (
    DaytonaSandbox,
    E2BSandbox,
    LocalSandbox,
    SandboxError,
    SandboxRouter,
    SandboxUnavailable,
)
from forgemind.tools import ToolCall, ToolGateway, ToolPolicy, ToolRegistry, ToolSpec


def request(code="print(42)", **extra):
    return ToolCall(
        "id", "tester", ToolSpec("python"), json.dumps(dict(code=code, **extra))
    )


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.provider = Mock()
        self.provider.name = "test"
        self.provider.run.return_value = "private result"

    @patch.dict(os.environ, {"E2B_API_KEY": " "})
    @patch("forgemind.sandbox.HTTPSConnection")
    def test_no_key_no_network_or_implicit_local(self, connection):
        router = SandboxRouter(budget_seconds=20)
        with self.assertRaises(SandboxUnavailable):
            router.execute(request())
        for provider in (E2BSandbox(), DaytonaSandbox()):
            with self.assertRaises(SandboxUnavailable):
                provider.run("pass")
        self.assertEqual([e.provider for e in router.audit_log()], ["e2b", "daytona"])
        connection.assert_not_called()

    def test_gateway_approval_fallback_and_audit(self):
        router = SandboxRouter((DaytonaSandbox(), self.provider), budget_seconds=10)
        approve = Mock(return_value=False)
        gateway = ToolGateway(
            ToolRegistry([ToolSpec("python")]),
            ToolPolicy(allow={"tester": {"python"}}),
            sandbox=router,
            human_approval=approve,
        )
        args = {"code": "print('private source')"}
        self.assertEqual(gateway.invoke("tester", "python", args).outcome, "denied")
        self.assertFalse(router.audit_log())
        approve.return_value = True
        result = gateway.invoke("tester", "python", args)
        self.assertEqual(result.output, "private result")
        entries = router.audit_log()
        self.assertEqual(
            [e.outcome for e in entries], ["unavailable", "started", "succeeded"]
        )
        self.assertEqual(entries[-1].call_id, result.call_id)
        self.assertNotIn("private", repr(entries))

    def test_invalid_requests_and_zero_budget(self):
        router = SandboxRouter((self.provider,))
        for call in (
            request(timeout=99),
            request(env={}),
            request(""),
            request(1),
            request("é" * 33000),
            ToolCall("id", "tester", ToolSpec("other"), '{"code":"pass"}'),
        ):
            with self.assertRaises(SandboxError):
                router.execute(call)
            self.assertEqual(router.audit_log()[-1].outcome, "invalid_request")
        with self.assertRaisesRegex(SandboxError, "budget"):
            router.execute(request())
        self.provider.run.assert_not_called()

    def test_invalid_limits(self):
        for args in (
            {"timeout": True},
            {"timeout": 0},
            {"timeout": 61},
            {"budget_seconds": -1},
            {"budget_seconds": float("inf")},
        ):
            with self.assertRaises(ValueError):
                SandboxRouter(**args)

    def test_concurrent_limit(self):
        router = SandboxRouter((self.provider,), timeout=3, budget_seconds=10)

        def attempt(i):
            try:
                router.execute(request())
                return True
            except SandboxError:
                return False

        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(pool.map(attempt, range(40))), 3)
        self.assertEqual(sum(e.charged_seconds for e in router.audit_log()), 9)

    def test_no_replay_or_refund(self):
        fallback = Mock()
        router = SandboxRouter((self.provider, fallback), budget_seconds=10)
        self.provider.run.side_effect = TimeoutError("private")
        with self.assertRaises(TimeoutError):
            router.execute(request())
        self.assertEqual(router.audit_log()[-1].outcome, "timeout")
        with self.assertRaisesRegex(SandboxError, "budget"):
            router.execute(request())
        fallback.run.assert_not_called()
        self.assertNotIn("private", repr(router.audit_log()))


@patch.dict(os.environ, {"E2B_API_KEY": "fake-controller-key"})
class E2BTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("forgemind.sandbox.HTTPSConnection")
        self.connection = patcher.start()
        self.addCleanup(patcher.stop)
        self.clients = [MagicMock() for _ in range(3)]
        self.connection.side_effect = self.clients
        self.created = {
            "sandboxID": "abc",
            "envdAccessToken": "envd",
            "trafficAccessToken": "traffic",
        }
        self.create = self.response(0, json.dumps(self.created).encode(), 201)
        self.execute = self.response(
            1, b'{"type":"stdout","text":"42"}\n{"type":"result","text":"!"}'
        )
        self.delete = self.response(2, b"", 204)

    def response(self, index, body, status=200):
        response = self.clients[index].getresponse.return_value.__enter__.return_value
        response.status = status
        response.length = None
        response.read.return_value = body
        return response

    def test_lifecycle(self):
        self.assertEqual(
            SandboxRouter(budget_seconds=7, timeout=7).execute(request()), "42!"
        )
        self.assertEqual(
            [c.args[0] for c in self.connection.call_args_list],
            ["api.e2b.app", "sandbox.e2b.app", "api.e2b.app"],
        )
        create, run, delete = [c.request.call_args.args for c in self.clients]
        self.assertEqual(create[:2], ("POST", "/sandboxes"))
        self.assertEqual(create[3]["X-API-Key"], "fake-controller-key")
        payload = json.loads(create[2])
        self.assertEqual(payload["timeout"], 7)
        self.assertFalse(payload["allow_internet_access"])
        self.assertFalse(payload["network"]["allowPublicTraffic"])
        self.assertEqual(run[:2], ("POST", "/execute"))
        self.assertNotIn("fake-controller-key", repr(run))
        self.assertEqual(run[3]["E2B-Traffic-Access-Token"], "traffic")
        self.assertEqual(
            json.loads(run[2]), {"code": "print(42)", "language": "python"}
        )
        self.assertEqual(delete[:2], ("DELETE", "/sandboxes/abc"))
        for client in self.clients:
            client.close.assert_called_once()

    def test_redirect_refused(self):
        self.create.status = 307
        with self.assertRaises(SandboxError):
            E2BSandbox().run("pass")
        self.assertEqual(self.connection.call_count, 1)

    def test_disallowed_domain_still_deleted(self):
        self.create.read.return_value = json.dumps(
            dict(self.created, domain="example.com")
        ).encode()
        with self.assertRaises(SandboxError):
            E2BSandbox().run("pass")
        self.assertEqual(self.clients[1].request.call_args.args[0], "DELETE")

    def test_error_event(self):
        self.execute.read.return_value = b'{"type":"error","value":"private"}'
        with self.assertRaises(SandboxError) as caught:
            E2BSandbox().run("pass")
        self.assertNotIn("private", str(caught.exception))
        self.clients[2].request.assert_called_once()

    def test_timeout_still_deleted(self):
        self.execute.read.side_effect = TimeoutError("private")
        with self.assertRaises(TimeoutError):
            E2BSandbox().run("pass")
        self.clients[2].request.assert_called_once()

    def test_truncated_stream_fails_even_after_valid_event(self):
        self.execute.length = 1024
        with self.assertRaises(SandboxError):
            E2BSandbox().run("pass")
        self.clients[2].request.assert_called_once()

    def test_oversize(self):
        self.execute.read.return_value = b" " * 65537
        with self.assertRaises(SandboxError):
            E2BSandbox().run("pass")
        self.execute.read.assert_called_once_with(65537)
        self.clients[2].request.assert_called_once()

    def test_failed_cleanup_fails_run(self):
        self.delete.status = 503
        with self.assertRaises(SandboxError):
            E2BSandbox().run("pass")


@unittest.skipUnless(LocalSandbox().available(), "Linux only")
class LocalTests(unittest.TestCase):
    @patch.dict(os.environ, {"E2B_API_KEY": "private"})
    def test_environment_limits_and_cleanup(self):
        cwd = (
            LocalSandbox()
            .run(
                """
import os, resource
assert 'E2B_API_KEY' not in os.environ
assert resource.getrlimit(resource.RLIMIT_AS)[1] == 256 * 1024**2
assert resource.getrlimit(resource.RLIMIT_CPU)[1] == 3
print(os.getcwd())
""",
                timeout=3,
            )
            .strip()
        )
        self.assertTrue(os.path.isabs(cwd))
        self.assertFalse(os.path.exists(cwd))

    def test_timeout(self):
        with self.assertRaises(TimeoutError):
            LocalSandbox().run("import time; time.sleep(10)", timeout=1)

    def test_failure_and_output_limit(self):
        for code in ("raise ValueError('private')", "print('x' * 70000)"):
            with self.assertRaises(SandboxError):
                LocalSandbox().run(code)
