"""Phase 10-B contract: egress and file-broker policy (pure logic).

This module only *decides*. It performs no network I/O, no DNS lookup,
and no file creation; the one filesystem touch is ``lstat`` in
:func:`validate_broker_path_in_root`. A future broker/proxy (Phase 10-B
backend work, not implemented) must still:

* connect to an address returned by :func:`validate_resolved_ips`
  itself -- re-resolving the hostname at connect time reopens DNS
  rebinding -- while using the hostname for TLS SNI/certificate
  verification, ignoring proxy environment variables, and never
  following redirects (see :func:`decide_redirect`);
* count actual streamed bytes (headers and decoded body) against the
  quotas here and abort mid-stream, since declared sizes can lie;
* open broker files through directory file descriptors with
  ``O_NOFOLLOW``/``O_EXCL`` -- the ``lstat`` walk here is a policy
  check, not a race-proof open.

Fail-closed rules (design section 3.5): HTTPS only, exact or
``*.``-subdomain domain allowlist, no IP-literal hosts at all, no
non-canonical host encodings, every resolved address must be public
(one private address in the answer rejects the whole answer), ports,
methods, content types and byte quotas are allowlists, and redirects
are always refused. Special-use address ranges are listed explicitly
instead of trusting ``ipaddress`` flags, whose meaning has changed
between Python versions.
"""

from __future__ import annotations

import ipaddress
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

__all__ = [
    "BrokerPath",
    "EgressDecision",
    "EgressError",
    "EgressPolicy",
    "FileBrokerPolicy",
    "RedirectDecision",
    "check_output_quota",
    "check_transfer_sizes",
    "decide_redirect",
    "validate_broker_path",
    "validate_broker_path_in_root",
    "validate_egress_target",
    "validate_no_redirect",
    "validate_output_file",
    "validate_resolved_ips",
]

_MAX_URL_BYTES = 8192
_MAX_HOST_LEN = 253
_LABEL_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_METHOD_RE = re.compile(r"[A-Z][A-Z0-9_-]{0,31}")
_CONTENT_TYPE_RE = re.compile(r"[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*")
_EXTENSION_RE = re.compile(r"\.[a-z0-9][a-z0-9-]{0,15}")
# Suffixes that must never be egress targets, allowlist or not.
_FORBIDDEN_SUFFIXES = (
    "localhost", "local", "internal", "intranet", "home", "corp",
    "onion", "invalid", "alt",
)
# Explicit non-public ranges. Includes cloud metadata (169.254.169.254
# is inside link-local; fd00:ec2::254 inside ULA), CGNAT, benchmarking,
# documentation, NAT64/Teredo/6to4 transition prefixes (which embed an
# IPv4 address a downstream stack might extract), and reserved space.
_NON_PUBLIC_V4 = tuple(ipaddress.ip_network(cidr) for cidr in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
    "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15",
    "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
))
_NON_PUBLIC_V6 = tuple(ipaddress.ip_network(cidr) for cidr in (
    "::/128", "::1/128", "::ffff:0:0/96", "64:ff9b::/96",
    "64:ff9b:1::/48", "100::/64", "2001::/32", "2001:db8::/32",
    "2002::/16", "fc00::/7", "fe80::/10", "ff00::/8",
))


class EgressError(ValueError):
    """An egress or file-broker policy refusal; ``code`` is fixed.

    Codes: invalid_policy, invalid_url, scheme_not_allowed,
    userinfo_rejected, host_not_allowed, ip_literal_rejected,
    noncanonical_host, port_not_allowed, method_not_allowed,
    content_type_not_allowed, quota_exceeded, redirect_rejected,
    dns_no_addresses, invalid_address, address_not_public,
    invalid_path, path_traversal, symlink_rejected,
    extension_not_allowed, file_too_large.
    """

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


def _check_int(value: object, what: str, low: int, high: int,
               code: str = "invalid_policy") -> int:
    if type(value) is not int or not low <= value <= high:  # bool excluded
        raise EgressError(f"{what} must be an integer in {low}..{high}",
                          code=code)
    return value


