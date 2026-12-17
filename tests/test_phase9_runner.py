"""Phase 9-C: subprocess plugin runner (fault isolation only).

Plugins are real wheels installed through the Phase 9-B catalog and
run in a real child process; they report observations by appending
JSON lines to a file whose path is baked into the test plugin source.
No network. Timeouts are short and every wait is bounded.
"""

import json
import os
import stat
import tempfile
import time
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest import mock

from forgemind.plugin_catalog import PluginCatalog
from forgemind.plugin_runner import (
    PluginEvent,
    RunnerError,
    RunnerLimits,
    SubprocessPluginRunner,
)

REPORT_PREAMBLE = """
import json, os, sys, time
REPORT = {report!r}
def note(**fields):
    with open(REPORT, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(fields) + "\\n")
"""


def manifest_doc(plugin_id="plugin-a", **overrides):
    doc = {
        "schema_version": 1,
        "plugin_id": plugin_id,
        "version": "1.0.0",
        "kind": "observer",
        "entrypoint": f"{plugin_id.replace('-', '_')}.plugin:build",
        "observer_api": {"major": 1, "min_minor": 0, "max_minor": 0},
        "forgemind_requires": ">=0.2.0,<1.0.0",
        "python_requires": ">=3.10",
        "event_types": ["task.completed", "task.failed"],
        "capabilities": {"requested": [], "required": []},
        "isolation": {"minimum": "subprocess",
                      "supported": ["subprocess", "container"]},
        "resources": {
            "memory_mib": 256, "cpu_seconds": 2, "wall_seconds": 5,
            "pids": 16, "disk_mib": 64, "output_bytes": 65536,
        },
        "license": "Apache-2.0",
        "description": "Runner test plugin",
    }
    doc.update(overrides)
    return doc


def event(event_id="evt-1", type="task.completed", reason=None):
    return PluginEvent(id=event_id, type=type, created_at=1700000000.0,
                       reason_code=reason)


class RunnerTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.report = self.base / "report.jsonl"
        self._seq = 0
        self._runners = []
        self.addCleanup(self._shutdown_all)

    def _shutdown_all(self):
        for runner in self._runners:
            runner.shutdown(timeout=2.0)

    def make_catalog(self, body, *, enable=True, **manifest_overrides):
        self._seq += 1
        plugin_id = manifest_overrides.pop("plugin_id", "plugin-a")
        module = plugin_id.replace("-", "_")
        doc = manifest_doc(plugin_id, **manifest_overrides)
        dist = f"{module}-1.0.0.dist-info"
        entries = [
            ("forgemind-plugin.json", json.dumps(doc)),
            (f"{module}/__init__.py", ""),
            (f"{module}/plugin.py",
             REPORT_PREAMBLE.format(report=str(self.report)) + body),
            (f"{dist}/METADATA", f"Name: {module}\nVersion: 1.0.0\n"),
            (f"{dist}/WHEEL", "Wheel-Version: 1.0\n"),
            (f"{dist}/RECORD", ""),
        ]
        wheel = self.base / f"wheel-{self._seq}.whl"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as archive:
                for name, data in entries:
                    archive.writestr(name, data)
        catalog = PluginCatalog(self.base / f"catalog-{self._seq}")
        catalog.install_wheel(wheel)
        if enable:
            catalog.prepare_enable(plugin_id)
        return catalog, plugin_id

    def runner(self, catalog, plugin_id="plugin-a", **kwargs):
        runner = SubprocessPluginRunner.from_catalog(catalog, plugin_id, **kwargs)
        self._runners.append(runner)
        return runner

    def notes(self):
        if not self.report.exists():
            return []
        return [json.loads(line)
                for line in self.report.read_text().splitlines() if line]

    def wait_note(self, kind, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for note in self.notes():
                if note.get("kind") == kind:
                    return note
            time.sleep(0.01)
        self.fail(f"no {kind!r} note within {timeout}s; got {self.notes()}")

    def assert_code(self, code, fn, *args, **kwargs):
        with self.assertRaises(RunnerError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code)


LIFECYCLE_BODY = """
class Plugin:
    def initialize(self, context, config):
        note(kind="initialize", context=context, config=config)
    def start(self):
        note(kind="start")
    def on_event(self, event):
        note(kind="event", id=event.id, type=event.type,
             created_at=event.created_at, reason_code=event.reason_code,
             keys=sorted(event.__slots__))
        print("plugin stdout must not corrupt the protocol")
    def health(self):
        note(kind="health")
        return {"secret": "must be discarded"}
    def drain(self, deadline):
        note(kind="drain", deadline_positive=deadline > 0)
    def stop(self, reason):
        note(kind="stop", reason=reason)
    def close(self):
        note(kind="close")
def build():
    return Plugin()
"""


class LifecycleTests(RunnerTestCase):
    def test_full_lifecycle_and_redacted_event(self):
        catalog, plugin_id = self.make_catalog(
            LIFECYCLE_BODY,
            config_schema={
                "greeting": {"type": "string", "default": "hi"},
                "level": {"type": "enum", "enum": ["low", "high"]},
            },
        )
        runner = self.runner(catalog, config={"level": "high"})
        runner.start()
        self.assertEqual(runner.state, "ready")
        outcome = runner.deliver(event("evt-1"))
        self.assertEqual((outcome.status, outcome.code), ("delivered", "ok"))
        outcome = runner.deliver(
            event("evt-2", "task.failed", "token_budget_exhausted"))
        self.assertEqual(outcome.status, "delivered")
        health = runner.health()
        self.assertEqual(health.state, "ready")
        self.assertTrue(health.child_alive)
        self.assertEqual(health.stats.delivered, 2)
        self.assertTrue(runner.drain(timeout=3.0))
        self.assertFalse(runner.enqueue(event("evt-3")))
        self.assertEqual(runner.stats().dropped_not_ready, 1)
        self.assertTrue(runner.shutdown(timeout=3.0))
        self.assertEqual(runner.state, "stopped")
        kinds = [n["kind"] for n in self.notes()]
        self.assertEqual(
            kinds,
            ["initialize", "start", "event", "event", "health",
             "drain", "stop", "close"],
        )
        init = self.notes()[0]
        self.assertEqual(init["config"], {"greeting": "hi", "level": "high"})
        self.assertEqual(init["context"]["plugin_id"], "plugin-a")
        self.assertEqual(init["context"]["isolation"], "subprocess")
        first_event = self.notes()[2]
        self.assertEqual(first_event["keys"],
                         ["created_at", "id", "reason_code", "type"])
        self.assertEqual(self.notes()[3]["reason_code"],
                         "token_budget_exhausted")

    def test_observer_style_plugin_without_lifecycle(self):
        body = """
class Plugin:
    def on_event(self, event):
        note(kind="event", id=event["id"])
    def close(self):
        note(kind="close")
def build():
    return Plugin()
"""
        catalog, _ = self.make_catalog(body)
        runner = self.runner(catalog)
        with runner:
            self.assertEqual(runner.deliver(event()).status, "delivered")
        self.assertEqual([n["kind"] for n in self.notes()], ["event", "close"])

    def test_plugin_error_does_not_kill_runner(self):
        body = """
class Plugin:
    def on_event(self, event):
        if event.id == "boom":
            raise RuntimeError("sensitive detail must not leak")
        note(kind="event", id=event.id)
def build():
    return Plugin()
"""
        catalog, _ = self.make_catalog(body)
        runner = self.runner(catalog)
        runner.start()
        outcome = runner.deliver(event("boom"))
        self.assertEqual((outcome.status, outcome.code),
                         ("plugin_error", "plugin_error"))
        self.assertEqual(runner.deliver(event("fine")).status, "delivered")
        self.assertEqual(runner.stats().plugin_errors, 1)
        self.assertEqual(runner.state, "ready")
        self.assertTrue(runner.shutdown(timeout=3.0))

    def test_initialize_failure_refuses_start(self):
        body = """
class Plugin:
    def initialize(self, context, config):
        raise RuntimeError("nope")
    def on_event(self, event):
        pass
def build():
    return Plugin()
"""
        catalog, _ = self.make_catalog(body)
        runner = self.runner(catalog)
        self.assert_code("plugin_error", runner.start)
        self.assertEqual(runner.state, "failed")
        self.assertFalse(runner.health().child_alive)
        self.assertFalse(runner.shutdown(timeout=1.0))

    def test_unsubscribed_event_dropped_and_counted(self):
        catalog, _ = self.make_catalog(LIFECYCLE_BODY)
        runner = self.runner(catalog)
        runner.start()
        outcome = runner.deliver(event("evt-x", "task.cancelled"))
        self.assertEqual((outcome.status, outcome.code),
                         ("dropped", "not_subscribed"))
        self.assertEqual(runner.stats().dropped_not_subscribed, 1)
        self.assertTrue(runner.shutdown(timeout=3.0))


class FaultTests(RunnerTestCase):
    def test_hung_event_killed_at_deadline_with_descendant(self):
        body = """
import subprocess
class Plugin:
    def on_event(self, event):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"])
        note(kind="spawned", pid=child.pid)
        time.sleep(30)
def build():
    return Plugin()
"""
        catalog, _ = self.make_catalog(body)
        runner = self.runner(
            catalog, limits=RunnerLimits(event_timeout=0.4,
                                         shutdown_timeout=2.0))
        runner.start()
        started = time.monotonic()
        outcome = runner.deliver(event("hang"))
        elapsed = time.monotonic() - started
        self.assertEqual((outcome.status, outcome.code), ("failed", "timeout"))
        self.assertLess(elapsed, 5.0)
        self.assertEqual(runner.state, "failed")
        stats = runner.stats()
        self.assertEqual((stats.timeouts, stats.crashes, stats.failed), (1, 1, 1))
        self.assertFalse(runner.health().child_alive)
        descendant = self.wait_note("spawned")["pid"]
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            try:
                os.kill(descendant, 0)
            except ProcessLookupError:
                break
            time.sleep(0.02)
        else:
            self.fail("descendant survived process-group kill")
        # No replay, no restart: later deliveries are dropped.
        self.assertEqual(runner.deliver(event("later")).status, "dropped")
        self.assertFalse(runner.shutdown(timeout=1.0))

    def test_crash_fails_queued_without_replay(self):
        body = """
class Plugin:
    def on_event(self, event):
        note(kind="event", id=event.id)
        if event.id == "crash":
            os._exit(3)
def build():
    return Plugin()
"""
        catalog, _ = self.make_catalog(body)
        runner = self.runner(catalog, limits=RunnerLimits(event_timeout=3.0))
        runner.start()
        self.assertEqual(runner.deliver(event("first")).status, "delivered")
        self.assertTrue(runner.enqueue(event("crash")))
        self.assertTrue(runner.enqueue(event("queued")))
        deadline = time.monotonic() + 5.0
        while runner.state != "failed" and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(runner.state, "failed")
        self.assertEqual(runner.stats().crashes, 1)
        self.assertEqual([n["id"] for n in self.notes()], ["first", "crash"])
        self.assertEqual(runner.deliver(event("after")).status, "dropped")
        self.assertEqual([n["id"] for n in self.notes()], ["first", "crash"])

    def test_bad_frame_terminates_runner(self):
        body = """
class Plugin:
    def on_event(self, event):
        for fd in range(3, 32):
            try:
                os.write(fd, b"garbage not json\\n")
            except OSError:
                pass
def build():
    return Plugin()
"""
        catalog, _ = self.make_catalog(body)
        runner = self.runner(catalog, limits=RunnerLimits(event_timeout=3.0))
        runner.start()
        outcome = runner.deliver(event("bad"))
        self.assertEqual((outcome.status, outcome.code),
                         ("failed", "protocol_error"))
        stats = runner.stats()
        self.assertEqual((stats.protocol_errors, stats.crashes), (1, 1))
        self.assertEqual(runner.state, "failed")
        self.assertFalse(runner.health().child_alive)

    def test_overflow_drops_with_counter(self):
        release = self.base / "release"
        body = f"""
class Plugin:
    def on_event(self, event):
        note(kind="started", id=event.id)
        deadline = time.monotonic() + 10
        while not os.path.exists({str(release)!r}):
            if time.monotonic() > deadline:
                raise RuntimeError("release never came")
            time.sleep(0.01)
        note(kind="done", id=event.id)
def build():
    return Plugin()
"""
        catalog, _ = self.make_catalog(body)
        runner = self.runner(
            catalog,
            limits=RunnerLimits(queue_capacity=2, event_timeout=10.0))
        runner.start()
        self.assertTrue(runner.enqueue(event("e1")))
        self.wait_note("started")
        self.assertTrue(runner.enqueue(event("e2")))
        self.assertTrue(runner.enqueue(event("e3")))
        self.assertFalse(runner.enqueue(event("e4-overflow")))
        self.assertEqual(runner.stats().dropped_overflow, 1)
        release.write_text("go")
        self.assertTrue(runner.drain(timeout=5.0))
        self.assertEqual(runner.stats().delivered, 3)
        self.assertTrue(runner.shutdown(timeout=3.0))

    def test_shutdown_is_time_bounded_when_hung(self):
        body = """
class Plugin:
    def on_event(self, event):
        note(kind="started", id=event.id)
        time.sleep(30)
def build():
    return Plugin()
"""
        catalog, _ = self.make_catalog(body)
        runner = self.runner(
            catalog, limits=RunnerLimits(event_timeout=30.0,
                                         shutdown_timeout=0.5))
        runner.start()
        self.assertTrue(runner.enqueue(event("hang")))
        self.wait_note("started")
        started = time.monotonic()
        self.assertFalse(runner.shutdown(timeout=0.5))
        self.assertLess(time.monotonic() - started, 5.0)
        self.assertFalse(runner.health().child_alive)


class EnvironmentTests(RunnerTestCase):
    def test_env_allowlist_no_host_secrets(self):
        body = """
class Plugin:
    def initialize(self, context, config):
        note(kind="env", keys=sorted(os.environ),
             cwd=os.getcwd(), home=os.environ.get("HOME"),
             pythonpath_present="PYTHONPATH" in os.environ,
             sys_path=list(sys.path))
    def on_event(self, event):
        pass
def build():
    return Plugin()
"""
        catalog, _ = self.make_catalog(body)
        sentinel = {
            "FORGEMIND_OPERATOR_TOKEN": "sentinel-secret-value",
            "PYTHONPATH": "/sentinel/host/path",
            "OPENAI_API_KEY": "sentinel-key",
            "HTTPS_PROXY": "http://sentinel.invalid",
        }
        with mock.patch.dict(os.environ, sentinel):
            runner = self.runner(catalog)
            runner.start()
            self.assertTrue(runner.shutdown(timeout=3.0))
        note = self.wait_note("env")
        self.assertEqual(
            set(note["keys"]),
            {"PATH", "LANG", "LC_ALL", "TZ", "HOME", "TMPDIR",
             "PYTHONDONTWRITEBYTECODE"},
        )
        self.assertFalse(note["pythonpath_present"])
        self.assertNotEqual(note["home"], os.path.expanduser("~"))
        self.assertNotIn("/sentinel/host/path", note["sys_path"])
        raw = self.report.read_text()
        self.assertNotIn("sentinel-secret-value", raw)
        self.assertNotIn("sentinel-key", raw)


class AdmissionTests(RunnerTestCase):
    def test_disabled_and_unknown_refused(self):
        catalog, _ = self.make_catalog(LIFECYCLE_BODY, enable=False)
        self.assert_code("not_enabled",
                         SubprocessPluginRunner.from_catalog, catalog, "plugin-a")
        self.assert_code("not_found",
                         SubprocessPluginRunner.from_catalog, catalog, "nope")

    def test_quarantined_refused(self):
        catalog, _ = self.make_catalog(LIFECYCLE_BODY)
        catalog.quarantine("plugin-a", "manual")
        self.assert_code("quarantined",
                         SubprocessPluginRunner.from_catalog, catalog, "plugin-a")

    def test_isolation_minimum_above_subprocess_refused(self):
        catalog, _ = self.make_catalog(
            LIFECYCLE_BODY,
            isolation={"minimum": "container",
                       "supported": ["container", "microvm"]})
        self.assert_code("isolation_unsupported",
                         SubprocessPluginRunner.from_catalog, catalog, "plugin-a")

    def test_host_minimum_above_subprocess_refused(self):
        catalog, _ = self.make_catalog(LIFECYCLE_BODY)
        self.assert_code(
            "isolation_unsupported", SubprocessPluginRunner.from_catalog,
            catalog, "plugin-a", host_minimum="container")

    def test_required_capability_refused(self):
        # The catalog already refuses to enable required capabilities;
        # this exercises the runner's own defense-in-depth check with a
        # catalog subclass reporting an enabled record that has them.
        catalog, _ = self.make_catalog(
            LIFECYCLE_BODY,
            capabilities={"requested": ["network.egress"],
                          "required": ["network.egress"]},
            enable=False)
        real_entry = catalog.get("plugin-a")
        record = real_entry.active

        class EnabledCatalog(PluginCatalog):
            def get(self, plugin_id):
                entry = super().get(plugin_id)
                return type(entry)(
                    plugin_id=entry.plugin_id, status="enabled",
                    active_version=entry.active_version,
                    versions=entry.versions, known_good=entry.known_good)

            def verify(self, plugin_id):
                return record

        fake = EnabledCatalog.__new__(EnabledCatalog)
        fake.__dict__.update(catalog.__dict__)
        self.assert_code("capability_unavailable",
                         SubprocessPluginRunner.from_catalog, fake, "plugin-a")

    def test_digest_tamper_after_enable_refused_and_quarantined(self):
        catalog, _ = self.make_catalog(LIFECYCLE_BODY)
        record = catalog.get("plugin-a").active
        target = record.artifact_path / "payload" / "plugin_a" / "plugin.py"
        target.chmod(stat.S_IRUSR | stat.S_IWUSR)
        target.write_text(target.read_text() + "\n# tampered\n")
        self.assert_code("digest_mismatch",
                         SubprocessPluginRunner.from_catalog, catalog, "plugin-a")
        self.assertEqual(catalog.get("plugin-a").status, "quarantined")

    def test_invalid_config_refused(self):
        catalog, _ = self.make_catalog(
            LIFECYCLE_BODY,
            config_schema={"level": {"type": "enum", "enum": ["low"]}})
        self.assert_code("invalid_config",
                         SubprocessPluginRunner.from_catalog, catalog,
                         "plugin-a", config={})
        self.assert_code("invalid_config",
                         SubprocessPluginRunner.from_catalog, catalog,
                         "plugin-a", config={"level": "high"})
        self.assert_code("invalid_config",
                         SubprocessPluginRunner.from_catalog, catalog,
                         "plugin-a", config={"level": "low", "extra": 1})

    def test_direct_construction_refused(self):
        with self.assertRaises(RunnerError):
            SubprocessPluginRunner(object(), manifest=None,
                                   payload_dir=Path("."), config={},
                                   limits=RunnerLimits())


if __name__ == "__main__":
    unittest.main()
