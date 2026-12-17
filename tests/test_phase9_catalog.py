"""Phase 9-B: local catalog, wheel staging, journal, recovery.

No test here imports plugin code; several wheels carry a module that
would write a sentinel file if imported/executed, and the tests assert
the sentinel never appears.
"""

import hashlib
import json
import os
import stat
import sys
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path

from forgemind.plugin_catalog import (
    CatalogError,
    CatalogLimits,
    PluginCatalog,
)


def manifest_doc(plugin_id="plugin-a", version="1.0.0", deps=(), **overrides):
    doc = {
        "schema_version": 1,
        "plugin_id": plugin_id,
        "version": version,
        "kind": "observer",
        "entrypoint": f"{plugin_id.replace('-', '_')}.plugin:build",
        "observer_api": {"major": 1, "min_minor": 0, "max_minor": 0},
        "forgemind_requires": ">=0.2.0,<1.0.0",
        "python_requires": ">=3.10",
        "event_types": ["task.completed"],
        "dependencies": [
            {"plugin_id": dep_id, "version_range": rng, **extra}
            for dep_id, rng, *rest in deps
            for extra in [rest[0] if rest else {}]
        ],
        "capabilities": {"requested": [], "required": []},
        "isolation": {"minimum": "container",
                      "supported": ["container", "microvm"]},
        "resources": {
            "memory_mib": 256, "cpu_seconds": 2, "wall_seconds": 5,
            "pids": 16, "disk_mib": 64, "output_bytes": 65536,
        },
        "license": "Apache-2.0",
        "description": "Catalog test plugin",
    }
    doc.update(overrides)
    return doc


class CatalogTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "catalog"
        self.sentinel = self.base / "executed.txt"
        self._wheel_seq = 0

    def make_wheel(self, plugin_id="plugin-a", version="1.0.0", deps=(),
                   extra_entries=(), omit=(), manifest=None, raw_entries=None,
                   module_body=None):
        self._wheel_seq += 1
        path = self.base / f"wheel-{self._wheel_seq}.whl"
        module = plugin_id.replace("-", "_")
        if raw_entries is not None:
            entries = list(raw_entries)
        else:
            doc = manifest if manifest is not None else manifest_doc(
                plugin_id, version, deps)
            body = module_body if module_body is not None else (
                f"open({str(self.sentinel)!r}, 'w').write('executed')\n"
                "def build():\n    raise AssertionError('must not run')\n"
            )
            dist = f"{module}-{version}.dist-info"
            entries = [
                ("forgemind-plugin.json", json.dumps(doc)),
                (f"{module}/__init__.py", ""),
                (f"{module}/plugin.py", body),
                (f"{dist}/METADATA", f"Name: {module}\nVersion: {version}\n"),
                (f"{dist}/WHEEL", "Wheel-Version: 1.0\n"),
                (f"{dist}/RECORD", ""),
            ]
            entries = [e for e in entries if e[0] not in omit]
            entries.extend(extra_entries)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
                for name, data in entries:
                    if isinstance(name, zipfile.ZipInfo):
                        archive.writestr(name, data)
                    else:
                        archive.writestr(name, data)
        return path

    def catalog(self, **kwargs):
        return PluginCatalog(self.root, **kwargs)

    def assert_code(self, code, fn, *args, **kwargs):
        with self.assertRaises(CatalogError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code)
        return ctx.exception

    def assert_no_execution(self):
        self.assertFalse(self.sentinel.exists(), "plugin code was executed")
        self.assertNotIn("plugin_a.plugin", sys.modules)


