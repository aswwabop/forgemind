"""Phase 9-D (local): conformance suite + migrated example plugin.

Everything is offline: wheels are built in a temp directory, the
runner cases use a real subprocess, and no network is touched.
"""

import hashlib
import importlib.util
import json
import platform
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from types import SimpleNamespace

from forgemind.plugin_catalog import PluginCatalog
from forgemind.plugin_conformance import (
    CONFORMANCE_SUITE_VERSION,
    ConformanceError,
    run_conformance,
)
from forgemind.plugin_manifest import (
    canonical_json_bytes,
    negotiate_api,
    parse_manifest,
    DEFAULT_HOST_API,
)
from forgemind.plugin_runner import PluginEvent, SubprocessPluginRunner

REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "examples" / "terminal_counter_plugin"

EXPECTED_CASE_IDS = [
    "manifest.parse", "manifest.api_negotiation", "manifest.resolver",
    "manifest.strict_json_negatives", "catalog.install",
    "catalog.prepare_enable", "catalog.staging_traversal",
    "catalog.staging_pth", "catalog.staging_duplicate_entry",
    "catalog.staging_manifest_missing",
    "catalog.staging_unsupported_artifact", "catalog.staging_digest_pin",
    "runner.start", "runner.deliver_event", "runner.health",
    "runner.drain_shutdown", "event.redaction",
    "permission.required_capability_refused",
    "permission.isolation_no_downgrade",
]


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
        "event_types": ["task.completed", "task.failed", "task.cancelled"],
        "capabilities": {"requested": [], "required": []},
        "isolation": {"minimum": "subprocess", "supported": ["subprocess"]},
        "resources": {
            "memory_mib": 256, "cpu_seconds": 2, "wall_seconds": 5,
            "pids": 16, "disk_mib": 64, "output_bytes": 65536,
        },
        "license": "Apache-2.0",
        "description": "Conformance test plugin",
    }
    doc.update(overrides)
    return doc


GOOD_BODY = """
class Plugin:
    def on_event(self, event):
        pass
    def close(self):
        pass
def build():
    return Plugin()
"""


class ConformanceTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self._seq = 0

    def make_wheel(self, body=GOOD_BODY, **manifest_overrides):
        self._seq += 1
        plugin_id = manifest_overrides.pop("plugin_id", "plugin-a")
        module = plugin_id.replace("-", "_")
        doc = manifest_doc(plugin_id, **manifest_overrides)
        dist = f"{module}-1.0.0.dist-info"
        entries = [
            ("forgemind-plugin.json", json.dumps(doc)),
            (f"{module}/__init__.py", ""),
            (f"{module}/plugin.py", body),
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
        return wheel

    def example_wheel(self):
        entries = {
            "forgemind-plugin.json":
                (EXAMPLE / "forgemind-plugin.json").read_bytes(),
            "terminal_counter/__init__.py":
                (EXAMPLE / "terminal_counter/__init__.py").read_bytes(),
            "terminal_counter/plugin.py":
                (EXAMPLE / "terminal_counter/plugin.py").read_bytes(),
            "terminal_counter-1.0.0.dist-info/METADATA":
                b"Name: terminal-counter\nVersion: 1.0.0\n",
            "terminal_counter-1.0.0.dist-info/WHEEL":
                b"Wheel-Version: 1.0\n",
            "terminal_counter-1.0.0.dist-info/RECORD": b"",
        }
        wheel = self.base / "terminal_counter-1.0.0.whl"
        with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in entries.items():
                archive.writestr(name, data)
        return wheel

    def assert_all_cases_recorded(self, report):
        self.assertEqual([case.case_id for case in report.cases],
                         EXPECTED_CASE_IDS)


class ExamplePluginTests(ConformanceTestCase):
    def test_example_manifest_matches_host_contract(self):
        manifest = parse_manifest(
            (EXAMPLE / "forgemind-plugin.json").read_bytes())
        self.assertEqual(manifest.plugin_id, "terminal-counter")
        self.assertEqual(str(manifest.entrypoint),
                         "terminal_counter.plugin:build")
        self.assertEqual(negotiate_api(manifest.observer_api,
                                       DEFAULT_HOST_API).major, 1)
        self.assertEqual(manifest.isolation.minimum, "subprocess")
        self.assertEqual(set(manifest.event_types),
                         {"task.completed", "task.failed",
                          "task.cancelled"})
        self.assertEqual(manifest.capabilities.required, ())
        self.assertEqual(manifest.capabilities.requested, ())
        # The pre-migration example is untouched.
        self.assertTrue((REPO / "examples" / "terminal_counter.py").is_file())
        self.assertTrue((EXAMPLE / "README.md").is_file())

    def test_example_plugin_counts_in_process(self):
        spec = importlib.util.spec_from_file_location(
            "example_terminal_counter_plugin",
            EXAMPLE / "terminal_counter" / "plugin.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        plugin = module.build()
        plugin.initialize({"plugin_id": "terminal-counter"}, {})
        plugin.start()
        for event_type in ("task.completed", "task.completed",
                           "task.failed", "task.cancelled",
                           "task.running"):
            plugin.on_event(SimpleNamespace(
                id="e", type=event_type, created_at=1.0,
                reason_code=None))
        self.assertEqual(plugin.counts(), {
            "task.completed": 2, "task.failed": 1, "task.cancelled": 1})
        self.assertEqual(plugin.health()["counts"]["task.completed"], 2)
        plugin.drain(1.0)
        plugin.stop("shutdown")
        plugin.close()
        self.assertTrue(plugin.health()["closed"])

    def test_example_end_to_end_catalog_runner_health(self):
        catalog = PluginCatalog(self.base / "catalog")
        record = catalog.install_wheel(self.example_wheel())
        self.assertEqual(record.plugin_id, "terminal-counter")
        self.assertEqual(catalog.get("terminal-counter").status, "disabled")
        entry = catalog.prepare_enable("terminal-counter")
        self.assertEqual(entry.status, "enabled")
        runner = SubprocessPluginRunner.from_catalog(
            catalog, "terminal-counter")
        self.addCleanup(runner.shutdown)
        runner.start()
        for index, event_type in enumerate(
                ("task.completed", "task.failed", "task.cancelled")):
            outcome = runner.deliver(PluginEvent(
                id=f"evt-{index}", type=event_type,
                created_at=1700000000.0,
                reason_code="unknown" if event_type == "task.failed"
                else None))
            self.assertEqual(outcome.status, "delivered")
        dropped = runner.deliver(PluginEvent(
            id="evt-x", type="task.running", created_at=1700000000.0))
        self.assertEqual(dropped.status, "dropped")
        health = runner.health()
        self.assertEqual(health.state, "ready")
        self.assertTrue(health.child_alive)
        self.assertEqual(health.stats.delivered, 3)
        self.assertEqual(health.stats.dropped_not_subscribed, 1)
        self.assertTrue(runner.drain(timeout=3.0))
        self.assertTrue(runner.shutdown(timeout=3.0))


class ConformanceSuiteTests(ConformanceTestCase):
    def test_example_wheel_passes_and_report_is_bound(self):
        wheel = self.example_wheel()
        report = run_conformance(wheel)
        self.assert_all_cases_recorded(report)
        self.assertTrue(report.passed, report.to_dict())
        self.assertEqual(report.passed_count, len(EXPECTED_CASE_IDS))
        self.assertEqual(report.suite_version, CONFORMANCE_SUITE_VERSION)
        self.assertEqual(report.plugin_id, "terminal-counter")
        self.assertEqual(report.plugin_version, "1.0.0")
        self.assertEqual(
            report.artifact_sha256,
            hashlib.sha256(wheel.read_bytes()).hexdigest())
        manifest = parse_manifest(
            (EXAMPLE / "forgemind-plugin.json").read_bytes())
        self.assertEqual(report.manifest_sha256, manifest.manifest_sha256)
        body = report.to_dict()
        self.assertEqual(body["environment"]["python"],
                         platform.python_version())
        self.assertEqual(body["environment"]["system"], platform.system())
        self.assertIs(body["security_certification"], False)
        self.assertEqual(body["isolation_level_tested"], "subprocess")
        self.assertEqual(
            set(body["not_implemented"]),
            {"signature", "tuf", "registry", "container", "microvm"})
        self.assertIn("not a security certification", body["notice"])
        # Digest binds the canonical body; no paths/timestamps inside.
        digest_body = {k: v for k, v in body.items()
                       if k != "report_sha256"}
        self.assertEqual(
            report.digest,
            hashlib.sha256(canonical_json_bytes(digest_body)).hexdigest())
        self.assertNotIn(str(self.base).encode(), report.canonical_bytes())

    def test_report_digest_is_deterministic(self):
        wheel = self.example_wheel()
        first = run_conformance(wheel)
        second = run_conformance(wheel)
        self.assertEqual(first.canonical_bytes(), second.canonical_bytes())
        self.assertEqual(first.digest, second.digest)

    def test_initialize_failure_records_every_later_case(self):
        body = """
class Plugin:
    def initialize(self, context, config):
        raise RuntimeError("boom with secret text")
    def on_event(self, event):
        pass
def build():
    return Plugin()
"""
        report = run_conformance(self.make_wheel(body))
        self.assert_all_cases_recorded(report)
        self.assertFalse(report.passed)
        self.assertEqual(report.case("manifest.parse").status, "passed")
        self.assertEqual(report.case("catalog.prepare_enable").status,
                         "passed")
        self.assertEqual(report.case("runner.start").status, "failed")
        self.assertEqual(report.case("runner.start").code, "plugin_error")
        for case_id in ("runner.deliver_event", "runner.health",
                        "runner.drain_shutdown"):
            self.assertEqual(report.case(case_id).status, "failed", case_id)
        # Independent later categories still ran and passed.
        for case_id in ("event.redaction",
                        "permission.required_capability_refused",
                        "permission.isolation_no_downgrade",
                        "catalog.staging_traversal"):
            self.assertEqual(report.case(case_id).status, "passed", case_id)
        self.assertNotIn(b"secret text", report.canonical_bytes())

    def test_bad_manifest_fails_dependents_but_not_probes(self):
        report = run_conformance(self.make_wheel(version="01.0.0"))
        self.assert_all_cases_recorded(report)
        self.assertFalse(report.passed)
        self.assertIsNone(report.plugin_id)
        self.assertIsNotNone(report.artifact_sha256)
        for case_id in ("manifest.parse", "manifest.api_negotiation",
                        "manifest.resolver", "catalog.install",
                        "catalog.prepare_enable", "runner.start"):
            self.assertEqual(report.case(case_id).status, "failed", case_id)
        for case_id in ("manifest.strict_json_negatives",
                        "catalog.staging_pth", "event.redaction",
                        "permission.required_capability_refused"):
            self.assertEqual(report.case(case_id).status, "passed", case_id)

    def test_required_capability_artifact_is_refused(self):
        wheel = self.make_wheel(capabilities={
            "requested": ["network.egress"], "required": ["network.egress"]})
        report = run_conformance(wheel)
        self.assert_all_cases_recorded(report)
        self.assertEqual(report.case("catalog.install").status, "passed")
        enable = report.case("catalog.prepare_enable")
        self.assertEqual((enable.status, enable.code),
                         ("failed", "capability_unavailable"))
        self.assertEqual(report.case("runner.start").code,
                         "capability_unavailable")
        self.assertEqual(
            report.case("permission.required_capability_refused").status,
            "passed")

    def test_container_isolation_is_not_downgraded(self):
        wheel = self.make_wheel(isolation={
            "minimum": "container", "supported": ["container", "microvm"]})
        report = run_conformance(wheel)
        self.assert_all_cases_recorded(report)
        self.assertEqual(report.case("catalog.prepare_enable").status,
                         "passed")
        start = report.case("runner.start")
        self.assertEqual((start.status, start.code),
                         ("failed", "isolation_unsupported"))
        self.assertEqual(
            report.case("permission.isolation_no_downgrade").status,
            "passed")

    def test_missing_artifact_is_a_report_not_an_exception(self):
        report = run_conformance(self.base / "nope.whl")
        self.assert_all_cases_recorded(report)
        self.assertFalse(report.passed)
        self.assertIsNone(report.artifact_sha256)
        self.assertEqual(report.case("manifest.parse").code,
                         "artifact_missing")
        self.assertEqual(report.case("event.redaction").status, "passed")

    def test_api_misuse_raises(self):
        with self.assertRaises(ConformanceError):
            run_conformance("")
        with self.assertRaises(ConformanceError):
            run_conformance(self.example_wheel(), config=[])
        with self.assertRaises(ConformanceError):
            run_conformance(self.example_wheel(), candidates=[object()])

    def test_work_dir_is_caller_owned(self):
        work = self.base / "work"
        report = run_conformance(self.example_wheel(), work_dir=work)
        self.assertTrue(report.passed)
        self.assertTrue(any(work.iterdir()))


if __name__ == "__main__":
    unittest.main()
