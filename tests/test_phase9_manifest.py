"""Phase 9-A contract layer: manifest, SemVer, API negotiation, resolver."""

import copy
import json
import sys
import unittest

from forgemind.plugin_manifest import (
    ApiRange,
    ManifestError,
    ResolutionError,
    ResolutionLimits,
    RootRequirement,
    SemVer,
    VersionRange,
    loads_strict_json,
    negotiate_api,
    parse_manifest,
    resolve_plugins,
    validate_manifest,
)


def base_doc(**overrides):
    doc = {
        "schema_version": 1,
        "plugin_id": "terminal-counter",
        "version": "1.0.0",
        "kind": "observer",
        "entrypoint": "terminal_counter.plugin:build",
        "observer_api": {"major": 1, "min_minor": 0, "max_minor": 0},
        "forgemind_requires": ">=0.2.0,<1.0.0",
        "python_requires": ">=3.10",
        "event_types": ["task.completed", "task.failed", "task.cancelled"],
        "capabilities": {"requested": [], "required": []},
        "isolation": {"minimum": "container", "supported": ["container", "microvm"]},
        "resources": {
            "memory_mib": 256, "cpu_seconds": 2, "wall_seconds": 5,
            "pids": 16, "disk_mib": 64, "output_bytes": 65536,
        },
        "license": "Apache-2.0",
        "description": "Counts terminal task transitions",
    }
    doc.update(overrides)
    return doc


def make(plugin_id="plugin-a", version="1.0.0", deps=(), **overrides):
    doc = base_doc(
        plugin_id=plugin_id,
        version=version,
        entrypoint=f"{plugin_id.replace('-', '_')}.plugin:build",
        dependencies=[
            {"plugin_id": dep_id, "version_range": rng, **extra}
            for dep_id, rng, *rest in deps
            for extra in [rest[0] if rest else {}]
        ],
    )
    doc.update(overrides)
    return validate_manifest(doc)


class StrictJsonTests(unittest.TestCase):
    def test_valid_bytes_and_str(self):
        text = json.dumps(base_doc())
        self.assertEqual(parse_manifest(text).plugin_id, "terminal-counter")
        self.assertEqual(parse_manifest(text.encode()).version, SemVer.parse("1.0.0"))

    def test_size_limit(self):
        doc = base_doc(description="x" * 70000)
        with self.assertRaises(ManifestError) as ctx:
            parse_manifest(json.dumps(doc))
        self.assertEqual(ctx.exception.code, "manifest_too_large")

    def test_duplicate_keys_rejected_at_any_depth(self):
        with self.assertRaises(ManifestError) as ctx:
            loads_strict_json('{"a": 1, "a": 2}')
        self.assertEqual(ctx.exception.code, "duplicate_key")
        with self.assertRaises(ManifestError):
            loads_strict_json('{"a": {"b": 1, "b": 2}}')

    def test_nan_and_infinity_rejected(self):
        for text in ('{"a": NaN}', '{"a": Infinity}', '{"a": -Infinity}'):
            with self.assertRaises(ManifestError, msg=text):
                loads_strict_json(text)

    def test_depth_limit_and_brackets_in_strings(self):
        deep = "[" * 17 + "]" * 17
        with self.assertRaises(ManifestError):
            loads_strict_json(deep)
        ok = '{"a": "' + "{" * 40 + '"}'
        self.assertEqual(loads_strict_json(ok), {"a": "{" * 40})

    def test_bom_invalid_utf8_surrogate_trailing(self):
        for data in (b"\xef\xbb\xbf{}", b'{"a": "\xff"}', '{"a": "\\ud800"}',
                     '{"a": 1} extra', ""):
            with self.assertRaises(ManifestError, msg=repr(data)):
                loads_strict_json(data)

    def test_number_literal_limits(self):
        for text in ('{"a": -0}', '{"a": 12345678901234567890}',
                     '{"a": 1e999}', '{"a": 1e-999}'):
            with self.assertRaises(ManifestError, msg=text):
                loads_strict_json(text)
        self.assertEqual(loads_strict_json('{"a": -0.0}'), {"a": 0.0})

    def test_node_limit(self):
        with self.assertRaises(ManifestError):
            loads_strict_json(json.dumps({"a": list(range(5000))}))

    def test_top_level_must_be_object(self):
        with self.assertRaises(ManifestError):
            parse_manifest("[1, 2]")


