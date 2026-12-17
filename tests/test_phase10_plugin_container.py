"""Phase 10.9: catalog plugins inside the gated bubblewrap container.

Unit tests inject a fake (host-asserted) conformance report bound to
a stubbed runner digest and a fake spawn seam that runs the guest
bootstrap directly on the host, so admission/gate/revocation/audit
logic is exercised without bubblewrap; they are never container
evidence. Real tests run the combined conformance suite for genuine
evidence and execute a container-minimum plugin in real bubblewrap;
they skip only when bubblewrap is genuinely unavailable.

Guest observations use the only channel the fixed-shape ack protocol
allows: the plugin asserts its environment/filesystem/network
conditions and raises on failure, so a ``delivered``/``ok`` ack means
the assertions held. Plugin return values stay discarded by design.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings
import zipfile
from pathlib import Path

from forgemind.audit_spool import AuditSpool, RevocationRegistry
from forgemind.conformance import (
    CapabilityProbe,
    CaseResult,
    ObservationEvidence,
    default_registry,
    evaluate_suite,
)
from forgemind.conformance_gate import (
    DEFAULT_MAX_AGE_SECONDS,
    ConformanceReport,
    build_report,
)
from forgemind.host_conformance import run_combined_conformance
from forgemind.l2_runner import (
    _PLUGIN_BOOTSTRAP,
    PLUGIN_GUEST_DIR,
    BubblewrapRunner,
    clean_env,
)
from forgemind import plugin_container as plugin_container_module
from forgemind.plugin_catalog import PluginCatalog
from forgemind.plugin_container import (
    ContainerPluginRunner,
    open_plugin_runner,
)
from forgemind.plugin_manifest import ManifestError, parse_manifest
from forgemind.sandbox_policy import SandboxLimits
from forgemind.plugin_runner import (
    PluginEvent,
    RunnerError,
    RunnerLimits,
    SubprocessPluginRunner,
)

HAS_BWRAP = shutil.which("bwrap") is not None
IS_LINUX = os.uname().sysname == "Linux"
FAKE_DIGEST = "a" * 64
HOST_HASH = "b" * 64
NOW = 1_800_000_000
REGISTRY = default_registry()


def fake_report(runner, *, digest=FAKE_DIGEST, created=NOW):
    declared = runner.declared_capabilities
    cases = tuple(
        CaseResult(
            case.case_id, "passed", "container",
            evidence=ObservationEvidence(
                runner_digest=digest, suite_digest=REGISTRY.digest,
                sentinel_requests=0, sentinel_reads=0,
                sentinel_writes=0, sentinel_observed=True,
                positive_control_passed=True, exit_code=0,
                denial_code=case.expected_denial))
        for case in REGISTRY.cases)
    probes = tuple(
        [CapabilityProbe(name, "passed", "passed", digest)
         for name in sorted(declared)]
        + [CapabilityProbe("cgroup", "skipped", "skipped", digest)])
    return ConformanceReport(
        level="container", runner_digest=digest,
        suite_digest=REGISTRY.digest, host_id_hash=HOST_HASH,
        created_at_epoch=created,
        declared_capabilities=frozenset(declared), cases=cases,
        probes=probes,
        evaluation=evaluate_suite(cases, "container", REGISTRY,
                                  expected_runner_digest=digest))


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
        "isolation": {"minimum": "container",
                      "supported": ["container"]},
        # Must equal the default BubblewrapRunner limits (10.9
        # admission rule: argv-bound resources match the report).
        "resources": {
            "memory_mib": 256, "cpu_seconds": 2, "wall_seconds": 5,
            "pids": 16, "disk_mib": 64, "output_bytes": 65536,
        },
        "license": "Apache-2.0",
        "description": "Container test plugin",
    }
    doc.update(overrides)
    return doc


def event(event_id="evt-1", type="task.completed"):
    return PluginEvent(id=event_id, type=type,
                       created_at=1700000000.0)


COUNTING_BODY = """
class Plugin:
    def initialize(self, context, config):
        assert context["isolation"] == "container", context
        self.count = 0
    def on_event(self, event):
        self.count += 1
        print("plugin stdout must not corrupt the protocol")
    def health(self):
        return {"count": self.count}
def build():
    return Plugin()
"""

# Writes a host-visible marker if it ever executes outside the
# container (the baked host path does not exist in the guest).
def marker_body(marker):
    return f"""
class Plugin:
    def initialize(self, context, config):
        try:
            with open({str(marker)!r}, "w") as fh:
                fh.write(context["isolation"])
        except OSError:
            pass
    def on_event(self, event):
        pass
def build():
    return Plugin()
