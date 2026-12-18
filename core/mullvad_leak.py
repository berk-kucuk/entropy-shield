"""Leak tests for Mullvad mode.

The Entropy tests (core/leak_test.py) ask "does everything go through Tor?".
In Mullvad mode the questions are different: is the public IP a Mullvad
exit, does DNS go to Mullvad's resolvers (or the user's own custom DNS), does
IPv6 leave outside the tunnel, does UDP (WebRTC, QUIC) take the tunnel.

The answers come from Mullvad's own check service, am.i.mullvad.net (what the
Mullvad app's "connection check" uses): it sees the address a request comes
from, and for the DNS test, which resolvers looked up a random name.
Timezone and hostname are the same checks as in Entropy mode.
"""
from __future__ import annotations

import json
import shutil
import socket
import subprocess
import uuid

from core.leak_test import LeakTester, TestResult

_API = "am.i.mullvad.net"


def _curl_json(url: str, *flags: str, timeout: int = 12):
    """GET *url* as JSON with curl; None when it cannot be reached."""
    exe = shutil.which("curl")
    if not exe:
        raise FileNotFoundError("curl")
    try:
        r = subprocess.run([exe, "-s", "--max-time", str(timeout), *flags,
                            "-H", "Accept: application/json", url],
                           capture_output=True, text=True, timeout=timeout + 5)
    except subprocess.TimeoutExpired:
        return None
    if r.returncode != 0 or not r.stdout.strip():
        return None
    try:
        return json.loads(r.stdout)
    except ValueError:
        return None


def check_exit(data) -> TestResult:
    name = "Mullvad Exit IP"
    if not isinstance(data, dict):
        return TestResult(name, False, "Could not reach am.i.mullvad.net",
                          "No internet, or Mullvad is blocking traffic")
    ip = data.get("ip", "?")
    if data.get("mullvad_exit_ip"):
        where = ", ".join(x for x in (data.get("city"), data.get("country")) if x)
        host = data.get("mullvad_exit_ip_hostname") or "?"
        return TestResult(name, True, f"Exit IP: {ip} ({host}, {where})  ✓ via Mullvad")
    return TestResult(name, False, f"IP: {ip}  ✗ NOT a Mullvad exit",
                      "Your real IP address is visible")


def check_ipv6(data, tunnel_ipv6: bool | None) -> TestResult:
    name = "IPv6 Leak"
    if data is None:
        return TestResult(name, True, "IPv6 does not reach the internet  ✓")
    if isinstance(data, dict) and data.get("mullvad_exit_ip"):
        return TestResult(name, True, f"IPv6 goes through the tunnel  ✓ ({data.get('ip', '?')})")
    ip = data.get("ip", "?") if isinstance(data, dict) else "?"
    detail = "Turn on \"IPv6 in the tunnel\" in Mullvad settings" if not tunnel_ipv6 else ""
    return TestResult(name, False, f"IPv6 reaches the internet outside Mullvad: {ip}", detail)


def check_dns(servers, custom_dns: bool | None) -> TestResult:
    name = "DNS Leak"
    if not isinstance(servers, list) or not servers:
        return TestResult(name, False, "Could not run the DNS leak check",
                          "am.i.mullvad.net did not answer")
    orgs = sorted({str(s.get("organization") or s.get("ip") or "?")
                   for s in servers if isinstance(s, dict)})
    if all(isinstance(s, dict) and s.get("mullvad_dns") for s in servers):
        host = servers[0].get("mullvad_dns_hostname") or servers[0].get("hostname") or "?"
        return TestResult(name, True, f"DNS goes to Mullvad's resolver  ✓ ({host})")
    if custom_dns:
        return TestResult(name, True, f"Custom DNS in use: {', '.join(orgs)}  ✓",
                          "Your own DNS servers, set in Mullvad settings")
    return TestResult(name, False, f"DNS answered by: {', '.join(orgs)}",
                      "DNS lookups leave outside Mullvad")


def check_udp_route(dev: str) -> TestResult:
    name = "WebRTC / UDP Route"
    if not dev:
        return TestResult(name, False, "Could not read the route for UDP traffic")
    if "mullvad" in dev or dev.startswith("wg"):
        return TestResult(name, True, f"UDP leaves through the tunnel  ✓ ({dev})")
    return TestResult(name, False, f"UDP leaves through {dev}, outside the tunnel",
                      "WebRTC / QUIC can reveal your real IP")


def _route_dev(addr: str) -> str:
    try:
        r = subprocess.run(["ip", "-o", "route", "get", addr], capture_output=True,
                           text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    parts = r.stdout.split()
    return parts[parts.index("dev") + 1] if "dev" in parts[:-1] else ""


class MullvadLeakTester:
    def __init__(self, custom_dns: bool | None = None, tunnel_ipv6: bool | None = None):
        self._custom_dns = custom_dns
        self._ipv6 = tunnel_ipv6
        self._local = LeakTester()

    def tests(self):
        return [self.test_exit_ip, self.test_dns_leak, self.test_ipv6_leak,
                self.test_udp_route, self._local.test_timezone, self._local.test_hostname]

    def test_exit_ip(self) -> TestResult:
        try:
            return check_exit(_curl_json(f"https://ipv4.{_API}/json", "-4"))
        except FileNotFoundError:
            return TestResult("Mullvad Exit IP", False, "curl not found — install curl")

    def test_dns_leak(self) -> TestResult:
        # A fresh random name: the system resolver must look it up, and the
        # check service reports which resolvers asked it.
        host = f"{uuid.uuid4()}.dnsleak.{_API}"
        try:
            socket.getaddrinfo(host, 443)
        except OSError:
            pass
        try:
            return check_dns(_curl_json(f"https://{host}"), self._custom_dns)
        except FileNotFoundError:
            return TestResult("DNS Leak", False, "curl not found — install curl")

    def test_ipv6_leak(self) -> TestResult:
        try:
            return check_ipv6(_curl_json(f"https://ipv6.{_API}/json", "-6", timeout=6),
                              self._ipv6)
        except FileNotFoundError:
            return TestResult("IPv6 Leak", False, "curl not found — install curl")

    def test_udp_route(self) -> TestResult:
        # TEST-NET-3: never contacted, only routed.
        return check_udp_route(_route_dev("203.0.113.1"))