class ManifestSchemaTests(unittest.TestCase):
    def assert_invalid(self, doc, fragment=""):
        with self.assertRaises(ManifestError) as ctx:
            validate_manifest(doc)
        if fragment:
            self.assertIn(fragment, str(ctx.exception))

    def test_design_example_shape_and_round_trip(self):
        manifest = validate_manifest(base_doc(
            dependencies=[], python_dependencies=[], state_schema_version=0,
            homepage="https://example.com/plugin",
            repository="https://example.com/repo.git",
        ))
        self.assertEqual(validate_manifest(manifest.to_dict()), manifest)
        self.assertEqual(len(manifest.manifest_sha256), 64)

    def test_missing_and_unknown_fields(self):
        for field in list(base_doc()):
            doc = base_doc()
            del doc[field]
            with self.subTest(missing=field):
                self.assert_invalid(doc, field)
        self.assert_invalid(base_doc(surprise=True), "unknown")
        self.assert_invalid(base_doc(observer_api={
            "major": 1, "min_minor": 0, "max_minor": 0, "extra": 1}))

    def test_wrong_types_and_bool_is_not_int(self):
        self.assert_invalid(base_doc(schema_version=True))
        self.assert_invalid(base_doc(schema_version=2))
        self.assert_invalid(base_doc(schema_version="1"))
        self.assert_invalid(base_doc(event_types="task.completed"))
        self.assert_invalid(base_doc(resources={
            **base_doc()["resources"], "pids": True}))
        self.assert_invalid(base_doc(resources={
            **base_doc()["resources"], "pids": 1.5}))
        self.assert_invalid(base_doc(state_schema_version=False))
        self.assert_invalid("not a dict")

    def test_plugin_id_rules(self):
        for bad in ("", "-lead", ".lead", "has space", "slash/id", "x" * 129,
                    "ünïcode", "a/b"):
            with self.subTest(bad=bad):
                self.assert_invalid(base_doc(plugin_id=bad), "plugin_id")
        self.assertEqual(
            validate_manifest(base_doc(plugin_id="A.b_c-9")).plugin_id, "A.b_c-9")

    def test_kind_and_entrypoint(self):
        self.assert_invalid(base_doc(kind="tool"), "kind")
        for bad in ("module", "module:", ":factory", "a/b:build", "a..b:build",
                    "1mod:build", "mod:1build", "mod:build.attr", "class:build",
                    "mod:class", "forgemind.plugins:build", "mod:build:extra",
                    ".mod:build", "mod :build"):
            with self.subTest(bad=bad):
                self.assert_invalid(base_doc(entrypoint=bad), "entrypoint")

    def test_observer_api(self):
        self.assert_invalid(base_doc(observer_api={
            "major": 1, "min_minor": 2, "max_minor": 1}))
        self.assert_invalid(base_doc(observer_api={
            "major": 0, "min_minor": 0, "max_minor": 0}))
        self.assert_invalid(base_doc(observer_api={
            "major": True, "min_minor": 0, "max_minor": 0}))
        self.assert_invalid(base_doc(observer_api={"major": 1, "min_minor": 0}))

    def test_event_types(self):
        self.assert_invalid(base_doc(event_types=[]))
        self.assert_invalid(base_doc(
            event_types=["task.completed", "task.completed"]))
        self.assert_invalid(base_doc(event_types=["task.*"]))
        self.assert_invalid(base_doc(event_types=["task.created"]))
        self.assert_invalid(base_doc(event_types=["custom.topic"]))

    def test_capabilities(self):
        ok = validate_manifest(base_doc(capabilities={
            "requested": ["state.read", "network.egress"],
            "required": ["state.read"]}))
        self.assertEqual(ok.capabilities.required, ("state.read",))
        self.assert_invalid(base_doc(capabilities={
            "requested": [], "required": ["state.read"]}), "subset")
        self.assert_invalid(base_doc(capabilities={
            "requested": ["root.shell"], "required": []}))
        self.assert_invalid(base_doc(capabilities={
            "requested": ["state.read", "state.read"], "required": []}))

    def test_isolation(self):
        self.assert_invalid(base_doc(isolation={
            "minimum": "container", "supported": ["subprocess"]}))
        self.assert_invalid(base_doc(isolation={
            "minimum": "vm", "supported": ["vm"]}))
        self.assert_invalid(base_doc(isolation={
            "minimum": "container", "supported": []}))
        self.assert_invalid(base_doc(isolation={
            "minimum": "container", "supported": ["container", "container"]}))

    def test_resources_positive_and_capped(self):
        for field, bad in (("memory_mib", 0), ("cpu_seconds", -1),
                           ("wall_seconds", 3601), ("pids", 1025),
                           ("disk_mib", 16385), ("output_bytes", 16 * 1024 * 1024 + 1),
                           ("memory_mib", 8193)):
            with self.subTest(field=field, bad=bad):
                self.assert_invalid(base_doc(resources={
                    **base_doc()["resources"], field: bad}), field)
        doc = base_doc()
        del doc["resources"]["pids"]
        self.assert_invalid(doc, "pids")

    def test_description_byte_limit(self):
        self.assertEqual(
            validate_manifest(base_doc(description="界" * 170 + "ab")).description,
            "界" * 170 + "ab")  # exactly 512 UTF-8 bytes
        self.assert_invalid(base_doc(description="界" * 171), "description")
        self.assert_invalid(base_doc(description="   "))
        self.assert_invalid(base_doc(description="bad\x01text"))

    def test_license(self):
        for good in ("MIT", "Apache-2.0", "MIT OR Apache-2.0",
                     "(MIT AND Apache-2.0)", "GPL-2.0-only WITH Classpath-exception-2.0",
                     "LicenseRef-Proprietary", "BSD-3-Clause+"):
            with self.subTest(good=good):
                validate_manifest(base_doc(license=good))
        for bad in ("", "MIT OR", "OR MIT", "MIT and Apache-2.0", "MIT/Apache",
                    "LicenseRef-", "LicenseRef", "(MIT", "MIT)", "MIT Apache-2.0"):
            with self.subTest(bad=bad):
                self.assert_invalid(base_doc(license=bad), "license")

    def test_homepage_repository_https_only(self):
        validate_manifest(base_doc(homepage="https://example.com:8443/x?y=1"))
        validate_manifest(base_doc(homepage="https://[2001:db8::1]/x"))
        for bad in ("http://example.com", "https://user:pw@example.com",
                    "https:///path", "https://exa mple.com", "ftp://example.com",
                    "HTTPS://example.com", "https://%75ser@example.com",
                    "https://example.com:99999", "example.com"):
            with self.subTest(bad=bad):
                self.assert_invalid(base_doc(homepage=bad), "homepage")
                self.assert_invalid(base_doc(repository=bad), "repository")

    def test_dependencies_and_python_dependencies(self):
        manifest = validate_manifest(base_doc(
            dependencies=[{"plugin_id": "dep", "version_range": ">=1.0.0,<2.0.0",
                           "optional": True}],
            python_dependencies=[{"name": "Requests", "version_range": ">=2.0"}],
        ))
        self.assertTrue(manifest.dependencies[0].optional)
        self.assert_invalid(base_doc(dependencies=[
            {"plugin_id": "dep", "version_range": "1.0.0"},
            {"plugin_id": "dep", "version_range": "2.0.0"}]), "duplicate")
        self.assert_invalid(base_doc(dependencies=[
            {"plugin_id": "dep", "version_range": "^1.0.0"}]))
        self.assert_invalid(base_doc(dependencies=[
            {"plugin_id": "dep", "version_range": "1.0.0", "optional": "yes"}]))
        self.assert_invalid(base_doc(python_dependencies=[
            {"name": "foo_bar", "version_range": ">=1"},
            {"name": "foo-bar", "version_range": ">=2"}]), "duplicate")

    def test_config_schema_and_extensions(self):
        manifest = validate_manifest(base_doc(
            config_schema={
                "mode": {"type": "enum", "enum": ["a", "b"], "default": "a"},
                "retries": {"type": "number", "default": 3},
                "label": {"type": "string"},
            },
            extensions={"vendor.meta": {"tier": 1}},
        ))
        self.assertEqual(validate_manifest(manifest.to_dict()), manifest)
        self.assert_invalid(base_doc(config_schema={
            "x": {"type": "string", "$ref": "https://evil.example/schema"}}))
        self.assert_invalid(base_doc(config_schema={
            "api_token": {"type": "string", "default": "hunter2"}}))
        self.assert_invalid(base_doc(config_schema={
            "mode": {"type": "enum", "enum": ["a"], "default": "b"}}))
        self.assert_invalid(base_doc(config_schema={
            "x": {"type": "object"}}))
        self.assert_invalid(base_doc(extensions={"nonamespaced": 1}))
        self.assert_invalid(base_doc(extensions={"vendor.x": float("nan")}))
        self.assert_invalid(base_doc(extensions={"vendor.x": "\ud800"}))
        self.assert_invalid({1: 2})
        self.assert_invalid(base_doc(config_schema={1: {"type": "string"}}))

    def test_requirement_strings_are_bounded(self):
        self.assert_invalid(base_doc(forgemind_requires=">=0.2; python_version<'3'"))
        self.assert_invalid(base_doc(python_requires="https://example.com/pkg.whl"))
        self.assert_invalid(base_doc(python_requires=""))