"""


class ContainerTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.marker = self.base / "executed.marker"
        self._seq = 0
        self._runners = []
        self.addCleanup(self._shutdown_all)
        self.clock = [float(NOW)]

    def _shutdown_all(self):
        for runner in self._runners:
            runner.shutdown(timeout=2.0)

    def make_catalog(self, body=COUNTING_BODY, *, enable=True,
                     **manifest_overrides):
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
            with zipfile.ZipFile(wheel, "w",
                                 zipfile.ZIP_DEFLATED) as archive:
                for name, data in entries:
                    archive.writestr(name, data)
        catalog = PluginCatalog(self.base / f"catalog-{self._seq}")
        catalog.install_wheel(wheel)
        if enable:
            catalog.prepare_enable(plugin_id)
        return catalog, plugin_id

    def stub_bwrap(self, *, digest=FAKE_DIGEST):
        """Real BubblewrapRunner, identity stubbed, spawn seam runs
        the guest bootstrap on the host (unit tests only)."""
        runner = BubblewrapRunner(bwrap_path="/nonexistent/bwrap")
        runner.runner_digest = lambda limits=None: digest
        runner.available = lambda: True

        def fake_spawn(payload_dir, rpc_fd):
            runner.plugin_guest_dir = str(payload_dir)
            limits = runner.limits
            return subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", "-c",
                 _PLUGIN_BOOTSTRAP,
                 str(limits.cpu_seconds),
                 str(limits.memory_mib * 1024 * 1024),
                 str(limits.disk_mib * 1024 * 1024),
                 # RLIMIT_NPROC is per-real-uid: the host uid is
                 # already over the guest cap, unlike guest uid
                 # 65534 in real bubblewrap. Fake seam only.
                 "100000", "64", str(rpc_fd),
                 str(32 * 1024), str(payload_dir)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, env=clean_env(),
                start_new_session=True, close_fds=True,
                pass_fds=(rpc_fd,))

        runner.spawn_plugin = fake_spawn
        return runner

    def container_runner(self, catalog, plugin_id="plugin-a", **kwargs):
        kwargs.setdefault("bubblewrap_runner", self.stub_bwrap())
        if "evidence" not in kwargs:
            kwargs["evidence"] = fake_report(kwargs["bubblewrap_runner"])
        kwargs.setdefault("clock", lambda: self.clock[0])
        kwargs.setdefault("expected_host_id_hash", HOST_HASH)
        runner = ContainerPluginRunner.from_catalog(
            catalog, plugin_id, **kwargs)
        self._runners.append(runner)
        return runner

    def assert_code(self, code, fn, *args, **kwargs):
        with self.assertRaises(RunnerError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code)
        return ctx.exception


class AdmissionTests(ContainerTestCase):
    def test_gate_passing_fake_executes_via_spawn_seam(self):
        catalog, _ = self.make_catalog()
        runner = self.container_runner(catalog)
        self.assertEqual(runner.isolation, "container")
        runner.start()
        self.assertEqual(runner.state, "ready")
        outcome = runner.deliver(event())
        self.assertEqual((outcome.status, outcome.code),
                         ("delivered", "ok"))
        self.assertEqual(runner.health().state, "ready")
        self.assertTrue(runner.drain(timeout=3.0))
        self.assertTrue(runner.shutdown(timeout=3.0))
        self.assertEqual(runner.stats().delivered, 1)

    def test_missing_evidence_refused_no_fallback(self):
        catalog, _ = self.make_catalog(marker_body(self.marker))
        self.assert_code(
            "conformance_report_missing",
            ContainerPluginRunner.from_catalog, catalog, "plugin-a",
            bubblewrap_runner=self.stub_bwrap(), evidence=None,
            clock=lambda: self.clock[0],
            expected_host_id_hash=HOST_HASH)
        self.assertFalse(self.marker.exists())

    def test_expired_and_digest_mismatch_refused(self):
        catalog, _ = self.make_catalog(marker_body(self.marker))
        bwrap = self.stub_bwrap()
        expired = fake_report(bwrap, created=NOW - DEFAULT_MAX_AGE_SECONDS - 1)
        self.assert_code(
            "report_expired", self.container_runner, catalog,
            bubblewrap_runner=bwrap, evidence=expired)
        other = fake_report(bwrap, digest="c" * 64)
        self.assert_code(
            "runner_digest_mismatch", self.container_runner, catalog,
            bubblewrap_runner=bwrap, evidence=other)
        self.assertFalse(self.marker.exists())

    def test_no_bubblewrap_runner_refused(self):
        catalog, _ = self.make_catalog()
        self.assert_code(
            "runner_unavailable",
            ContainerPluginRunner.from_catalog, catalog, "plugin-a",
            bubblewrap_runner=None, evidence=None)

    def test_microvm_minimum_not_released(self):
        catalog, _ = self.make_catalog(
            isolation={"minimum": "microvm",
                       "supported": ["container", "microvm"]})
        self.assert_code(
            "level_not_released", self.container_runner, catalog)
        self.assert_code(
            "level_not_released", open_plugin_runner, catalog,
            "plugin-a", bubblewrap_runner=self.stub_bwrap(),
            evidence=fake_report(self.stub_bwrap()))

    def test_supported_excluding_container_refused(self):
        catalog, _ = self.make_catalog(
            isolation={"minimum": "subprocess",
                       "supported": ["subprocess"]})
        self.assert_code(
            "isolation_unsupported", self.container_runner, catalog,
            host_minimum="container")

    def test_overdeclared_capability_grant_refused(self):
        catalog, _ = self.make_catalog()
        self.assert_code(
            "capability_not_declared", self.container_runner, catalog,
            granted_capabilities={"network.egress"})

    def test_declared_but_ungrantable_capability_refused(self):
        catalog, _ = self.make_catalog(
            capabilities={"requested": ["network.egress"],
                          "required": []})
        self.assert_code(
            "capability_unavailable", self.container_runner, catalog,
            granted_capabilities={"network.egress"})
        # Requested-but-not-granted optional capability: admitted,
        # simply not provided (no egress in the guest).
        runner = self.container_runner(catalog)
        runner.start()
        self.assertEqual(runner.deliver(event()).status, "delivered")

    def test_required_capability_refused(self):
        catalog, _ = self.make_catalog(
            capabilities={"requested": ["secret.use"],
                          "required": ["secret.use"]},
            enable=False)
        record = catalog.get("plugin-a").active

        class EnabledCatalog(PluginCatalog):
            def get(self, plugin_id):
                entry = super().get(plugin_id)
                return type(entry)(
                    plugin_id=entry.plugin_id, status="enabled",
                    active_version=entry.active_version,
                    versions=entry.versions,
                    known_good=entry.known_good)

            def verify(self, plugin_id):
                return record

        fake = EnabledCatalog.__new__(EnabledCatalog)
        fake.__dict__.update(catalog.__dict__)
        self.assert_code(
            "capability_unavailable", self.container_runner, fake)

    def test_limits_mismatch_refused(self):
        resources = manifest_doc()["resources"]
        resources["memory_mib"] = 512
        catalog, _ = self.make_catalog(resources=resources)
        self.assert_code(
            "limits_mismatch", self.container_runner, catalog)
        catalog2, _ = self.make_catalog()
        self.assert_code(
            "limits_mismatch", self.container_runner, catalog2,
            limits=RunnerLimits(max_frame_bytes=64 * 1024))

    def test_disabled_unknown_quarantined_refused(self):
        catalog, _ = self.make_catalog(enable=False)
        self.assert_code(
            "not_enabled", self.container_runner, catalog)
        catalog2, _ = self.make_catalog()
        self.assert_code(
            "not_found", self.container_runner, catalog2, "nope")
        catalog2.quarantine("plugin-a", "manual")
        self.assert_code(
            "quarantined", self.container_runner, catalog2)


class DispatcherTests(ContainerTestCase):
    def test_subprocess_minimum_keeps_trusted_path(self):
        body = COUNTING_BODY.replace(
            'assert context["isolation"] == "container", context',
            'assert context["isolation"] == "subprocess", context')
        catalog, _ = self.make_catalog(
            body,
            isolation={"minimum": "subprocess",
                       "supported": ["subprocess", "container"]})
        runner = open_plugin_runner(catalog, "plugin-a")
        self._runners.append(runner)
        self.assertIsInstance(runner, SubprocessPluginRunner)
        self.assertNotIsInstance(runner, ContainerPluginRunner)
        runner.start()
        self.assertEqual(runner.deliver(event()).status, "delivered")

    def test_container_minimum_without_evidence_never_downgrades(self):
        catalog, _ = self.make_catalog(marker_body(self.marker))
        self.assert_code(
            "conformance_report_missing", open_plugin_runner,
            catalog, "plugin-a",
            bubblewrap_runner=self.stub_bwrap(), evidence=None)
        self.assertFalse(self.marker.exists())

    def test_host_container_minimum_upgrades_supported_plugin(self):
        catalog, _ = self.make_catalog(
            isolation={"minimum": "subprocess",
                       "supported": ["subprocess", "container"]})
        bwrap = self.stub_bwrap()
        runner = open_plugin_runner(
            catalog, "plugin-a", host_minimum="container",
            bubblewrap_runner=bwrap, evidence=fake_report(bwrap),
            clock=lambda: self.clock[0],
            expected_host_id_hash=HOST_HASH)
        self._runners.append(runner)
        self.assertIsInstance(runner, ContainerPluginRunner)
        runner.start()
        self.assertEqual(runner.deliver(event()).status, "delivered")

    def test_container_args_on_subprocess_route_refused(self):
        catalog, _ = self.make_catalog(
            isolation={"minimum": "subprocess",
                       "supported": ["subprocess"]})
        self.assert_code(
            "invalid_config", open_plugin_runner, catalog, "plugin-a",
            bubblewrap_runner=self.stub_bwrap())


class LifecycleTests(ContainerTestCase):
    def test_gate_expiry_at_start_refused_no_spawn(self):
        catalog, _ = self.make_catalog(marker_body(self.marker))
        runner = self.container_runner(catalog)
        self.clock[0] += DEFAULT_MAX_AGE_SECONDS + 1
        self.assert_code("report_expired", runner.start)
        self.assertEqual(runner.state, "failed")
        self.assertFalse(self.marker.exists())

    def test_gate_expiry_mid_session_refuses_and_terminates(self):
        catalog, _ = self.make_catalog()
        runner = self.container_runner(catalog)
        runner.start()
        self.assertEqual(runner.deliver(event()).status, "delivered")
        self.clock[0] += DEFAULT_MAX_AGE_SECONDS + 1
        outcome = runner.deliver(event("evt-2"))
        self.assertEqual((outcome.status, outcome.code),
                         ("failed", "report_expired"))
        self.assertEqual(runner.state, "failed")
        self.assertFalse(runner.health().child_alive)
        # Still no fallback: further calls keep refusing.
        self.assertEqual(runner.deliver(event("evt-3")).code,
                         "not_ready")

    def test_revoke_refuses_new_calls_and_terminates(self):
        catalog, _ = self.make_catalog()
        registry = RevocationRegistry()
        runner = self.container_runner(
            catalog, revocation_registry=registry,
            session_id="sess-revoke")
        runner.start()
        self.assertEqual(runner.deliver(event()).status, "delivered")
        runner.revoke()
        self.assertTrue(registry.is_revoked(
            session_id="sess-revoke", principal="host", generation=0))
        outcome = runner.deliver(event("evt-2"))
        self.assertEqual((outcome.status, outcome.code),
                         ("failed", "revoked"))
        self.assertEqual(runner.stats().dropped_revoked, 1)
        self.assertFalse(runner.enqueue(event("evt-3")))
        health = runner.health()
        self.assertFalse(health.child_alive)
        # Cleanup stays allowed and idempotent.
        runner.shutdown(timeout=2.0)
        runner.revoke()

    def test_external_registry_revocation_refuses(self):
        catalog, _ = self.make_catalog()
        registry = RevocationRegistry()
        runner = self.container_runner(
            catalog, revocation_registry=registry,
            session_id="sess-ext", principal="alice", generation=3)
        runner.start()
        registry.revoke_principal("alice")
        outcome = runner.deliver(event())
        self.assertEqual((outcome.status, outcome.code),
                         ("failed", "revoked"))
        self.assertEqual(runner.state, "failed")

    def test_revoke_before_start_refuses_start(self):
        catalog, _ = self.make_catalog(marker_body(self.marker))
        runner = self.container_runner(catalog)
        runner.revoke()
        self.assert_code("revoked", runner.start)
        self.assertFalse(self.marker.exists())

    def test_timeout_kills_process_tree(self):
        pid_file = self.base / "child.pid"
        body = f"""