class InstallAndStateTests(CatalogTestCase):
    def test_install_ends_disabled_and_records_digest(self):
        catalog = self.catalog()
        wheel = self.make_wheel()
        record = catalog.install_wheel(wheel)
        self.assertEqual(record.plugin_id, "plugin-a")
        self.assertEqual(record.version, "1.0.0")
        self.assertEqual(
            record.sha256, hashlib.sha256(wheel.read_bytes()).hexdigest())
        self.assertEqual(record.size, wheel.stat().st_size)
        self.assertTrue(record.manifest_sha256)
        entry = catalog.get("plugin-a")
        self.assertEqual(entry.status, "disabled")
        self.assertEqual(entry.active_version, "1.0.0")
        payload_file = record.artifact_path / "payload" / "plugin_a" / "plugin.py"
        self.assertTrue(payload_file.is_file())
        self.assertEqual(stat.S_IMODE(payload_file.stat().st_mode), 0o444)
        self.assertTrue((record.artifact_path / "artifact.whl").is_file())
        self.assertTrue(catalog.state_dir("plugin-a").is_dir())
        journal = (self.root / "journal.jsonl").read_text().splitlines()
        phases = [json.loads(line)["phase"] for line in journal]
        self.assertEqual(phases, ["begin", "staged", "verified", "published",
                                  "committed"])
        self.assert_no_execution()

    def test_prepare_enable_disable_cycle_and_illegal_transitions(self):
        catalog = self.catalog()
        catalog.install_wheel(self.make_wheel())
        self.assert_code("invalid_state", catalog.disable, "plugin-a")
        entry = catalog.prepare_enable("plugin-a")
        self.assertEqual(entry.status, "enabled")
        self.assertEqual(entry.known_good[0][0], "1.0.0")
        self.assert_code("invalid_state", catalog.prepare_enable, "plugin-a")
        self.assert_code("invalid_state", catalog.uninstall, "plugin-a")
        self.assert_code("invalid_state", catalog.purge_state, "plugin-a")
        self.assert_code("invalid_state", catalog.rollback, "plugin-a")
        self.assertEqual(catalog.disable("plugin-a").status, "disabled")
        self.assert_code("not_found", catalog.disable, "nope")
        self.assert_code("not_found", catalog.prepare_enable, "nope")
        self.assert_no_execution()

    def test_mark_enabled_alias_is_same_contract_check(self):
        catalog = self.catalog()
        catalog.install_wheel(self.make_wheel())
        self.assertEqual(catalog.mark_enabled("plugin-a").status, "enabled")
        self.assert_no_execution()

    def test_uninstall_retains_state_then_purge(self):
        catalog = self.catalog()
        catalog.install_wheel(self.make_wheel())
        state_file = catalog.state_dir("plugin-a") / "data.txt"
        state_file.write_text("keep me")
        catalog.uninstall("plugin-a")
        self.assertIsNone(catalog.get("plugin-a"))
        self.assertEqual(state_file.read_text(), "keep me")
        self.assertFalse((self.root / "artifacts" / "plugin-a").exists())
        catalog.purge_state("plugin-a")
        self.assertFalse(catalog.state_dir("plugin-a").exists())
        catalog.purge_state("plugin-a")  # idempotent
        self.assert_code("not_found", catalog.uninstall, "plugin-a")

    def test_same_version_immutable_and_idempotent_reinstall(self):
        catalog = self.catalog()
        wheel = self.make_wheel()
        first = catalog.install_wheel(wheel)
        again = catalog.install_wheel(wheel)
        self.assertEqual(first.sha256, again.sha256)
        different = self.make_wheel(module_body="def build():\n    pass\n")
        self.assert_code("source_conflict", catalog.install_wheel, different)
        self.assertEqual(catalog.get("plugin-a").status, "disabled")

    def test_expected_sha256_pin(self):
        catalog = self.catalog()
        wheel = self.make_wheel()
        self.assert_code("digest_mismatch", catalog.install_wheel, wheel,
                         expected_sha256="0" * 64)
        self.assertIsNone(catalog.get("plugin-a"))
        digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
        catalog.install_wheel(wheel, expected_sha256=digest)

    def test_upgrade_and_rollback_to_last_known_good(self):
        catalog = self.catalog()
        catalog.install_wheel(self.make_wheel(version="1.0.0"))
        self.assert_code("no_rollback_target", catalog.rollback, "plugin-a")
        catalog.prepare_enable("plugin-a")
        # New version while enabled is refused.
        self.assert_code("invalid_state", catalog.install_wheel,
                         self.make_wheel(version="2.0.0"))
        catalog.disable("plugin-a")
        record = catalog.install_wheel(self.make_wheel(version="2.0.0"))
        self.assertEqual(record.version, "2.0.0")
        entry = catalog.get("plugin-a")
        self.assertEqual((entry.status, entry.active_version),
                         ("disabled", "2.0.0"))
        self.assertEqual(len(entry.versions), 2)
        catalog.prepare_enable("plugin-a")
        catalog.disable("plugin-a")
        entry = catalog.rollback("plugin-a")
        self.assertEqual((entry.status, entry.active_version),
                         ("disabled", "1.0.0"))
        catalog.prepare_enable("plugin-a")  # rolled-back version still works
        self.assert_no_execution()

    def test_quarantine_blocks_enable_but_allows_uninstall_and_rollback(self):
        catalog = self.catalog()
        catalog.install_wheel(self.make_wheel(version="1.0.0"))
        catalog.prepare_enable("plugin-a")
        catalog.disable("plugin-a")
        catalog.install_wheel(self.make_wheel(version="2.0.0"))
        entry = catalog.quarantine("plugin-a", "manual_hold")
        self.assertEqual(entry.quarantine_reason, "manual_hold")
        self.assert_code("invalid_state", catalog.prepare_enable, "plugin-a")
        self.assert_code("invalid_state", catalog.quarantine, "plugin-a")
        entry = catalog.rollback("plugin-a")
        self.assertEqual((entry.status, entry.active_version),
                         ("disabled", "1.0.0"))