class SemVerTests(unittest.TestCase):
    def test_spec_ordering_chain(self):
        chain = ["1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-alpha.beta", "1.0.0-beta",
                 "1.0.0-beta.2", "1.0.0-beta.11", "1.0.0-rc.1", "1.0.0"]
        versions = [SemVer.parse(text) for text in chain]
        self.assertEqual(sorted(reversed(versions)), versions)
        for lower, higher in zip(versions, versions[1:]):
            self.assertLess(lower, higher)
            self.assertGreater(higher, lower)

    def test_build_metadata_ignored_for_precedence(self):
        a, b = SemVer.parse("1.0.0+build.1"), SemVer.parse("1.0.0+build.2")
        self.assertEqual(a, b)
        self.assertEqual(hash(a), hash(b))
        self.assertNotEqual(str(a), str(b))
        self.assertEqual(SemVer.parse("1.0.0+001").build, ("001",))

    def test_invalid_versions(self):
        for bad in ("01.0.0", "1.01.0", "1.0.01", "1.0", "1", "v1.0.0",
                    "1.0.0-01", "1.0.0-", "1.0.0+", "1.0.0-alpha..1",
                    "1.0.0-alpha_1", "1.0.0 ", " 1.0.0", "", "1.0.0.0"):
            with self.subTest(bad=bad):
                with self.assertRaises(ManifestError):
                    SemVer.parse(bad)

    def test_direct_construction_validated(self):
        with self.assertRaises(ManifestError):
            SemVer(1, 0, 0, ("01",))
        with self.assertRaises(ManifestError):
            SemVer(-1, 0, 0)