def _canonical_host(host: object, *, code: str = "noncanonical_host") -> str:
    """Return ``host`` if it is a canonical DNS name, else refuse.

    Canonical means lowercase ASCII (IDNA names must arrive as
    ``xn--`` punycode), dot-separated LDH labels, no trailing dot, no
    percent/underscore/unicode-dot encodings, and a non-numeric final
    label. Anything a resolver might interpret differently from this
    check -- integer/hex/octal IP forms, ``127.1``, unicode dots --
    is refused rather than normalized, so validator and connector
    cannot disagree about the target.
    """
    if type(host) is not str or not host or len(host) > _MAX_HOST_LEN:
        raise EgressError("host must be a nonempty canonical DNS name",
                          code=code)
    if host != host.lower() or not host.isascii() or "%" in host \
            or "_" in host or host.endswith(".") or ".." in host:
        raise EgressError(f"non-canonical host {host!r}", code=code)
    labels = host.split(".")
    # All-numeric or hex-ish labels are IP encodings, not DNS names:
    # 2130706433, 0x7f000001, 0177.0.0.1, 127.1, 1.2.3.4.
    def numeric(label: str) -> bool:
        return label.isdigit() or (
            label.startswith("0x") and len(label) > 2
            and all(ch in "0123456789abcdef" for ch in label[2:])
        )
    if numeric(labels[-1]) or all(numeric(label) for label in labels):
        raise EgressError(f"IP-literal host {host!r} is refused",
                          code="ip_literal_rejected")
    if len(labels) < 2:
        raise EgressError(f"host {host!r} is not a qualified domain",
                          code=code)
    for label in labels:
        if not _LABEL_RE.fullmatch(label):
            raise EgressError(f"non-canonical host label in {host!r}",
                              code=code)
    if labels[-1] in _FORBIDDEN_SUFFIXES or host in _FORBIDDEN_SUFFIXES:
        raise EgressError(f"special-use host {host!r} is refused", code=code)
    return host


@dataclass(frozen=True, slots=True)
class EgressPolicy:
    """Operator-declared egress allowlist. Empty domains = no egress.

    ``allowed_domains`` entries are exact hosts (``api.example.com``)
    or one-label-wildcard subdomains (``*.example.com`` matches
    ``a.example.com`` but not ``example.com`` or ``a.b.example.com``).
    Redirects and IP literals have no enabling switch: both are
    refused by construction in this contract.
    """

    allowed_domains: tuple[str, ...] = ()
    allowed_ports: tuple[int, ...] = (443,)
    allowed_methods: tuple[str, ...] = ("GET",)
    allowed_content_types: tuple[str, ...] = ()
    max_request_bytes: int = 64 * 1024
    max_response_bytes: int = 1024 * 1024
    max_total_bytes: int = 4 * 1024 * 1024

    def __post_init__(self) -> None:
        if type(self.allowed_domains) is not tuple \
                or len(self.allowed_domains) > 256:
            raise EgressError("allowed_domains must be a tuple of <=256 hosts",
                              code="invalid_policy")
        seen: set[str] = set()
        for entry in self.allowed_domains:
            if type(entry) is not str:
                raise EgressError("allowed domain must be a string",
                                  code="invalid_policy")
            wildcard = entry.startswith("*.")
            host = _canonical_host(entry[2:] if wildcard else entry,
                                   code="invalid_policy")
            key = entry
            if key in seen:
                raise EgressError(f"duplicate allowed domain {entry!r}",
                                  code="invalid_policy")
            seen.add(key)
        if type(self.allowed_ports) is not tuple or not self.allowed_ports \
                or len(set(self.allowed_ports)) != len(self.allowed_ports):
            raise EgressError("allowed_ports must be a nonempty unique tuple",
                              code="invalid_policy")
        for port in self.allowed_ports:
            _check_int(port, "allowed port", 1, 65535)
        if type(self.allowed_methods) is not tuple \
                or not self.allowed_methods \
                or len(set(self.allowed_methods)) != len(self.allowed_methods):
            raise EgressError("allowed_methods must be a nonempty unique tuple",
                              code="invalid_policy")
        for method in self.allowed_methods:
            if type(method) is not str or not _METHOD_RE.fullmatch(method) \
                    or method in ("CONNECT", "TRACE"):
                raise EgressError(f"method {method!r} cannot be allowed",
                                  code="invalid_policy")
        if type(self.allowed_content_types) is not tuple \
                or len(set(self.allowed_content_types)) \
                != len(self.allowed_content_types):
            raise EgressError("allowed_content_types must be a unique tuple",
                              code="invalid_policy")
        for content_type in self.allowed_content_types:
            if type(content_type) is not str \
                    or not _CONTENT_TYPE_RE.fullmatch(content_type):
                raise EgressError(
                    f"content type {content_type!r} must be lowercase type/subtype",
                    code="invalid_policy")
        _check_int(self.max_request_bytes, "max_request_bytes",
                   0, 64 * 1024 * 1024)
        _check_int(self.max_response_bytes, "max_response_bytes",
                   0, 256 * 1024 * 1024)
        _check_int(self.max_total_bytes, "max_total_bytes",
                   0, 1024 * 1024 * 1024)

    def host_allowed(self, host: str) -> bool:
        for entry in self.allowed_domains:
            if entry.startswith("*."):
                suffix = entry[1:]  # ".example.com"
                if host.endswith(suffix) \
                        and "." not in host[: -len(suffix)] \
                        and host[: -len(suffix)]:
                    return True
            elif host == entry:
                return True
        return False