class DependencyTests(CatalogTestCase):
    def install_pair(self, catalog):
        catalog.install_wheel(self.make_wheel("plugin-dep", "1.0.0"))
        catalog.install_wheel(self.make_wheel(
            "plugin-a", "1.0.0", deps=[("plugin-dep", ">=1.0.0,<2.0.0")]))

    def test_required_dependency_must_be_enabled_first(self):
        catalog = self.catalog()
        self.install_pair(catalog)
        self.assert_code("dependency_not_enabled",
                         catalog.prepare_enable, "plugin-a")
        catalog.prepare_enable("plugin-dep")
        catalog.prepare_enable("plugin-a")
        self.assert_code("dependency_in_use", catalog.disable, "plugin-dep")
        catalog.disable("plugin-a")
        catalog.disable("plugin-dep")

    def test_missing_and_version_mismatch_dependencies(self):
        catalog = self.catalog()
        catalog.install_wheel(self.make_wheel(
            "plugin-a", "1.0.0", deps=[("plugin-dep", ">=1.0.0")]))
        self.assert_code("dependency_missing", catalog.prepare_enable, "plugin-a")
        catalog.install_wheel(self.make_wheel("plugin-dep", "0.5.0"))
        catalog.prepare_enable("plugin-dep")
        self.assert_code("dependency_version_mismatch",
                         catalog.prepare_enable, "plugin-a")

    def test_uninstall_refused_with_enabled_required_dependent(self):
        catalog = self.catalog()
        self.install_pair(catalog)
        catalog.prepare_enable("plugin-dep")
        catalog.prepare_enable("plugin-a")
        catalog.quarantine("plugin-dep")  # safety action allowed
        self.assert_code("dependency_in_use", catalog.uninstall, "plugin-dep")
        catalog.disable("plugin-a")
        catalog.uninstall("plugin-dep")

    def test_required_capability_and_api_mismatch_refused(self):
        catalog = self.catalog()
        catalog.install_wheel(self.make_wheel(
            manifest=manifest_doc(capabilities={
                "requested": ["network.egress"], "required": ["network.egress"]})))
        self.assert_code("capability_unavailable",
                         catalog.prepare_enable, "plugin-a")
        self.assertEqual(catalog.get("plugin-a").status, "disabled")
        catalog.install_wheel(self.make_wheel(
            "plugin-b", manifest=manifest_doc(
                "plugin-b",
                observer_api={"major": 2, "min_minor": 0, "max_minor": 0})))
        self.assert_code("api_mismatch", catalog.prepare_enable, "plugin-b")