class VersionRangeTests(unittest.TestCase):
    def test_exact_and_comparators(self):
        self.assertTrue(VersionRange.parse("1.2.3").matches("1.2.3"))
        self.assertFalse(VersionRange.parse("1.2.3").matches("1.2.4"))
        rng = VersionRange.parse(">=1.0.0,<2.0.0")
        self.assertTrue(rng.matches("1.0.0"))
        self.assertTrue(rng.matches("1.999.0"))
        self.assertFalse(rng.matches("0.9.9"))
        self.assertFalse(rng.matches("2.0.0"))
        self.assertTrue(VersionRange.parse(">1.0.0,<=2.0.0").matches("2.0.0"))
        self.assertFalse(VersionRange.parse(">1.0.0").matches("1.0.0"))
        self.assertEqual(str(VersionRange.parse(" >= 1.0.0 , < 2.0.0 ")),
                         ">=1.0.0,<2.0.0")

    def test_rejected_syntax(self):
        for bad in ("^1.0.0", "~1.0.0", "*", "1.*", "!=1.0.0", ">=1.0.0||<0.5.0",
                    "", ">=1.0.0,", ",<2.0.0", "1.0.0,<2.0.0", ">=1.0.0,>=1.0.0",
                    "=1.0.0", ">=1.0", "latest"):
            with self.subTest(bad=bad):
                with self.assertRaises(ManifestError):
                    VersionRange.parse(bad)

    def test_prerelease_excluded_unless_exactly_pinned(self):
        self.assertFalse(VersionRange.parse(">=1.0.0").matches("2.0.0-rc.1"))
        self.assertFalse(
            VersionRange.parse(">=2.0.0-alpha,<2.0.0").matches("2.0.0-rc.1"))
        self.assertTrue(VersionRange.parse("2.0.0-rc.1").matches("2.0.0-rc.1"))
        self.assertTrue(VersionRange.parse("==2.0.0-rc.1").matches("2.0.0-rc.1"))
        self.assertFalse(VersionRange.parse("2.0.0-rc.1").matches("2.0.0-rc.2"))

    def test_exact_pin_build_rules(self):
        self.assertTrue(VersionRange.parse("1.0.0").matches("1.0.0+any.build"))
        self.assertTrue(VersionRange.parse("1.0.0+b1").matches("1.0.0+b1"))
        self.assertFalse(VersionRange.parse("1.0.0+b1").matches("1.0.0+b2"))
        self.assertFalse(VersionRange.parse("1.0.0+b1").matches("1.0.0"))