import subprocess, sys, time
class Plugin:
    def on_event(self, event):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"])
        with open({str(pid_file)!r}, "w") as fh:
            fh.write(str(child.pid))
        time.sleep(30)
def build():
    return Plugin()
"""
        catalog, _ = self.make_catalog(body)
        runner = self.container_runner(
            catalog, limits=RunnerLimits(event_timeout=0.5))
        runner.start()
        started = time.monotonic()
        outcome = runner.deliver(event(), timeout=10.0)
        self.assertEqual((outcome.status, outcome.code),
                         ("failed", "timeout"))
        self.assertLess(time.monotonic() - started, 10.0)
        self.assertEqual(runner.state, "failed")
        self.assertEqual(runner.stats().timeouts, 1)
        self.assertFalse(runner.health().child_alive)
        child_pid = int(pid_file.read_text())
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                break
            # A zombie is dead; its (dead) parent cannot reap it.
            try:
                state = Path(f"/proc/{child_pid}/stat").read_bytes() \
                    .rsplit(b")", 1)[1].split()[0]
            except OSError:
                break
            if state == b"Z":
                break
            time.sleep(0.02)
        else:
            self.fail(f"descendant {child_pid} survived tree kill")


class AuditTests(ContainerTestCase):
    def spool(self):
        spool = AuditSpool(self.base / "audit.db")
        self.addCleanup(spool.close)
        return spool

    def events(self, spool):
        return [record.event.event for record in spool.records()]

    def test_started_finished_and_chain(self):
        catalog, _ = self.make_catalog()
        spool = self.spool()
        runner = self.container_runner(
            catalog, audit_spool=spool, session_id="sess-audit")
        runner.start()
        runner.deliver(event())
        self.assertTrue(runner.shutdown(timeout=3.0))
        self.assertEqual(self.events(spool), ["started", "finished"])
        record = spool.records()[0].event
        self.assertEqual(record.level, "container")
        self.assertEqual(record.plugin_id, "plugin-a")
        self.assertEqual(record.policy_digest, runner.report_digest)
        self.assertTrue(spool.verify().ok)

    def test_gate_refusal_audited(self):
        catalog, _ = self.make_catalog()
        spool = self.spool()
        bwrap = self.stub_bwrap()
        expired = fake_report(
            bwrap, created=NOW - DEFAULT_MAX_AGE_SECONDS - 1)
        self.assert_code(
            "report_expired", self.container_runner, catalog,
            bubblewrap_runner=bwrap, evidence=expired,
            audit_spool=spool, session_id="sess-refused")
        self.assertEqual(self.events(spool), ["refused_no_backend"])

    def test_capability_and_limits_refusals_audited(self):
        spool = self.spool()
        catalog, _ = self.make_catalog()
        self.assert_code(
            "capability_not_declared", self.container_runner, catalog,
            granted_capabilities={"tool.invoke"},
            audit_spool=spool, session_id="sess-cap")
        resources = manifest_doc()["resources"]
        resources["pids"] = 32
        catalog2, _ = self.make_catalog(resources=resources)
        self.assert_code(
            "limits_mismatch", self.container_runner, catalog2,
            audit_spool=spool, session_id="sess-limits")
        self.assertEqual(self.events(spool),
                         ["refused_capability", "refused_limits"])

    def test_revoked_and_timeout_audited(self):
        spool = self.spool()
        catalog, _ = self.make_catalog()
        runner = self.container_runner(
            catalog, audit_spool=spool, session_id="sess-rev-audit")
        runner.start()
        runner.revoke()
        self.assertEqual(self.events(spool), ["started", "revoked"])

        body = """
