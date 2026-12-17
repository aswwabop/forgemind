"""Phase 10-B contract: egress + file-broker policy (pure logic).

No network, no DNS: resolved addresses are supplied as data, exactly
as a future broker would hand its DNS answer to the policy.
"""

import os
import stat
import tempfile
import unittest
from pathlib import Path

from forgemind.egress_policy import (
    EgressError,
    EgressPolicy,
    FileBrokerPolicy,
    check_output_quota,
    check_transfer_sizes,
    decide_redirect,
    validate_broker_path,
    validate_broker_path_in_root,
    validate_egress_target,
    validate_no_redirect,
    validate_output_file,
    validate_resolved_ips,
)

POLICY = EgressPolicy(
    allowed_domains=("api.example.com", "*.hooks.example.net"),
    allowed_ports=(443, 8443),
    allowed_methods=("GET", "POST"),
    allowed_content_types=("application/json",),
    max_request_bytes=1000,
    max_response_bytes=2000,
    max_total_bytes=2500,
)
FILE_POLICY = FileBrokerPolicy(
    allowed_extensions=(".json", ".txt"),
    max_file_bytes=100,
    max_total_bytes=250,
    max_depth=3,
)


class EgressTestCase(unittest.TestCase):
    def assert_code(self, code, fn, *args, **kwargs):
        with self.assertRaises(EgressError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code, fn)