class WheelRejectionTests(CatalogTestCase):
    def assert_rejected(self, code, wheel, **catalog_kwargs):
        catalog = self.catalog(**catalog_kwargs)
        self.assert_code(code, catalog.install_wheel, wheel)
        self.assertEqual(catalog.list_plugins(), ())
        staging = self.root / "staging"
        self.assertEqual(list(staging.iterdir()), [])
        self.assert_no_execution()

    def test_sdist_and_symlink_wheel_and_symlink_root(self):
        catalog = self.catalog()
        sdist = self.base / "plugin-a-1.0.0.tar.gz"
        sdist.write_bytes(b"not a wheel")
        self.assert_code("unsupported_artifact", catalog.install_wheel, sdist)
        wheel = self.make_wheel()
        link = self.base / "link.whl"
        link.symlink_to(wheel)
        self.assert_code("symlink_rejected", catalog.install_wheel, link)
        real_root = self.base / "real-root"
        real_root.mkdir()
        link_root = self.base / "link-root"
        link_root.symlink_to(real_root, target_is_directory=True)
        self.assert_code("symlink_rejected", PluginCatalog, link_root)

    def test_traversal_absolute_backslash_entries(self):
        for name, code in (("../evil.py", "path_traversal"),
                           ("plugin_a/../../evil.py", "path_traversal"),
                           ("/abs.py", "path_traversal"),
                           ("plugin_a\\evil.py", "unsafe_entry"),
                           ("./plugin_a/plugin.py", "path_traversal"),
                           ("a//b.py", "path_traversal")):
            with self.subTest(name=name):
                wheel = self.make_wheel(extra_entries=[(name, "x")])
                self.assert_rejected(code, wheel)

    def test_pth_duplicate_and_symlink_entries(self):
        self.assert_rejected(
            "pth_rejected",
            self.make_wheel(extra_entries=[("evil.pth", "import os\n")]))
        self.assert_rejected(
            "duplicate_entry",
            self.make_wheel(extra_entries=[("plugin_a/plugin.py", "x")]))
        info = zipfile.ZipInfo("plugin_a/link.py")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.assert_rejected(
            "unsafe_entry",
            self.make_wheel(extra_entries=[(info, "/etc/passwd")]))
        fifo = zipfile.ZipInfo("plugin_a/fifo")
        fifo.create_system = 3
        fifo.external_attr = (stat.S_IFIFO | 0o644) << 16
        self.assert_rejected(
            "unsafe_entry", self.make_wheel(extra_entries=[(fifo, "")]))

    def test_zip_bomb_and_entry_count_caps(self):
        big = self.make_wheel(extra_entries=[("plugin_a/big.bin", "0" * 100_000)])
        self.assert_rejected(
            "artifact_too_large", big,
            limits=CatalogLimits(max_unpacked_bytes=10_000,
                                 max_file_bytes=10_000))
        many = self.make_wheel(extra_entries=[
            (f"plugin_a/f{i}.txt", "x") for i in range(20)])
        self.assert_rejected(
            "too_many_entries", many, limits=CatalogLimits(max_entries=10))
        with self.assertRaises(CatalogError):
            CatalogLimits(max_unpacked_bytes=0)

    def test_manifest_missing_invalid_and_entrypoint_missing(self):
        self.assert_rejected(
            "manifest_missing", self.make_wheel(omit={"forgemind-plugin.json"}))
        bad = manifest_doc()
        bad["kind"] = "tool"
        self.assert_rejected("manifest_invalid", self.make_wheel(manifest=bad))
        self.assert_rejected(
            "entrypoint_missing",
            self.make_wheel(omit={"plugin_a/plugin.py"}))
        self.assert_rejected(
            "invalid_wheel",
            self.make_wheel(omit={"plugin_a-1.0.0.dist-info/WHEEL"}))
        not_zip = self.base / "notzip.whl"
        not_zip.write_bytes(b"PK not really a zip")
        self.assert_rejected("invalid_wheel", not_zip)