@dataclass(frozen=True, slots=True)
class EgressDecision:
    """An approved target. Deliberately carries no path/query/headers,
    so it is safe to log; the broker re-derives those from the request
    it validated."""

    scheme: str
    host: str
    port: int
    method: str


def check_transfer_sizes(policy: EgressPolicy, *, request_bytes: int = 0,
                         response_bytes: int = 0,
                         already_used_bytes: int = 0) -> int:
    """Validate declared byte counts; return remaining total quota.

    Counts are whatever the broker measures -- it must measure actual
    streamed bytes (headers + decoded body) and abort on overflow,
    not trust a declared Content-Length.
    """
    if type(policy) is not EgressPolicy:
        raise EgressError("policy must be EgressPolicy", code="invalid_policy")
    _check_int(request_bytes, "request_bytes", 0, 2**63 - 1,
               code="quota_exceeded")
    _check_int(response_bytes, "response_bytes", 0, 2**63 - 1,
               code="quota_exceeded")
    _check_int(already_used_bytes, "already_used_bytes", 0, 2**63 - 1,
               code="quota_exceeded")
    if request_bytes > policy.max_request_bytes:
        raise EgressError("request exceeds max_request_bytes",
                          code="quota_exceeded")
    if response_bytes > policy.max_response_bytes:
        raise EgressError("response exceeds max_response_bytes",
                          code="quota_exceeded")
    used = already_used_bytes + request_bytes + response_bytes
    if used > policy.max_total_bytes:
        raise EgressError("transfer exceeds max_total_bytes",
                          code="quota_exceeded")
    return policy.max_total_bytes - used


def validate_egress_target(
    policy: EgressPolicy,
    url: str,
    *,
    method: str = "GET",
    request_bytes: int = 0,
    response_bytes: int = 0,
    already_used_bytes: int = 0,
    content_type: str | None = None,
) -> EgressDecision:
    """Approve one HTTPS request target, or raise :class:`EgressError`.

    Approval covers scheme/host/port/method/sizes/content type only.
    The broker must still call :func:`validate_resolved_ips` on the
    DNS answer and connect to a validated address.
    """
    if type(policy) is not EgressPolicy:
        raise EgressError("policy must be EgressPolicy", code="invalid_policy")
    if type(url) is not str or not url or len(url.encode("utf-8", "ignore")) \
            > _MAX_URL_BYTES or any(ord(ch) <= 0x20 or ord(ch) == 0x7F
                                    for ch in url) or "\\" in url:
        raise EgressError("URL is malformed or oversized", code="invalid_url")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise EgressError("URL is malformed", code="invalid_url") from None
    if parts.scheme != "https" or not url.startswith("https://"):
        # urlsplit lowercases the scheme; require the canonical form.
        raise EgressError(f"scheme {parts.scheme!r} is not https",
                          code="scheme_not_allowed")
    if parts.username is not None or parts.password is not None \
            or "@" in parts.netloc:
        raise EgressError("URL userinfo is refused", code="userinfo_rejected")
    if parts.fragment:
        raise EgressError("URL fragments are refused", code="invalid_url")
    if "[" in parts.netloc:
        # Bracketed IPv6 (including IPv4-mapped and zone IDs).
        raise EgressError("IP-literal host is refused",
                          code="ip_literal_rejected")
    # urlsplit lowercases .hostname; validate the raw netloc host so
    # uppercase/non-canonical forms cannot slip through normalized.
    raw_host, colon, raw_port = parts.netloc.partition(":")
    if not raw_host:
        raise EgressError("URL has no host", code="invalid_url")
    if colon and (not raw_port.isdigit() or str(int(raw_port)) != raw_port):
        raise EgressError("URL port is non-canonical", code="invalid_url")
    host = _canonical_host(raw_host)
    if not policy.host_allowed(host):
        raise EgressError(f"host {host!r} is not on the allowlist",
                          code="host_not_allowed")
    effective_port = 443 if port is None else port
    if effective_port not in policy.allowed_ports:
        raise EgressError(f"port {effective_port} is not allowed",
                          code="port_not_allowed")
    if type(method) is not str or method not in policy.allowed_methods:
        raise EgressError(f"method {method!r} is not allowed",
                          code="method_not_allowed")
    if content_type is not None:
        if type(content_type) is not str:
            raise EgressError("content type must be a string",
                              code="content_type_not_allowed")
        base = content_type.split(";", 1)[0].strip().lower()
        if policy.allowed_content_types \
                and base not in policy.allowed_content_types:
            raise EgressError(f"content type {base!r} is not allowed",
                              code="content_type_not_allowed")
    elif policy.allowed_content_types:
        raise EgressError("content type is required by policy",
                          code="content_type_not_allowed")
    check_transfer_sizes(
        policy, request_bytes=request_bytes,
        response_bytes=response_bytes, already_used_bytes=already_used_bytes,
    )
    return EgressDecision("https", host, effective_port, method)


