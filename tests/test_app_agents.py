"""PWA shell, desktop launcher, and agent provider/supervision tests."""

import io
import json
import os
import struct
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from forgemind import agents, desktop
from forgemind._console import ASSETS
from forgemind.readmodel import ReadService
from forgemind.service import ConsoleServer
from forgemind.storage import SqliteTaskRepository


class PwaShellTests(unittest.TestCase):
    def test_manifest_is_installable_and_token_free(self):
        manifest = json.loads(ASSETS["/manifest.webmanifest"][0])
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["start_url"], "/")
        self.assertEqual(manifest["scope"], "/")
        sizes = {icon["sizes"] for icon in manifest["icons"]}
        self.assertEqual(sizes, {"192x192", "512x512"})
        self.assertNotIn("token", json.dumps(manifest).lower())

    def test_icons_are_real_pngs_of_declared_size(self):
        for path, size in (("/icon-192.png", 192), ("/icon-512.png", 512)):
            body = ASSETS[path][0]
            self.assertTrue(body.startswith(b"\x89PNG\r\n\x1a\n"))
            width, height = struct.unpack(">II", body[16:24])
            self.assertEqual((width, height), (size, size))

    def test_service_worker_never_caches_api(self):
        sw = ASSETS["/sw.js"][0].decode()
        self.assertIn("startsWith('/v1/')", sw)
        self.assertIn("offline.html", sw)
        for shell in ("/console.css", "/console.js", "/manifest.webmanifest"):
            self.assertIn(shell, sw)
        self.assertNotIn("Authorization", sw)
        page = ASSETS["/"][0].decode()
        self.assertIn('rel="manifest"', page)
        self.assertIn("serviceWorker", ASSETS["/console.js"][0].decode())
        self.assertIn("Agents", page)


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _opener(payload, captured):
    def open_fn(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {k.lower(): v for k, v in request.header_items()}
        captured["body"] = json.loads(request.data.decode())
        return _FakeResponse(json.dumps(payload).encode())
    return open_fn


class AgentAdapterTests(unittest.TestCase):
    def test_status_has_no_secrets_and_muse_is_external(self):
        env = {"OPENAI_API_KEY": "sk-secret-value"}
        rows = {row["id"]: row for row in agents.status(env)}
        self.assertTrue(rows["openai"]["configured"])
        self.assertFalse(rows["anthropic"]["configured"])
        self.assertFalse(rows["muse"]["configured"])
        self.assertNotIn("sk-secret-value", json.dumps(rows))

    def test_openai_ask_shape_and_extraction(self):
        captured = {}
        result = agents.ask(
            "openai", "hello", env={"OPENAI_API_KEY": "k"},
            opener=_opener({"output_text": "hi there"}, captured))
        self.assertEqual(result["text"], "hi there")
        self.assertEqual(captured["url"], "https://api.openai.com/v1/responses")
        self.assertEqual(captured["headers"]["authorization"], "Bearer k")

    def test_anthropic_and_ollama_extraction(self):
        captured = {}
        result = agents.ask(
            "anthropic", "hello", env={"ANTHROPIC_API_KEY": "k2"},
            opener=_opener({"content": [{"type": "text", "text": "bonjour"}]}, captured))
        self.assertEqual(result["text"], "bonjour")
        self.assertEqual(captured["headers"]["x-api-key"], "k2")
        result = agents.ask(
            "ollama", "hello", env={},
            opener=_opener({"message": {"content": "local"}}, captured))
        self.assertEqual(result["text"], "local")
        self.assertTrue(captured["url"].startswith("http://127.0.0.1:11434/"))

    def test_unconfigured_and_external_refuse_without_network(self):
        with self.assertRaises(agents.AgentError):
            agents.ask("openai", "hi", env={})
        with self.assertRaises(agents.AgentError):
            agents.ask("muse", "hi", env={})

    def test_relay_requires_https_or_loopback(self):
        env = {"FORGEMIND_RELAY_API_KEY": "k", "FORGEMIND_RELAY_MODEL": "m",
               "FORGEMIND_RELAY_BASE_URL": "http://relay.example/v1"}
        with self.assertRaises(agents.AgentError):
            agents.ask("relay", "hi", env=env, opener=_opener({}, {}))
        env["FORGEMIND_RELAY_BASE_URL"] = "https://relay.example/v1"
        captured = {}
        result = agents.ask("relay", "hi", env=env,
                            opener=_opener({"output_text": "ok"}, captured))
        self.assertEqual(result["text"], "ok")
        self.assertEqual(captured["url"], "https://relay.example/v1/responses")


class SupervisorTests(unittest.TestCase):
    def test_assign_progress_and_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "ledger.db")
            with agents.Supervisor(db, max_calls=2) as sup:
                result = sup.assign(
                    "ollama", "draft this", label="draft", env={},
                    opener=_opener({"message": {"content": "drafted"}}, {}))
                self.assertEqual(result["text"], "drafted")
                with self.assertRaises(agents.AgentError):
                    sup.assign("openai", "review", env={})
                progress = sup.progress()
                rows = {row["id"]: row for row in progress["providers"]}
                self.assertEqual(rows["ollama"]["completed"], 1)
                self.assertEqual(rows["openai"]["failed"], 1)
                self.assertEqual(progress["totals"]["completed"], 1)
                self.assertEqual(len(progress["recent"]), 2)
                # Ledger holds counts/labels, never prompt or reply text.
                self.assertNotIn("draft this", json.dumps(progress))
                self.assertNotIn("drafted", json.dumps(progress))
                with self.assertRaises(agents.AgentError):
                    sup.assign("ollama", "again", env={},
                               opener=_opener({"message": {"content": "x"}}, {}))


class DesktopAndPanelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "app.db")
        os.environ["FORGEMIND_OPERATOR_TOKEN"] = "panel-token"

    def tearDown(self):
        self.tmp.cleanup()

    def _serve(self):
        repo = SqliteTaskRepository(self.db)
        server = ConsoleServer(ReadService(repo), port=0, db_path=self.db)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(repo.close)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def _get(self, server, path, token=None):
        request = urllib.request.Request(server.origin + path)
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    def test_panel_agents_requires_token_and_hides_secrets(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-hidden"}):
            server = self._serve()
            status, headers, _ = self._get(server, "/v1/agents")
            self.assertEqual(status, 401)
            self.assertEqual(headers["Cache-Control"], "no-store")
            status, headers, body = self._get(server, "/v1/agents", "panel-token")
            self.assertEqual(status, 200)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertNotIn(b"sk-hidden", body)
            data = json.loads(body)
            self.assertIn("totals", data)
            self.assertTrue(any(p["id"] == "muse" for p in data["providers"]))
            status, headers, _ = self._get(server, "/manifest.webmanifest")
            self.assertEqual(status, 200)
            self.assertEqual(headers["Cache-Control"], "no-cache")

    def test_desktop_port_conflict_does_not_open_browser(self):
        server = self._serve()
        opened = []
        code = desktop.main(
            ["--db", self.db, "--port", str(server.server_port)],
            opener=lambda url: opened.append(url))
        self.assertEqual(code, 2)
        self.assertEqual(opened, [])


if __name__ == "__main__":
    unittest.main()