import time
class Plugin:
    def on_event(self, event):
        time.sleep(30)
def build():
    return Plugin()
"""
        catalog2, _ = self.make_catalog(body)
        runner2 = self.container_runner(
            catalog2, audit_spool=spool, session_id="sess-timeout",
            limits=RunnerLimits(event_timeout=0.5))
        runner2.start()
        self.assertEqual(runner2.deliver(event(), timeout=10.0).code,
                         "timeout")
        self.assertEqual(
            self.events(spool),
            ["started", "revoked", "started", "deadline_exceeded",
             "terminated"])

    def test_broken_spool_refuses_start_unaudited(self):
        catalog, _ = self.make_catalog(marker_body(self.marker))
        spool = AuditSpool(self.base / "no-such-dir" / "audit.db")
        self.addCleanup(spool.close)
        self.assertFalse(spool.can_start_new_job())
        runner = self.container_runner(
            catalog, audit_spool=spool, session_id="sess-broken")
        self.assert_code("audit_unavailable", runner.start)
        self.assertFalse(self.marker.exists())


class ArgvTemplateTests(unittest.TestCase):
    def test_plugin_argv_shape_and_env(self):
        runner = BubblewrapRunner(bwrap_path="/usr/bin/bwrap")
        env = clean_env({"PATH": "/usr/bin:/bin",
                         "FM_SECRET": "must-not-cross"})
        argv = runner.build_plugin_argv(
            "/host/catalog/payload", 7, env=env, seccomp_fd=9)
        self.assertIn("--unshare-net", argv)
        self.assertIn("--unshare-pid", argv)
        bind = argv.index("--ro-bind", argv.index("/usr") + 1)
        self.assertEqual(argv[bind + 1:bind + 3],
                         ["/host/catalog/payload", PLUGIN_GUEST_DIR])
        self.assertNotIn("must-not-cross", argv)
        self.assertNotIn("FM_SECRET", " ".join(argv))
        self.assertEqual(argv[-1], PLUGIN_GUEST_DIR)
        self.assertIn("7", argv)
        # Host payload path appears exactly once (the bind source);
        # guest-visible tail addresses only /plugin.
        self.assertEqual(
            sum("/host/catalog/payload" in arg for arg in argv), 1)

    def test_spawn_refuses_without_bwrap_or_payload(self):
        runner = BubblewrapRunner(bwrap_path="/nonexistent/bwrap")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(Exception) as ctx:
                runner.spawn_plugin(tmp, 3)
            self.assertEqual(ctx.exception.code, "runner_unavailable")
            with self.assertRaises(Exception) as ctx:
                runner.spawn_plugin(os.path.join(tmp, "missing"), 3)
            self.assertEqual(ctx.exception.code, "invalid_path")


GUEST_ASSERT_BODY = """
import os, socket
class Plugin:
    def initialize(self, context, config):
        assert context["isolation"] == "container", context
        assert os.getcwd() == "/tmp"
        assert os.environ.get("HOME") == "/tmp"
        assert "FM_SECRET" not in os.environ, sorted(os.environ)
        assert not os.path.exists("/home")
        assert os.path.isdir("/plugin")
        assert os.path.isfile("/plugin/plugin_a/plugin.py")
        try:
            open("/plugin/evil", "w")
            raise AssertionError("/plugin must be read-only")
        except OSError:
            pass
        with open("/tmp/scratch", "w") as fh:
            fh.write("ok")
        sock = socket.socket()
        sock.settimeout(1.0)
        try:
            sock.connect(("1.1.1.1", 443))
            raise AssertionError("network egress must be denied")
        except OSError:
            pass
        finally:
            sock.close()
        self.count = 0
    def on_event(self, event):
        assert event.type in ("task.completed", "task.failed")
        self.count += 1
    def health(self):
        assert self.count == 2, self.count
        return {"count": self.count}