def validate_resolved_ips(
    policy: EgressPolicy,
    host: str,
    addresses: object,
) -> tuple[str, ...]:
    """Validate a DNS answer for an allowlisted host; return canonical IPs.

    Every address must be a canonical, public IP literal. A single
    private/loopback/link-local/metadata/mapped/transition address
    rejects the whole answer (DNS rebinding answers mix public and
    private records hoping the connector picks the private one). The
    broker must connect to one of the returned addresses -- not
    re-resolve -- with TLS SNI/certificate checks for ``host``.
    """
    if type(policy) is not EgressPolicy:
        raise EgressError("policy must be EgressPolicy", code="invalid_policy")
    canonical = _canonical_host(host)
    if not policy.host_allowed(canonical):
        raise EgressError(f"host {canonical!r} is not on the allowlist",
                          code="host_not_allowed")
    if type(addresses) not in (list, tuple) or not addresses \
            or len(addresses) > 64:
        raise EgressError("DNS answer must contain 1..64 addresses",
                          code="dns_no_addresses")
    approved: list[str] = []
    for text in addresses:
        if type(text) is not str or not text or "%" in text:
            raise EgressError(f"invalid resolved address {text!r}",
                              code="invalid_address")
        try:
            address = ipaddress.ip_address(text)
        except ValueError:
            raise EgressError(f"invalid resolved address {text!r}",
                              code="invalid_address") from None
        networks = _NON_PUBLIC_V4 if address.version == 4 else _NON_PUBLIC_V6
        if any(address in network for network in networks) \
                or address.is_multicast or address.is_unspecified \
                or address.is_loopback or address.is_link_local:
            raise EgressError(
                f"resolved address {text} is not public; refusing the "
                "whole DNS answer (rebinding guard)",
                code="address_not_public",
            )
        if str(address) != text:
            # Leading zeros, expanded/uppercase IPv6, etc.: the
            # connector and this check must see identical bytes.
            raise EgressError(f"non-canonical resolved address {text!r}",
                              code="invalid_address")
        if text not in approved:
            approved.append(text)
    return tuple(approved)


@dataclass(frozen=True, slots=True)
class RedirectDecision:
    allowed: bool
    code: str


def decide_redirect(policy: EgressPolicy, current_url: str,
                    location: object) -> RedirectDecision:
    """Redirects are always refused, same-host included.

    A redirect is a second, plugin-influenced target selection; the
    broker must surface it as a failed request instead of following
    it, even to an allowlisted host. Callers that prefer exceptions
    use :func:`validate_no_redirect`.
    """
    if type(policy) is not EgressPolicy:
        raise EgressError("policy must be EgressPolicy", code="invalid_policy")
    return RedirectDecision(False, "redirect_rejected")


def validate_no_redirect(policy: EgressPolicy, current_url: str,
                         location: object) -> None:
    decision = decide_redirect(policy, current_url, location)
    if not decision.allowed:
        raise EgressError("redirects are refused", code=decision.code)


# ---------------------------------------------------------------------------
# File broker paths
# ---------------------------------------------------------------------------

_WINDOWS_RESERVED = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{index}" for index in range(1, 10)}
    | {f"lpt{index}" for index in range(1, 10)}
)
_COMPONENT_KINDS = frozenset({"dir", "file", "symlink", "other", "missing"})