class PolicyConstructionTests(EgressTestCase):
    def test_valid_policy_and_empty_allowlist(self):
        self.assertEqual(EgressPolicy().allowed_domains, ())
        self.assert_code(
            "host_not_allowed", validate_egress_target,
            EgressPolicy(), "https://api.example.com/")

    def test_invalid_domains(self):
        for domains in (
            ("API.example.com",), ("api.example.com.",), ("127.0.0.1",),
            ("localhost",), ("api.local",), ("api_example.com",),
            ("api。example.com",), ("*.com",), ("api.example.com",
            "api.example.com"), ("xn--.example.com",), ("-api.example.com",),
            ("2130706433",), ("api.example.123",),
        ):
            with self.subTest(domains=domains):
                with self.assertRaises(EgressError):
                    EgressPolicy(allowed_domains=domains)

    def test_invalid_ports_methods_quotas(self):
        for kwargs in (
            {"allowed_ports": ()}, {"allowed_ports": (0,)},
            {"allowed_ports": (443, 443)}, {"allowed_ports": (True,)},
            {"allowed_methods": ("CONNECT",)},
            {"allowed_methods": ("get",)},
            {"allowed_content_types": ("Application/JSON",)},
            {"max_request_bytes": -1}, {"max_total_bytes": True},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(EgressError):
                    EgressPolicy(**kwargs)


class EgressTargetTests(EgressTestCase):
    def test_exact_and_wildcard_hosts(self):
        decision = validate_egress_target(
            POLICY, "https://api.example.com/v1/items?q=1",
            method="POST", request_bytes=10, response_bytes=20,
            content_type="application/json; charset=utf-8")
        self.assertEqual(
            (decision.scheme, decision.host, decision.port,
             decision.method),
            ("https", "api.example.com", 443, "POST"))
        decision = validate_egress_target(
            POLICY, "https://a.hooks.example.net:8443/hook",
            content_type="application/json")
        self.assertEqual(decision.port, 8443)

    def test_host_negatives(self):
        cases = {
            "https://example.com/": "host_not_allowed",
            "https://hooks.example.net/": "host_not_allowed",
            "https://a.b.hooks.example.net/": "host_not_allowed",
            "https://api.example.com.evil.com/": "host_not_allowed",
            "https://127.0.0.1/": "ip_literal_rejected",
            "https://[::1]/": "ip_literal_rejected",
            "https://[::ffff:127.0.0.1]/": "ip_literal_rejected",
            "https://2130706433/": "ip_literal_rejected",
            "https://0x7f000001/": "ip_literal_rejected",
            "https://0177.0.0.1/": "ip_literal_rejected",
            "https://127.1/": "ip_literal_rejected",
            "https://API.example.com/": "noncanonical_host",
            "https://api.example.com./": "noncanonical_host",
            "https://api%2eexample.com/": "noncanonical_host",
            "https://api_example.com/": "noncanonical_host",
            "https://localhost/": "noncanonical_host",
            "https://service.local/": "noncanonical_host",
            "https://metadata.internal/": "noncanonical_host",
        }
        for url, code in cases.items():
            with self.subTest(url=url):
                self.assert_code(code, validate_egress_target, POLICY, url,
                                 content_type="application/json")

    def test_url_method_port_content_negatives(self):
        cases = [
            ("http://api.example.com/", {}, "scheme_not_allowed"),
            ("HTTPS://api.example.com/", {}, "scheme_not_allowed"),
            ("https://user@api.example.com/", {}, "userinfo_rejected"),
            ("https://api.example.com/#frag", {}, "invalid_url"),
            ("https://api.example.com\\@evil.com/", {}, "invalid_url"),
            ("https://api.example.com:22/", {}, "port_not_allowed"),
            ("https://api.example.com/", {"method": "DELETE"},
             "method_not_allowed"),
            ("https://api.example.com/", {"method": "CONNECT"},
             "method_not_allowed"),
            ("https://api.example.com/", {"method": "get"},
             "method_not_allowed"),
            ("https://api.example.com/", {}, "content_type_not_allowed"),
            ("https://api.example.com/",
             {"content_type": "text/html"}, "content_type_not_allowed"),
        ]
        for url, kwargs, code in cases:
            kwargs.setdefault("content_type", "application/json") \
                if "content_type" not in kwargs and code != \
                "content_type_not_allowed" else None
            with self.subTest(url=url, kwargs=kwargs):
                self.assert_code(code, validate_egress_target, POLICY, url,
                                 **kwargs)

    def test_quotas(self):
        self.assertEqual(
            check_transfer_sizes(POLICY, request_bytes=100,
                                 response_bytes=200,
                                 already_used_bytes=200), 2000)
        for kwargs in (
            {"request_bytes": 1001}, {"response_bytes": 2001},
            {"request_bytes": 1000, "response_bytes": 2000},
            {"already_used_bytes": 2501}, {"request_bytes": -1},
            {"request_bytes": True},
        ):
            with self.subTest(kwargs=kwargs):
                self.assert_code("quota_exceeded", check_transfer_sizes,
                                 POLICY, **kwargs)
        self.assert_code(
            "quota_exceeded", validate_egress_target, POLICY,
            "https://api.example.com/", request_bytes=1001,
            content_type="application/json")


class ResolvedIpTests(EgressTestCase):
    def test_public_addresses_pass_and_dedupe(self):
        self.assertEqual(
            validate_resolved_ips(
                POLICY, "api.example.com",
                ["8.8.8.8", "2606:4700:4700::1111", "8.8.8.8"]),
            ("8.8.8.8", "2606:4700:4700::1111"))

    def test_non_public_addresses_rejected(self):
        addresses = [
            "127.0.0.1", "10.0.0.5", "172.16.0.5", "192.168.1.5",
            "169.254.169.254", "100.64.0.5", "0.0.0.0", "0.1.2.3",
            "192.0.2.5", "198.51.100.5", "203.0.113.5", "198.18.0.5",
            "224.0.0.5", "240.0.0.5", "255.255.255.255",
            "::1", "::", "fe80::1", "fd00:ec2::254", "fc00::1",
            "ff02::1", "2001:db8::1", "::ffff:8.8.8.8",
            "::ffff:127.0.0.1", "64:ff9b::a9fe:a9fe",
            "64:ff9b:1::1", "2002:7f00:1::1", "2001::1", "100::1",
        ]
        for address in addresses:
            with self.subTest(address=address):
                self.assert_code(
                    "address_not_public", validate_resolved_ips, POLICY,
                    "api.example.com", [address])

    def test_mixed_answer_is_rebinding_and_rejected_wholesale(self):
        self.assert_code(
            "address_not_public", validate_resolved_ips, POLICY,
            "api.example.com", ["8.8.8.8", "169.254.169.254"])
        self.assert_code(
            "address_not_public", validate_resolved_ips, POLICY,
            "api.example.com", ["10.0.0.1", "8.8.8.8"])

    def test_malformed_answers(self):
        self.assert_code("dns_no_addresses", validate_resolved_ips,
                         POLICY, "api.example.com", [])
        self.assert_code("dns_no_addresses", validate_resolved_ips,
                         POLICY, "api.example.com", None)
        for address in ("8.8.8.08", "0x08080808", "8.8.8", "fe80::1%eth0",
                        "2606:4700:4700:0000:0000:0000:0000:1111",
                        "2606:4700:4700::ABCD", "example"):
            with self.subTest(address=address):
                self.assert_code(
                    "invalid_address", validate_resolved_ips, POLICY,
                    "api.example.com", [address])
        self.assert_code("host_not_allowed", validate_resolved_ips,
                         POLICY, "evil.example.com", ["8.8.8.8"])


class RedirectTests(EgressTestCase):
    def test_redirects_always_refused(self):
        for location in ("https://api.example.com/other",
                         "https://evil.example.com/",
                         "/relative", None):
            with self.subTest(location=location):
                decision = decide_redirect(
                    POLICY, "https://api.example.com/", location)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, "redirect_rejected")
                self.assert_code(
                    "redirect_rejected", validate_no_redirect, POLICY,
                    "https://api.example.com/", location)