def build():
    return Plugin()
"""


@unittest.skipUnless(HAS_BWRAP and IS_LINUX,
                     "bubblewrap/Linux unavailable")
class RealContainerTests(ContainerTestCase):
    def test_real_conformance_evidence_then_plugin_executes(self):
        catalog, _ = self.make_catalog(GUEST_ASSERT_BODY)
        spool = AuditSpool(self.base / "audit.db")
        self.addCleanup(spool.close)
        bwrap = BubblewrapRunner()
        run = run_combined_conformance(bwrap)
        self.assertTrue(run.evaluation.allowed,
                        run.evaluation.reasons)
        report = build_report(bwrap, run)
        os.environ["FM_SECRET"] = "must-not-cross"
        self.addCleanup(os.environ.pop, "FM_SECRET", None)
        runner = ContainerPluginRunner.from_catalog(
            catalog, "plugin-a", bubblewrap_runner=bwrap,
            evidence=report, audit_spool=spool,
            session_id="sess-real")
        self._runners.append(runner)
        runner.start()
        self.assertEqual(runner.state, "ready")
        self.assertEqual(runner.deliver(event()).status, "delivered")
        self.assertEqual(
            runner.deliver(event("evt-2", "task.failed")).status,
            "delivered")
        health = runner.health()
        self.assertTrue(health.child_alive)
        self.assertTrue(runner.drain(timeout=3.0))
        self.assertTrue(runner.shutdown(timeout=3.0))
        self.assertEqual(runner.state, "stopped")
        self.assertEqual(
            [r.event.event for r in spool.records()],
            ["started", "finished"])
        self.assertTrue(spool.verify().ok)

    def test_real_gate_failure_never_downgrades(self):
        catalog, _ = self.make_catalog(marker_body(self.marker))
        bwrap = BubblewrapRunner()
        digest = bwrap.runner_digest()
        self.assertIsNotNone(digest)
        expired = fake_report(
            bwrap, digest=digest,
            created=int(time.time()) - DEFAULT_MAX_AGE_SECONDS - 60)
        # fake_report binds HOST_HASH; use the real host hash path by
        # expecting whichever fixed gate code fires first is a
        # refusal -- here host_mismatch precedes expiry in reasons
        # order only if both apply, so assert refusal + no execution
        # and separately the missing-evidence code.
        with self.assertRaises(RunnerError) as ctx:
            ContainerPluginRunner.from_catalog(
                catalog, "plugin-a", bubblewrap_runner=bwrap,
                evidence=expired)
        self.assertIn(ctx.exception.code,
                      ("host_mismatch", "report_expired"))
        self.assert_code(
            "conformance_report_missing",
            ContainerPluginRunner.from_catalog, catalog, "plugin-a",
            bubblewrap_runner=bwrap, evidence=None)
        self.assertFalse(self.marker.exists())

    def test_real_timeout_and_revocation(self):
        body = """
