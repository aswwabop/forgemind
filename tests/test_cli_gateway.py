import io
import json
import os
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch

from forgemind.cli import main
from forgemind.core.errors import GatewayError
from forgemind.core.models import ModelRequest, ModelResponse, Usage
from forgemind.gateway import OpenAICompatGateway
from forgemind.storage import SqliteTaskRepository


def response(*texts: object) -> bytes:
    return json.dumps(
        dict(
            status="completed",
            usage=dict(input_tokens=4, output_tokens=2),
            output=[{"type": "reasoning"}]
            + [dict(content=[dict(type="output_text", text=text)]) for text in texts],
        )
    ).encode()


class AdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.request = ModelRequest("custom", "role", "café", 80)
        self.gateway = OpenAICompatGateway(
            "https://example.invalid/v1/", "fixture", timeout=7
        )

    def test_request_and_multiple_output_items(self) -> None:
        raw = response("one ", "two")
        with (
            patch("urllib.request.urlopen", return_value=io.BytesIO(raw)) as send,
            patch("forgemind.gateway.openai_compat.MAX_RESPONSE_BYTES", len(raw)),
        ):
            result = self.gateway.generate(self.request)
        self.assertEqual(result, ModelResponse("one two", Usage(4, 2), "custom"))
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.invalid/v1/responses")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(send.call_args.kwargs, {"timeout": 7})
        self.assertEqual(
            json.loads(request.data),
            dict(
                model="custom",
                max_output_tokens=80,
                input=[
                    dict(role="system", content="role"),
                    dict(role="user", content="café"),
                ],
            ),
        )

    def test_malformed_responses(self) -> None:
        for raw in (
            b"{",
            bytes([255]),
            b"null",
            b"[]",
            response(),
            response(None),
            response(3),
            response("  "),
            response("valid", None),
        ):
            with (
                self.subTest(raw=raw),
                patch("urllib.request.urlopen", return_value=io.BytesIO(raw)),
            ):
                with self.assertRaises(GatewayError):
                    self.gateway.generate(self.request)

    def test_interrupted_read(self) -> None:
        with patch("urllib.request.urlopen") as send:
            send.return_value.__enter__.return_value.read.side_effect = IncompleteRead(
                b"{"
            )
            with self.assertRaises(GatewayError):
                self.gateway.generate(self.request)
            send.return_value.__exit__.assert_called_once()

    def test_invalid_endpoint(self) -> None:
        with patch("urllib.request.urlopen") as send, self.assertRaises(GatewayError):
            OpenAICompatGateway("invalid", "fixture").generate(self.request)
        send.assert_not_called()


class CliTests(unittest.TestCase):
    def test_cli_module_help(self) -> None:
        with (
            patch.dict(sys.modules),
            patch.object(sys, "argv", ["forgemind", "--help"]),
            redirect_stdout(io.StringIO()) as out,
        ):
            sys.modules.pop("forgemind.cli", None)
            with self.assertRaises(SystemExit) as result:
                runpy.run_module("forgemind.cli", run_name="__main__")
        self.assertEqual(result.exception.code, 0)
        for option in ("--live", "--db", "prompt"):
            self.assertIn(option, out.getvalue())

    def test_module_and_database(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "my tasks.db"
            args = ["forgemind", "--db", str(db), "implement", "café"]
            with patch.object(sys, "argv", args), redirect_stdout(io.StringIO()) as out:
                with self.assertRaises(SystemExit) as exit_code:
                    runpy.run_module("forgemind", run_name="__main__")
            self.assertEqual(exit_code.exception.code, 0)
            data = json.loads(out.getvalue())
            repo = SqliteTaskRepository(db)
            try:
                task = repo.get(data["id"])
                self.assertEqual(task.prompt, "implement café")
                self.assertEqual(
                    data,
                    dict(
                        id=task.id,
                        status="completed",
                        expert="developer",
                        result=task.result,
                        summary=task.summary,
                        tokens=task.usage.total,
                    ),
                )
            finally:
                repo.close()

    def test_argument_errors(self) -> None:
        for args in [[], ["--unknown", "work"], ["--db"], ["--db", ":memory:", "   "]]:
            with self.subTest(args=args), redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as result:
                    main(args)
                self.assertEqual(result.exception.code, 2)
                self.assertIn("usage: forgemind", err.getvalue())

    def test_live_without_configuration(self) -> None:
        with (
            patch.dict(os.environ, clear=True),
            patch("urllib.request.urlopen") as send,
        ):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(["--live", "--db", ":memory:", "code"]), 1)
            send.assert_not_called()
            data = json.loads(out.getvalue())
            self.assertEqual(
                (data["status"], data["tokens"], data["summary"]), ("failed", 0, None)
            )

    def test_live_retries_malformed_reply_then_completes(self) -> None:
        env = dict(
            FORGEMIND_API_KEY="fixture", FORGEMIND_BASE_URL="https://example.invalid/"
        )
        replies = [
            io.BytesIO(raw)
            for raw in (b"{", response("draft"), response("approved"), response("done"))
        ]
        with (
            patch.dict(os.environ, env),
            patch("urllib.request.urlopen", side_effect=replies) as send,
        ):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(["--db", ":memory:", "--live", "code"]), 0)
            self.assertEqual(send.call_count, 4)
            self.assertEqual(
                send.call_args.args[0].full_url, "https://example.invalid/responses"
            )
            data = json.loads(out.getvalue())
            self.assertEqual(
                (data["result"], data["summary"], data["tokens"]), ("draft", "done", 18)
            )