class ApiNegotiationTests(unittest.TestCase):
    def test_highest_intersecting_minor(self):
        self.assertEqual(
            negotiate_api(ApiRange(2, 0, 5), ApiRange(2, 3, 4)).minor, 4)
        self.assertEqual(
            negotiate_api(ApiRange(1, 0, 0), ApiRange(1, 0, 0)).minor, 0)

    def test_major_mismatch_and_empty_intersection(self):
        with self.assertRaises(ManifestError) as ctx:
            negotiate_api(ApiRange(2, 0, 0), ApiRange(1, 0, 0))
        self.assertEqual(ctx.exception.code, "api_mismatch")
        with self.assertRaises(ManifestError):
            negotiate_api(ApiRange(1, 5, 6), ApiRange(1, 0, 2))

    def test_invalid_ranges(self):
        for args in ((0, 0, 0), (1, 3, 2), (1, -1, 0), (True, 0, 0)):
            with self.subTest(args=args):
                with self.assertRaises(ManifestError):
                    ApiRange(*args)


class ResolverTests(unittest.TestCase):
    def test_highest_feasible_version_and_topo_order(self):
        candidates = [
            make("app", "1.0.0", deps=[("lib", ">=1.0.0,<3.0.0")]),
            make("lib", "1.0.0"), make("lib", "2.5.0"), make("lib", "3.0.0"),
            make("lib", "2.9.0-rc.1"),
        ]
        result = resolve_plugins(candidates, ["app"])
        self.assertEqual(str(result.selected("lib").manifest.version), "2.5.0")
        self.assertEqual(result.order, ("lib", "app"))
        self.assertEqual(result.selected("app").dependencies, ("lib",))
        self.assertEqual(result.selected("app").negotiated_api.minor, 0)

    def test_prerelease_only_when_exactly_pinned(self):
        candidates = [make("lib", "1.0.0"), make("lib", "2.0.0-rc.1")]
        result = resolve_plugins(candidates, ["lib"])
        self.assertEqual(str(result.selected("lib").manifest.version), "1.0.0")
        pinned = resolve_plugins(
            candidates, [RootRequirement("lib", "2.0.0-rc.1")])
        self.assertEqual(str(pinned.selected("lib").manifest.version), "2.0.0-rc.1")

    def test_exact_pin_lets_other_ranges_check_prerelease(self):
        candidates = [
            make("app", "1.0.0", deps=[("lib", ">=1.0.0")]),
            make("lib", "1.0.0"), make("lib", "2.0.0-rc.1"),
        ]
        result = resolve_plugins(
            candidates, ["app", RootRequirement("lib", "2.0.0-rc.1")])
        self.assertEqual(str(result.selected("lib").manifest.version), "2.0.0-rc.1")

    def test_backtracking_past_unsatisfiable_highest(self):
        candidates = [
            make("app", "2.0.0", deps=[("ghost", ">=1.0.0")]),
            make("app", "1.0.0", deps=[("lib", ">=1.0.0")]),
            make("lib", "1.0.0"),
        ]
        result = resolve_plugins(candidates, ["app"])
        self.assertEqual(str(result.selected("app").manifest.version), "1.0.0")
        self.assertEqual(result.order, ("lib", "app"))

    def test_backtracking_on_version_conflict(self):
        candidates = [
            make("app", "1.0.0", deps=[("lib", "<2.0.0")]),
            make("other", "1.0.0", deps=[("lib", ">=1.0.0")]),
            make("lib", "2.0.0"), make("lib", "1.5.0"),
        ]
        result = resolve_plugins(candidates, ["app", "other"])
        self.assertEqual(str(result.selected("lib").manifest.version), "1.5.0")

    def test_missing_dependency_reports_chain(self):
        candidates = [make("app", "1.0.0", deps=[("mid", ">=1.0.0")]),
                      make("mid", "1.0.0", deps=[("ghost", ">=1.0.0")])]
        with self.assertRaises(ResolutionError) as ctx:
            resolve_plugins(candidates, ["app"])
        self.assertEqual(ctx.exception.code, "missing_dependency")
        self.assertEqual(ctx.exception.chain, ("app", "mid", "ghost"))
        self.assertIn("app -> mid -> ghost", str(ctx.exception))

    def test_conflict_reports_both_constraints(self):
        candidates = [
            make("app", "1.0.0", deps=[("lib", ">=2.0.0")]),
            make("other", "1.0.0", deps=[("lib", "<2.0.0")]),
            make("lib", "1.0.0"), make("lib", "2.0.0"),
        ]
        with self.assertRaises(ResolutionError) as ctx:
            resolve_plugins(candidates, ["app", "other"])
        self.assertEqual(ctx.exception.code, "resolution_conflict")
        self.assertIn(">=2.0.0", str(ctx.exception))
        self.assertIn("<2.0.0", str(ctx.exception))

    def test_cycles(self):
        candidates = [
            make("a", "1.0.0", deps=[("b", ">=1.0.0")]),
            make("b", "1.0.0", deps=[("a", ">=1.0.0")]),
        ]
        with self.assertRaises(ResolutionError) as ctx:
            resolve_plugins(candidates, ["a"])
        self.assertEqual(ctx.exception.code, "dependency_cycle")
        self.assertIn("a -> b -> a", str(ctx.exception))
        with self.assertRaises(ResolutionError) as ctx:
            resolve_plugins([make("a", "1.0.0", deps=[("a", ">=1.0.0")])], ["a"])
        self.assertEqual(ctx.exception.code, "dependency_cycle")

    def test_optional_dependencies(self):
        candidates = [make("app", "1.0.0",
                           deps=[("extra", ">=1.0.0", {"optional": True})])]
        result = resolve_plugins(candidates, ["app"])
        self.assertEqual(result.order, ("app",))
        with self.assertRaises(ResolutionError) as ctx:
            resolve_plugins(candidates, ["app"],
                            enabled_optional={("app", "extra")})
        self.assertEqual(ctx.exception.code, "missing_dependency")
        result = resolve_plugins(
            candidates + [make("extra", "1.2.0")], ["app"],
            enabled_optional={("app", "extra")})
        self.assertEqual(result.order, ("extra", "app"))
        self.assertEqual(result.lock_dict()["enabled_optional"], [["app", "extra"]])

    def test_duplicate_candidate_is_source_conflict(self):
        with self.assertRaises(ResolutionError) as ctx:
            resolve_plugins([make("lib", "1.0.0"), make("lib", "1.0.0")], ["lib"])
        self.assertEqual(ctx.exception.code, "source_conflict")

    def test_api_mismatch_filters_and_errors(self):
        api2 = {"major": 2, "min_minor": 0, "max_minor": 0}
        candidates = [make("lib", "2.0.0", observer_api=api2), make("lib", "1.0.0")]
        result = resolve_plugins(candidates, ["lib"])  # host API 1.0
        self.assertEqual(str(result.selected("lib").manifest.version), "1.0.0")
        with self.assertRaises(ResolutionError) as ctx:
            resolve_plugins([make("lib", "2.0.0", observer_api=api2)], ["lib"])
        self.assertEqual(ctx.exception.code, "api_mismatch")
        result = resolve_plugins(
            [make("lib", "2.0.0", observer_api={"major": 2, "min_minor": 0,
                                                "max_minor": 3})],
            ["lib"], host_api=ApiRange(2, 1, 2))
        self.assertEqual(result.selected("lib").negotiated_api.minor, 2)

    def test_limits(self):
        chain = []
        for index in range(9):
            deps = [(f"p{index + 1}", ">=1.0.0")] if index < 8 else []
            chain.append(make(f"p{index}", "1.0.0", deps=deps))
        result = resolve_plugins(chain[1:], ["p1"])  # 8 layers: allowed
        self.assertEqual(len(result.order), 8)
        with self.assertRaises(ResolutionError) as ctx:  # 9 layers
            resolve_plugins(chain, ["p0"])
        self.assertEqual(ctx.exception.code, "resolution_limit")

        many = [make("app", "1.0.0", deps=[("b", ">=1.0.0"), ("c", ">=1.0.0")]),
                make("b"), make("c")]
        with self.assertRaises(ResolutionError) as ctx:
            resolve_plugins(many, ["app"], limits=ResolutionLimits(max_plugins=2))
        self.assertEqual(ctx.exception.code, "resolution_limit")
        with self.assertRaises(ResolutionError) as ctx:
            resolve_plugins(many, ["app"], limits=ResolutionLimits(max_edges=1))
        self.assertEqual(ctx.exception.code, "resolution_limit")
        with self.assertRaises(ResolutionError) as ctx:
            resolve_plugins(many, ["app"],
                            limits=ResolutionLimits(max_search_nodes=1))
        self.assertEqual(ctx.exception.code, "resolution_limit")

    def test_canonical_lock_deterministic(self):
        candidates = [
            make("app", "1.0.0", deps=[("lib", ">=1.0.0"), ("util", ">=1.0.0")]),
            make("lib", "1.1.0"), make("lib", "1.0.0"),
            make("util", "2.0.0", deps=[("lib", ">=1.0.0")]),
        ]
        first = resolve_plugins(candidates, ["app"])
        for _ in range(100):
            again = resolve_plugins(list(reversed(candidates)), ["app"])
            self.assertEqual(again.canonical_lock, first.canonical_lock)
            self.assertEqual(again.lock_sha256, first.lock_sha256)
        lock = first.lock_dict()
        self.assertEqual(lock["order"], ["lib", "util", "app"])
        self.assertEqual(lock["lock_version"], 1)
        entry = next(p for p in lock["plugins"] if p["plugin_id"] == "app")
        self.assertEqual(entry["manifest_sha256"],
                         first.selected("app").manifest.manifest_sha256)
        self.assertEqual(entry["negotiated_observer_api"],
                         {"major": 1, "minor": 0})

    def test_empty_roots_and_no_plugin_import(self):
        result = resolve_plugins([], [])
        self.assertEqual(result.order, ())
        self.assertEqual(result.lock_dict()["plugins"], [])
        manifest = make("ghost-plugin", entrypoint="no_such_module_xyz.plugin:build")
        resolve_plugins([manifest], ["ghost-plugin"])
        self.assertNotIn("no_such_module_xyz", sys.modules)
        self.assertNotIn("no_such_module_xyz.plugin", sys.modules)

    def test_backtracking_when_later_constraint_conflicts_selected(self):
        candidates = [
            make("a", "2.0.0"), make("a", "1.0.0"),
            make("z", "1.0.0", deps=[("a", "<2.0.0")]),
        ]
        result = resolve_plugins(candidates, ["a", "z"])
        self.assertEqual(str(result.selected("a").manifest.version), "1.0.0")

    def test_invalid_candidate_and_root(self):
        with self.assertRaises(ResolutionError):
            resolve_plugins([{"plugin_id": "x"}], ["x"])
        with self.assertRaises(ResolutionError):
            resolve_plugins([], [123])
        with self.assertRaises(ManifestError):
            RootRequirement("bad id")


if __name__ == "__main__":
    unittest.main()