class RecoveryAndLockTests(CatalogTestCase):
    def test_residual_staging_and_uncommitted_artifact_recovered(self):
        catalog = self.catalog()
        catalog.install_wheel(self.make_wheel())
        # Simulate a crash: residual staging, a published-but-uncommitted
        # artifact dir, a metadata temp, and an incomplete journal op.
        junk = self.root / "staging" / "deadbeef"
        junk.mkdir()
        (junk / "partial.py").write_text("x")
        ghost = self.root / "artifacts" / "plugin-a" / "9.9.9-0123456789abcdef"
        ghost.mkdir(parents=True)
        (ghost / "artifact.whl").write_bytes(b"ghost")
        (self.root / "catalog.json.tmp-deadbeef").write_text("{}")
        with open(self.root / "journal.jsonl", "a") as handle:
            handle.write(json.dumps({
                "seq": 999, "op_id": "crashed-op", "op": "install",
                "phase": "published", "plugin_id": "plugin-a",
                "version": "9.9.9"}) + "\n")
        reopened = self.catalog()
        entry = reopened.get("plugin-a")
        # Complete old generation only; residual never became an enablement.
        self.assertEqual((entry.status, entry.active_version),
                         ("disabled", "1.0.0"))
        self.assertEqual(list((self.root / "staging").iterdir()), [])
        self.assertFalse(ghost.exists())
        self.assertFalse((self.root / "catalog.json.tmp-deadbeef").exists())
        phases = [json.loads(line)["phase"] for line in
                  (self.root / "journal.jsonl").read_text().splitlines()]
        self.assertEqual(phases[-1], "recovered")
        report = reopened.recover()
        self.assertEqual(report["incomplete_ops"], 0)

    def test_torn_journal_tail_truncated_corrupt_middle_fails(self):
        catalog = self.catalog()
        catalog.install_wheel(self.make_wheel())
        with open(self.root / "journal.jsonl", "ab") as handle:
            handle.write(b'{"seq": 1000, "op_id": "torn", "pha')
        reopened = self.catalog()  # torn tail is truncated, catalog usable
        self.assertEqual(reopened.get("plugin-a").status, "disabled")
        lines = (self.root / "journal.jsonl").read_bytes().splitlines()
        lines.insert(1, b"not json")
        (self.root / "journal.jsonl").write_bytes(b"\n".join(lines) + b"\n")
        self.assert_code("catalog_corrupt", self.catalog)

    def test_missing_referenced_artifact_quarantines_on_recovery(self):
        catalog = self.catalog()
        record = catalog.install_wheel(self.make_wheel())
        os.chmod(record.artifact_path, 0o700)
        for path in sorted(record.artifact_path.rglob("*"), reverse=True):
            os.chmod(path, 0o700 if path.is_dir() else 0o600)
        import shutil
        shutil.rmtree(record.artifact_path)
        reopened = self.catalog()
        entry = reopened.get("plugin-a")
        self.assertEqual(entry.status, "quarantined")
        self.assertEqual(entry.quarantine_reason, "artifact_missing")

    def test_writer_lock_conflict(self):
        catalog = self.catalog()
        catalog.install_wheel(self.make_wheel())
        with catalog.writer_lock():
            self.assert_code("lock_conflict", PluginCatalog, self.root)
            other = object.__new__(PluginCatalog)
            # A second instance's mutating op also conflicts via flock.
            import copy
            other = copy.copy(catalog)
            other._lock_state = type(catalog._lock_state)()
            self.assert_code("lock_conflict", other.disable, "plugin-a")
        # Lock released: operations work again.
        catalog.prepare_enable("plugin-a")

    def test_corrupt_or_symlinked_metadata_fails_closed(self):
        catalog = self.catalog()
        catalog.install_wheel(self.make_wheel())
        (self.root / "catalog.json").write_text("{broken")
        self.assert_code("catalog_corrupt", self.catalog)
        (self.root / "catalog.json").unlink()
        (self.root / "catalog.json").symlink_to(self.base / "elsewhere.json")
        self.assert_code("symlink_rejected", self.catalog)


class DigestChangeTests(CatalogTestCase):
    def test_payload_tamper_quarantines_and_blocks_enable(self):
        catalog = self.catalog()
        record = catalog.install_wheel(self.make_wheel())
        target = record.artifact_path / "payload" / "plugin_a" / "plugin.py"
        os.chmod(target, 0o600)
        target.write_text("tampered")
        self.assert_code("digest_mismatch", catalog.prepare_enable, "plugin-a")
        entry = catalog.get("plugin-a")
        self.assertEqual(entry.status, "quarantined")
        self.assertEqual(entry.quarantine_reason, "digest_mismatch")
        self.assert_no_execution()
        catalog.uninstall("plugin-a")  # quarantined can be removed

    def test_post_enable_tamper_detected_by_verify(self):
        # get/list are metadata snapshots and do not re-hash; verify() is
        # the detection path, and a future runner must re-verify before
        # executing anything (read-only sealing is not immutability).
        catalog = self.catalog()
        record = catalog.install_wheel(self.make_wheel())
        catalog.prepare_enable("plugin-a")
        target = record.artifact_path / "payload" / "plugin_a" / "plugin.py"
        os.chmod(target, 0o600)
        target.write_text("tampered after enable")
        self.assertEqual(catalog.get("plugin-a").status, "enabled")
        self.assert_code("digest_mismatch", catalog.verify, "plugin-a")
        self.assertEqual(catalog.get("plugin-a").status, "quarantined")

    def test_wheel_and_extra_file_tamper_detected_by_verify(self):
        catalog = self.catalog()
        record = catalog.install_wheel(self.make_wheel())
        extra = record.artifact_path / "payload" / "plugin_a" / "extra.py"
        os.chmod(extra.parent, 0o700)
        extra.write_text("extra")
        self.assert_code("digest_mismatch", catalog.verify, "plugin-a")
        self.assertEqual(catalog.get("plugin-a").status, "quarantined")

        other_root = self.base / "catalog2"
        catalog2 = PluginCatalog(other_root)
        record2 = catalog2.install_wheel(self.make_wheel("plugin-b"))
        wheel = record2.artifact_path / "artifact.whl"
        os.chmod(wheel, 0o600)
        with open(wheel, "ab") as handle:
            handle.write(b"x")
        self.assert_code("digest_mismatch", catalog2.verify, "plugin-b")


if __name__ == "__main__":
    unittest.main()