import subprocess, sys, time
class Plugin:
    def on_event(self, event):
        subprocess.Popen([sys.executable, "-c",
                          "import time; time.sleep(30)"])
        time.sleep(30)
def build():
    return Plugin()
"""
        catalog, _ = self.make_catalog(body)
        bwrap = BubblewrapRunner()
        report = fake_report(bwrap, digest=bwrap.runner_digest(),
                             created=int(time.time()))
        # Host hash differs from the fake report; inject the fake
        # hash so this test exercises execution, not gate evidence
        # (genuine evidence is covered by the combined-run test).
        runner = ContainerPluginRunner.from_catalog(
            catalog, "plugin-a", bubblewrap_runner=bwrap,
            evidence=report, expected_host_id_hash=HOST_HASH,
            limits=RunnerLimits(event_timeout=0.5))
        self._runners.append(runner)
        runner.start()
        started = time.monotonic()
        outcome = runner.deliver(event(), timeout=15.0)
        self.assertEqual((outcome.status, outcome.code),
                         ("failed", "timeout"))
        self.assertLess(time.monotonic() - started, 15.0)
        self.assertEqual(runner.state, "failed")
        self.assertFalse(runner.health().child_alive)


class GateCacheTests(ContainerTestCase):
    """Phase 10.11: per-call gate revalidation cache.

    The counting seam wraps plugin_container's evaluate_gate /
    select_untrusted_backend references; each full re-verification
    increments both by one. A cache hit increments neither.
    """

    def counting_gate(self):
        counts = {"evaluate": 0, "select": 0}
        module = plugin_container_module
        orig_evaluate = module.evaluate_gate
        orig_select = module.select_untrusted_backend

        def evaluate(*args, **kwargs):
            counts["evaluate"] += 1
            return orig_evaluate(*args, **kwargs)

        def select(*args, **kwargs):
            counts["select"] += 1
            return orig_select(*args, **kwargs)

        module.evaluate_gate = evaluate
        module.select_untrusted_backend = select
        self.addCleanup(setattr, module, "evaluate_gate", orig_evaluate)
        self.addCleanup(
            setattr, module, "select_untrusted_backend", orig_select)
        return counts

    def warm_runner(self, **kwargs):
        counts = self.counting_gate()
        catalog, _ = self.make_catalog()
        runner = self.container_runner(catalog, **kwargs)
        runner.start()
        self.assertEqual(runner.deliver(event()).status, "delivered")
        return runner, counts

    def test_cache_hit_does_not_recompute(self):
        runner, counts = self.warm_runner()
        snapshot = dict(counts)
        for index in range(3):
            self.assertEqual(
                runner.deliver(event(f"evt-hit-{index}")).status,
                "delivered")
        self.assertEqual(runner.health().state, "ready")
        self.assertTrue(runner.drain(timeout=3.0))
        self.assertEqual(counts, snapshot)

    def test_cache_ttl_recomputes_but_still_allows(self):
        runner, counts = self.warm_runner()
        snapshot = dict(counts)
        # Past the 30s cache TTL, well inside report freshness:
        # a miss and full re-verification, still allowed.
        self.clock[0] += 31
        self.assertEqual(
            runner.deliver(event("evt-ttl")).status, "delivered")
        self.assertGreater(counts["evaluate"], snapshot["evaluate"])
        self.assertGreater(counts["select"], snapshot["select"])

    def test_expiry_refuses_and_clears_cache_mid_session(self):
        # Regression of the 10.9 mid-session expiry semantics with
        # a warm cache: the wall clock is checked every call, so
        # the cached allow cannot outlive the report.
        runner, _ = self.warm_runner()
        self.assertIsNotNone(runner._gate_cache)
        self.clock[0] += DEFAULT_MAX_AGE_SECONDS + 1
        outcome = runner.deliver(event("evt-expired"))
        self.assertEqual((outcome.status, outcome.code),
                         ("failed", "report_expired"))
        self.assertEqual(runner.state, "failed")
        self.assertIsNone(runner._gate_cache)
        self.assertFalse(runner.health().child_alive)

    def test_evidence_change_misses(self):
        runner, counts = self.warm_runner()
        snapshot = dict(counts)
        # Evidence is fixed at construction in production; swapping
        # it here simulates any key input changing. A different
        # (still valid) report must miss and re-verify...
        runner._evidence = fake_report(
            runner._bwrap, created=NOW - 10)
        self.assertEqual(
            runner.deliver(event("evt-new-evidence")).status,
            "delivered")
        self.assertGreater(counts["evaluate"], snapshot["evaluate"])
        # ...and an expired replacement is refused, never masked
        # by the previously cached allow.
        runner._evidence = fake_report(
            runner._bwrap,
            created=NOW - DEFAULT_MAX_AGE_SECONDS - 1)
        outcome = runner.deliver(event("evt-expired-evidence"))
        self.assertEqual((outcome.status, outcome.code),
                         ("failed", "report_expired"))
        self.assertIsNone(runner._gate_cache)

    def test_runner_digest_change_misses_and_refuses(self):
        runner, counts = self.warm_runner()
        snapshot = dict(counts)
        runner._bwrap.runner_digest = lambda limits=None: "c" * 64
        outcome = runner.deliver(event("evt-digest"))
        self.assertEqual((outcome.status, outcome.code),
                         ("failed", "runner_digest_mismatch"))
        self.assertGreater(counts["evaluate"], snapshot["evaluate"])
        self.assertIsNone(runner._gate_cache)

    def test_tampered_case_content_misses_and_refuses(self):
        runner, counts = self.warm_runner()
        snapshot = dict(counts)
        # In-place tampering with a case (same length, same stored
        # report_digest) must miss: case contents are in the key,
        # so the full gate sees it and reports the tamper.
        object.__setattr__(runner._evidence.cases[0], "status",
                           "failed")
        outcome = runner.deliver(event("evt-tampered"))
        self.assertEqual((outcome.status, outcome.code),
                         ("failed", "report_tampered"))
        self.assertGreater(counts["evaluate"], snapshot["evaluate"])
        self.assertIsNone(runner._gate_cache)

    def test_refusal_is_not_cached(self):
        runner, _ = self.warm_runner()
        runner._bwrap.runner_digest = lambda limits=None: "c" * 64
        self.assertEqual(runner._admission_refusal(),
                         "runner_digest_mismatch")
        # Restoring the bound digest re-verifies and allows again:
        # the refusal was not cached over the new state.
        runner._bwrap.runner_digest = lambda limits=None: FAKE_DIGEST
        self.assertIsNone(runner._admission_refusal())
        self.assertEqual(
            runner.deliver(event("evt-recovered")).status,
            "delivered")

    def test_revocation_immediate_despite_warm_cache(self):
        registry = RevocationRegistry()
        runner, counts = self.warm_runner(
            revocation_registry=registry, session_id="sess-cache")
        snapshot = dict(counts)
        registry.revoke_session("sess-cache")
        outcome = runner.deliver(event("evt-revoked"))
        self.assertEqual((outcome.status, outcome.code),
                         ("failed", "revoked"))
        self.assertEqual(runner.state, "failed")
        # Revocation is checked before (and outside) the cache:
        # no gate recomputation was needed to refuse.
        self.assertEqual(counts, snapshot)

    def test_concurrent_deliveries_do_not_cross(self):
        runner, counts = self.warm_runner()
        snapshot = dict(counts)
        outcomes = []
        lock = threading.Lock()

        def deliver_batch(worker):
            for index in range(10):
                outcome = runner.deliver(
                    event(f"evt-{worker}-{index}"))
                with lock:
                    outcomes.append(outcome)

        threads = [threading.Thread(target=deliver_batch, args=(n,))
                   for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(len(outcomes), 80)
        self.assertTrue(
            all(outcome.status == "delivered" for outcome in outcomes),
            outcomes)
        self.assertEqual(runner.stats().delivered, 81)
        # Every concurrent admission was a cache hit.
        self.assertEqual(counts, snapshot)


EXAMPLE_DIR = (Path(__file__).resolve().parent.parent
               / "examples" / "terminal_counter_plugin")


class ExamplePluginContainerTests(ContainerTestCase):
    """Phase 10.11: the shipped example supports container."""

    def example_catalog(self):
        entries = {
            "forgemind-plugin.json":
                (EXAMPLE_DIR / "forgemind-plugin.json").read_bytes(),
            "terminal_counter/__init__.py":
                (EXAMPLE_DIR / "terminal_counter/__init__.py")
                .read_bytes(),
            "terminal_counter/plugin.py":
                (EXAMPLE_DIR / "terminal_counter/plugin.py").read_bytes(),
            "terminal_counter-1.0.0.dist-info/METADATA":
                b"Name: terminal-counter\nVersion: 1.0.0\n",
            "terminal_counter-1.0.0.dist-info/WHEEL":
                b"Wheel-Version: 1.0\n",
            "terminal_counter-1.0.0.dist-info/RECORD": b"",
        }
        wheel = self.base / "terminal_counter-1.0.0.whl"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with zipfile.ZipFile(wheel, "w") as archive:
                for name, data in entries.items():
                    archive.writestr(name, data)
        catalog = PluginCatalog(self.base / "example-catalog")
        catalog.install_wheel(wheel)
        catalog.prepare_enable("terminal-counter")
        return catalog

    def test_example_manifest_supports_container(self):
        manifest = parse_manifest(
            (EXAMPLE_DIR / "forgemind-plugin.json").read_bytes())
        # Minimum stays subprocess; container is an upgrade the
        # host may require, never a downgrade.
        self.assertEqual(manifest.isolation.minimum, "subprocess")
        self.assertEqual(set(manifest.isolation.supported),
                         {"subprocess", "container"})
        # Resources already equal the default runner limits the
        # conformance report binds (10.9 limits_mismatch rule).
        defaults = SandboxLimits()
        for name in ("memory_mib", "cpu_seconds", "wall_seconds",
                     "pids", "disk_mib", "output_bytes"):
            self.assertEqual(getattr(manifest.resources, name),
                             getattr(defaults, name), name)

    def test_example_subprocess_path_unchanged(self):
        catalog = self.example_catalog()
        runner = open_plugin_runner(catalog, "terminal-counter")
        self._runners.append(runner)
        self.assertIsInstance(runner, SubprocessPluginRunner)
        self.assertNotIsInstance(runner, ContainerPluginRunner)
        runner.start()
        self.assertEqual(
            runner.deliver(event("evt-1", "task.completed")).status,
            "delivered")
        self.assertEqual(
            runner.deliver(event("evt-2", "task.failed")).status,
            "delivered")
        self.assertEqual(runner.stats().delivered, 2)
        self.assertTrue(runner.shutdown(timeout=3.0))

    @unittest.skipUnless(HAS_BWRAP and IS_LINUX,
                         "bubblewrap/Linux unavailable")
    def test_example_real_container_via_host_minimum(self):
        catalog = self.example_catalog()
        bwrap = BubblewrapRunner()
        run = run_combined_conformance(bwrap)
        self.assertTrue(run.evaluation.allowed, run.evaluation.reasons)
        report = build_report(bwrap, run)
        runner = open_plugin_runner(
            catalog, "terminal-counter", host_minimum="container",
            bubblewrap_runner=bwrap, evidence=report)
        self._runners.append(runner)
        self.assertIsInstance(runner, ContainerPluginRunner)
        self.assertEqual(runner.isolation, "container")
        runner.start()
        for index, event_type in enumerate(
                ("task.completed", "task.failed", "task.cancelled")):
            self.assertEqual(
                runner.deliver(
                    event(f"evt-{index}", event_type)).status,
                "delivered")
        self.assertEqual(runner.health().state, "ready")
        self.assertTrue(runner.drain(timeout=3.0))
        self.assertTrue(runner.shutdown(timeout=3.0))
        self.assertEqual(runner.stats().delivered, 3)


class CgroupExplicitTests(ContainerTestCase):
    """Phase 10.11 C: cgroup stays unimplemented and unclaimed.

    The profile side (select_untrusted_backend with
    required_capabilities={"cgroup"} -> capability_unavailable)
    is covered in tests/test_phase10_wiring.py; the probe staying
    ``skipped`` and the capability staying undeclared are covered
    in tests/test_phase10_l2_runner.py and
    tests/test_phase10_host_conformance.py. Here: the manifest
    side cannot even name it, and a host grant of it is refused.
    """

    def test_manifest_cannot_require_cgroup(self):
        doc = manifest_doc(
            capabilities={"requested": ["cgroup"],
                          "required": ["cgroup"]})
        with self.assertRaises(ManifestError):
            parse_manifest(json.dumps(doc))

    def test_cgroup_grant_refused_and_undeclared(self):
        catalog, _ = self.make_catalog()
        self.assert_code(
            "capability_not_declared", self.container_runner, catalog,
            granted_capabilities={"cgroup"})
        self.assertNotIn(
            "cgroup", BubblewrapRunner().declared_capabilities)


if __name__ == "__main__":
    unittest.main()