@dataclass(frozen=True, slots=True)
class FileBrokerPolicy:
    """Output-file allowlist for a future file broker."""

    allowed_extensions: tuple[str, ...] = (".json", ".txt", ".md")
    max_file_bytes: int = 1024 * 1024
    max_total_bytes: int = 8 * 1024 * 1024
    max_depth: int = 8
    max_name_bytes: int = 255

    def __post_init__(self) -> None:
        if type(self.allowed_extensions) is not tuple \
                or not self.allowed_extensions \
                or len(set(self.allowed_extensions)) \
                != len(self.allowed_extensions):
            raise EgressError(
                "allowed_extensions must be a nonempty unique tuple",
                code="invalid_policy")
        for extension in self.allowed_extensions:
            if type(extension) is not str \
                    or not _EXTENSION_RE.fullmatch(extension):
                raise EgressError(
                    f"extension {extension!r} must be lowercase '.ext'",
                    code="invalid_policy")
        _check_int(self.max_file_bytes, "max_file_bytes", 0, 256 * 1024 * 1024)
        _check_int(self.max_total_bytes, "max_total_bytes",
                   0, 1024 * 1024 * 1024)
        _check_int(self.max_depth, "max_depth", 1, 64)
        _check_int(self.max_name_bytes, "max_name_bytes", 1, 4096)


@dataclass(frozen=True, slots=True)
class BrokerPath:
    """A validated broker-relative path (POSIX form, no leading slash)."""

    parts: tuple[str, ...]
    relative: str
    extension: str
    absolute: Path | None = None


def _kind_of(value: object) -> str:
    """Normalize a caller-supplied lstat result to a component kind."""
    if type(value) is str and value in _COMPONENT_KINDS:
        return value
    mode = None
    if type(value) is int:
        mode = value
    elif isinstance(value, os.stat_result):
        mode = value.st_mode
    if mode is not None:
        if stat.S_ISLNK(mode):
            return "symlink"
        if stat.S_ISDIR(mode):
            return "dir"
        if stat.S_ISREG(mode):
            return "file"
        return "other"
    raise EgressError(
        "component kinds must be dir/file/symlink/other/missing, "
        "a stat mode, or os.stat_result",
        code="invalid_path",
    )


def validate_broker_path(
    policy: FileBrokerPolicy,
    relative_path: object,
    *,
    component_kinds: object = None,
) -> BrokerPath:
    """Validate one broker-relative output path lexically (+ kinds).

    The path is the raw, already-decoded filesystem path: percent
    encodings and ``:`` (drive/ADS) are refused so no later layer can
    reinterpret it. ``component_kinds``, when given, is one entry per
    component from the caller's own ``lstat`` walk (kind string, stat
    mode, or ``os.stat_result``); any symlink or special file refuses
    the path, intermediates must be directories (or missing, for
    not-yet-created output directories), and the final component must
    be a regular file or missing. Extension checks look only at the
    final suffix of the final component; content is not inspected.
    """
    if type(policy) is not FileBrokerPolicy:
        raise EgressError("policy must be FileBrokerPolicy",
                          code="invalid_policy")
    if type(relative_path) is not str or not relative_path \
            or len(relative_path.encode("utf-8", "ignore")) > 4096:
        raise EgressError("broker path must be a nonempty string",
                          code="invalid_path")
    if "\\" in relative_path or "\x00" in relative_path \
            or any(ord(ch) < 0x20 or ord(ch) == 0x7F
                   for ch in relative_path):
        raise EgressError("broker path contains forbidden characters",
                          code="invalid_path")
    if relative_path.startswith("/") or ":" in relative_path \
            or "%" in relative_path:
        raise EgressError("broker path must be relative and unencoded",
                          code="path_traversal")
    parts = tuple(relative_path.split("/"))
    for part in parts:
        if part in ("", ".", ".."):
            raise EgressError("broker path traversal or empty component",
                              code="path_traversal")
        if len(part.encode("utf-8")) > policy.max_name_bytes \
                or part != part.strip() or part.endswith(".") \
                or part.startswith(".") \
                or part.split(".", 1)[0].lower() in _WINDOWS_RESERVED:
            raise EgressError(f"invalid broker path component {part!r}",
                              code="invalid_path")
    if len(parts) > policy.max_depth:
        raise EgressError("broker path is too deep", code="invalid_path")
    filename = parts[-1]
    stem, dot, suffix = filename.rpartition(".")
    extension = f".{suffix.lower()}" if dot and stem else ""
    if not extension or extension not in policy.allowed_extensions:
        raise EgressError(
            f"output extension {extension or '(none)'!r} is not allowed",
            code="extension_not_allowed",
        )
    if component_kinds is not None:
        if type(component_kinds) not in (list, tuple) \
                or len(component_kinds) != len(parts):
            raise EgressError(
                "component_kinds must have one entry per path component",
                code="invalid_path")
        kinds = [_kind_of(value) for value in component_kinds]
        for index, kind in enumerate(kinds):
            if kind == "symlink":
                raise EgressError("symlink component in broker path",
                                  code="symlink_rejected")
            if kind == "other":
                raise EgressError("special file in broker path",
                                  code="invalid_path")
            if index < len(kinds) - 1 and kind not in ("dir", "missing"):
                raise EgressError("intermediate component is not a directory",
                                  code="invalid_path")
            if index == len(kinds) - 1 and kind not in ("file", "missing"):
                raise EgressError("final component is not a regular file",
                                  code="invalid_path")
    return BrokerPath(parts, "/".join(parts), extension)