class FileBrokerPathTests(EgressTestCase):
    def test_valid_paths(self):
        checked = validate_broker_path(FILE_POLICY, "reports/out.json")
        self.assertEqual(checked.parts, ("reports", "out.json"))
        self.assertEqual(checked.relative, "reports/out.json")
        self.assertEqual(checked.extension, ".json")
        self.assertEqual(
            validate_broker_path(FILE_POLICY, "REPORT.JSON").extension,
            ".json")
        validate_broker_path(
            FILE_POLICY, "a/b.txt",
            component_kinds=["dir", "missing"])
        validate_broker_path(
            FILE_POLICY, "a/b.txt",
            component_kinds=[stat.S_IFDIR | 0o755, stat.S_IFREG | 0o644])

    def test_traversal_and_encoding_negatives(self):
        cases = {
            "../out.json": "path_traversal",
            "a/../../out.json": "path_traversal",
            "/etc/out.json": "path_traversal",
            "C:/out.json": "path_traversal",
            "a\\out.json": "invalid_path",
            "\\\\server\\share\\out.json": "invalid_path",
            "a//out.json": "path_traversal",
            "a/./out.json": "path_traversal",
            "a/out.json/": "path_traversal",
            "%2e%2e/out.json": "path_traversal",
            "out.json:stream": "path_traversal",
            "out.json ": "invalid_path",
            "out.": "invalid_path",
            "CON.json": "invalid_path",
            ".hidden.json": "invalid_path",
            ".json": "invalid_path",
            "a/b/c/out.json": "invalid_path",  # depth cap 3
            "": "invalid_path",
        }
        for path, code in cases.items():
            with self.subTest(path=path):
                self.assert_code(code, validate_broker_path, FILE_POLICY,
                                 path)

    def test_extension_negatives(self):
        for path in ("out.exe", "out", "out.json.exe",
                     "dir.json/out", "out.tar.gz"):
            with self.subTest(path=path):
                self.assert_code("extension_not_allowed",
                                 validate_broker_path, FILE_POLICY, path)

    def test_component_kind_negatives(self):
        cases = [
            (["symlink", "missing"], "symlink_rejected"),
            (["dir", "symlink"], "symlink_rejected"),
            (["other", "missing"], "invalid_path"),
            (["file", "missing"], "invalid_path"),
            (["dir", "dir"], "invalid_path"),
            (["dir"], "invalid_path"),
            (["bogus", "missing"], "invalid_path"),
        ]
        for kinds, code in cases:
            with self.subTest(kinds=kinds):
                self.assert_code(code, validate_broker_path, FILE_POLICY,
                                 "a/out.json", component_kinds=kinds)
        with tempfile.TemporaryDirectory() as td:
            link = Path(td) / "link"
            os.symlink(td, link)
            self.assert_code(
                "symlink_rejected", validate_broker_path, FILE_POLICY,
                "a/out.json",
                component_kinds=[os.lstat(link), "missing"])

    def test_real_root_walk(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            (root / "reports").mkdir(parents=True)
            (root / "reports" / "out.json").write_text("{}")
            checked = validate_broker_path_in_root(
                FILE_POLICY, root, "reports/out.json")
            self.assertEqual(checked.absolute,
                             root / "reports" / "out.json")
            # Missing nested output is fine (broker creates dirs).
            validate_broker_path_in_root(FILE_POLICY, root, "new/out.txt")
            # Symlinked intermediate and final components are refused.
            os.symlink(root / "reports", root / "linked")
            self.assert_code(
                "symlink_rejected", validate_broker_path_in_root,
                FILE_POLICY, root, "linked/out.json")
            os.symlink(root / "reports" / "out.json", root / "alias.json")
            self.assert_code(
                "symlink_rejected", validate_broker_path_in_root,
                FILE_POLICY, root, "alias.json")
            # Symlinked root and traversal are refused.
            root_link = Path(td) / "root-link"
            os.symlink(root, root_link)
            self.assert_code(
                "symlink_rejected", validate_broker_path_in_root,
                FILE_POLICY, root_link, "reports/out.json")
            self.assert_code(
                "path_traversal", validate_broker_path_in_root,
                FILE_POLICY, root, "../out.json")

    def test_output_size_and_quota(self):
        validate_output_file(FILE_POLICY, "out.json", 100)
        self.assert_code("file_too_large", validate_output_file,
                         FILE_POLICY, "out.json", 101)
        self.assert_code("file_too_large", validate_output_file,
                         FILE_POLICY, "out.json", True)
        self.assertEqual(check_output_quota(FILE_POLICY, [100, 100]), 50)
        self.assert_code("file_too_large", check_output_quota,
                         FILE_POLICY, [100, 100, 100])
        self.assert_code("file_too_large", check_output_quota,
                         FILE_POLICY, [101])

    def test_invalid_file_policy(self):
        for kwargs in (
            {"allowed_extensions": ()},
            {"allowed_extensions": ("json",)},
            {"allowed_extensions": (".JSON",)},
            {"max_depth": 0},
            {"max_file_bytes": -1},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(EgressError):
                    FileBrokerPolicy(**kwargs)


if __name__ == "__main__":
    unittest.main()