def validate_broker_path_in_root(
    policy: FileBrokerPolicy,
    root: str | Path,
    relative_path: object,
) -> BrokerPath:
    """Lexical check plus a real ``lstat`` walk under ``root``.

    The root itself must be an existing non-symlink directory. Each
    existing component is ``lstat``-ed (never followed); the first
    missing component ends the walk, since deeper components cannot
    exist yet. This is still a check-then-open pattern: the broker
    must open with directory fds and ``O_NOFOLLOW`` to close the race.
    """
    checked = validate_broker_path(policy, relative_path)
    if not isinstance(root, (str, Path)) or not str(root) or "\x00" in str(root):
        raise EgressError("broker root must be a nonempty path",
                          code="invalid_path")
    root_path = Path(root)
    try:
        root_info = os.lstat(root_path)
    except OSError:
        raise EgressError("broker root does not exist",
                          code="invalid_path") from None
    if stat.S_ISLNK(root_info.st_mode):
        raise EgressError("broker root is a symlink", code="symlink_rejected")
    if not stat.S_ISDIR(root_info.st_mode):
        raise EgressError("broker root is not a directory",
                          code="invalid_path")
    kinds: list[str] = []
    current = root_path
    missing = False
    for part in checked.parts:
        if missing:
            kinds.append("missing")
            continue
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            kinds.append("missing")
            missing = True
        except OSError:
            raise EgressError("cannot stat broker path component",
                              code="invalid_path") from None
        else:
            kinds.append(_kind_of(info))
    validated = validate_broker_path(policy, relative_path,
                                     component_kinds=kinds)
    return BrokerPath(validated.parts, validated.relative,
                      validated.extension,
                      root_path.joinpath(*validated.parts))


def validate_output_file(
    policy: FileBrokerPolicy,
    relative_path: object,
    size_bytes: int,
    *,
    component_kinds: object = None,
) -> BrokerPath:
    """Validate an output path and its declared size together."""
    _check_int(size_bytes, "size_bytes", 0, 2**63 - 1, code="file_too_large")
    if type(policy) is FileBrokerPolicy \
            and size_bytes > policy.max_file_bytes:
        raise EgressError("output file exceeds max_file_bytes",
                          code="file_too_large")
    return validate_broker_path(policy, relative_path,
                                component_kinds=component_kinds)


def check_output_quota(policy: FileBrokerPolicy, sizes: object) -> int:
    """Validate a batch of output sizes; return remaining total quota.

    Sizes are caller-measured actual bytes. Hardlink/sparse-file
    accounting is the broker's job; this only sums what it is given.
    """
    if type(policy) is not FileBrokerPolicy:
        raise EgressError("policy must be FileBrokerPolicy",
                          code="invalid_policy")
    if type(sizes) not in (list, tuple) or len(sizes) > 100_000:
        raise EgressError("sizes must be a list/tuple of <=100000 entries",
                          code="file_too_large")
    total = 0
    for size in sizes:
        _check_int(size, "output size", 0, 2**63 - 1, code="file_too_large")
        if size > policy.max_file_bytes:
            raise EgressError("output file exceeds max_file_bytes",
                              code="file_too_large")
        total += size
        if total > policy.max_total_bytes:
            raise EgressError("outputs exceed max_total_bytes",
                              code="file_too_large")
    return policy.max_total_bytes - total
