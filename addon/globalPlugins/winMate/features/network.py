"""Network adapters, latency check and DNS servers."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import ipaddress
import socket
import winreg

from ..core import process
from ..core.elevation import run_elevated
from ..core.result import Outcome, Status, WinMateError
from ..core.security import check_ip, system_executable
from ..core.tasks import Job
from ..i18n import _

_UP = 1
_ETHERNET, _WIFI = 6, 71
PUBLIC_HOST = "1.1.1.1"


@dataclass(frozen=True)
class DnsProfile:
	id: str
	name: str
	ipv4: tuple[str, ...] = ()
	ipv6: tuple[str, ...] = ()


def dns_profiles() -> list[DnsProfile]:
	return [
		DnsProfile("auto", _("Automatic, from the router (DHCP)")),
		DnsProfile(
			"cloudflare", "Cloudflare", ("1.1.1.1", "1.0.0.1"), ("2606:4700:4700::1111", "2606:4700:4700::1001")
		),
		DnsProfile("google", "Google", ("8.8.8.8", "8.8.4.4"), ("2001:4860:4860::8888", "2001:4860:4860::8844")),
		DnsProfile(
			"quad9", _("Quad9, blocks malicious sites"), ("9.9.9.9", "149.112.112.112"), ("2620:fe::fe", "2620:fe::9")
		),
		DnsProfile(
			"adguard",
			_("AdGuard, blocks ads and trackers"),
			("94.140.14.14", "94.140.15.15"),
			("2a10:50c0::ad1:ff", "2a10:50c0::ad2:ff"),
		),
	]


@dataclass(frozen=True)
class Adapter:
	guid: str
	index: int
	ipv6_index: int
	name: str
	description: str
	kind: int
	up: bool
	speed: int
	addresses: tuple[str, ...]
	gateways: tuple[str, ...]
	dns: tuple[str, ...]
	static_dns: bool

	@property
	def physical(self) -> bool:
		return self.kind in (_ETHERNET, _WIFI)

	def label(self) -> str:
		return f"{self.name}, {self.description}"


class _SocketAddress(ctypes.Structure):
	_fields_ = [("sockaddr", ctypes.c_void_p), ("length", ctypes.c_int)]


class _AddressNode(ctypes.Structure):
	"""Common beginning of the unicast, DNS and gateway list items."""


_AddressNode._fields_ = [
	("alignment", ctypes.c_ulonglong),
	("next", ctypes.POINTER(_AddressNode)),
	("address", _SocketAddress),
]


class _AdapterNode(ctypes.Structure):
	pass


_AdapterNode._fields_ = [
	("length", wintypes.ULONG),
	("ifIndex", wintypes.DWORD),
	("next", ctypes.POINTER(_AdapterNode)),
	("adapterName", ctypes.c_char_p),
	("firstUnicast", ctypes.POINTER(_AddressNode)),
	("firstAnycast", ctypes.c_void_p),
	("firstMulticast", ctypes.c_void_p),
	("firstDns", ctypes.POINTER(_AddressNode)),
	("dnsSuffix", wintypes.LPWSTR),
	("description", wintypes.LPWSTR),
	("friendlyName", wintypes.LPWSTR),
	("physicalAddress", ctypes.c_ubyte * 8),
	("physicalAddressLength", wintypes.ULONG),
	("flags", wintypes.ULONG),
	("mtu", wintypes.ULONG),
	("ifType", wintypes.DWORD),
	("operStatus", ctypes.c_int),
	("ipv6IfIndex", wintypes.DWORD),
	("zoneIndices", wintypes.ULONG * 16),
	("firstPrefix", ctypes.c_void_p),
	("transmitSpeed", ctypes.c_ulonglong),
	("receiveSpeed", ctypes.c_ulonglong),
	("firstWins", ctypes.c_void_p),
	("firstGateway", ctypes.POINTER(_AddressNode)),
]


class _EchoReply(ctypes.Structure):
	_fields_ = [
		("address", wintypes.ULONG),
		("status", wintypes.ULONG),
		("roundTripTime", wintypes.ULONG),
		("dataSize", wintypes.USHORT),
		("reserved", wintypes.USHORT),
		("data", ctypes.c_void_p),
		("options", ctypes.c_ubyte * 16),
	]


_iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
_iphlpapi.IcmpCreateFile.restype = wintypes.HANDLE
_iphlpapi.IcmpCloseHandle.argtypes = (wintypes.HANDLE,)
_iphlpapi.IcmpSendEcho.argtypes = (
	wintypes.HANDLE,
	wintypes.ULONG,
	ctypes.c_void_p,
	wintypes.WORD,
	ctypes.c_void_p,
	ctypes.c_void_p,
	wintypes.DWORD,
	wintypes.DWORD,
)


def _addresses(node) -> tuple[str, ...]:
	result = []
	while node:
		item = node.contents
		if item.address.sockaddr:
			family = ctypes.c_ushort.from_address(item.address.sockaddr).value
			if family == socket.AF_INET:
				result.append(str(ipaddress.IPv4Address(ctypes.string_at(item.address.sockaddr + 4, 4))))
			elif family == socket.AF_INET6:
				result.append(str(ipaddress.IPv6Address(ctypes.string_at(item.address.sockaddr + 8, 16))))
		node = item.next
	return tuple(result)


def _static_dns(guid: str) -> bool:
	for family in ("Tcpip", "Tcpip6"):
		try:
			with winreg.OpenKey(
				winreg.HKEY_LOCAL_MACHINE, rf"SYSTEM\CurrentControlSet\Services\{family}\Parameters\Interfaces\{guid}"
			) as key:
				if str(winreg.QueryValueEx(key, "NameServer")[0]).strip():
					return True
		except OSError:
			continue
	return False


def list_adapters() -> list[Adapter]:
	"""Return network adapters, connected ones with a gateway first."""
	size = wintypes.ULONG(32 * 1024)
	for _attempt in range(4):
		buffer = ctypes.create_string_buffer(size.value)
		# Skip anycast and multicast, include gateways.
		code = _iphlpapi.GetAdaptersAddresses(0, 0x2 | 0x4 | 0x80, None, buffer, ctypes.byref(size))
		if code != 111:
			break
	if code == 232:
		return []
	if code:
		raise WinMateError(_("Windows did not return the list of network adapters."), ctypes.FormatError(code))
	adapters: list[Adapter] = []
	node = ctypes.cast(buffer, ctypes.POINTER(_AdapterNode))
	while node:
		item = node.contents
		if item.ifType not in (24, 131):
			guid = item.adapterName.decode("ascii")
			speed = item.receiveSpeed if item.receiveSpeed < 2**63 else 0
			description = item.description or ""
			if "Wi-Fi Direct" in description:
				node = item.next
				continue
			adapters.append(
				Adapter(
					guid=guid,
					index=item.ifIndex or item.ipv6IfIndex,
					ipv6_index=item.ipv6IfIndex,
					name=item.friendlyName or "",
					description=description,
					kind=item.ifType,
					up=item.operStatus == _UP,
					speed=speed,
					addresses=_addresses(item.firstUnicast),
					gateways=_addresses(item.firstGateway),
					# Windows shows fec0:0:0:ffff:: placeholders when IPv6 has no DNS server.
					dns=tuple(address for address in _addresses(item.firstDns) if not address.startswith("fec0:")),
					static_dns=_static_dns(guid),
				)
			)
		node = item.next
	return sorted(adapters, key=lambda item: (not item.up, not item.gateways, not item.physical, item.name.lower()))


def ping(address: str, timeout_ms: int = 1500) -> int | None:
	"""Return the round trip time in milliseconds or None when there is no answer."""
	handle = _iphlpapi.IcmpCreateFile()
	if handle in (None, wintypes.HANDLE(-1).value):
		return None
	data = b"WinMate"
	reply = ctypes.create_string_buffer(ctypes.sizeof(_EchoReply) + len(data) + 64)
	try:
		target = int.from_bytes(ipaddress.IPv4Address(address).packed, "little")
		count = _iphlpapi.IcmpSendEcho(handle, target, data, len(data), None, reply, len(reply), timeout_ms)
		answer = _EchoReply.from_buffer(reply)
		return answer.roundTripTime if count and answer.status == 0 else None
	finally:
		_iphlpapi.IcmpCloseHandle(handle)


def _latency(address: str, job: Job) -> str:
	times = []
	for _attempt in range(3):
		job.check()
		times.append(ping(address))
	good = [value for value in times if value is not None]
	if not good:
		return _("no answer")
	text = _("{time} ms").format(time=round(sum(good) / len(good)))
	if len(good) < len(times):
		text += ", " + _("answers: {good} of {total}").format(good=len(good), total=len(times))
	return text


def summary(job: Job) -> str:
	"""Describe the connection and measure latency to the router and to the internet."""
	adapters = list_adapters()
	online = [item for item in adapters if item.up]
	lines: list[str] = []
	gateway = next((address for item in online for address in item.gateways if ":" not in address), None)
	if gateway:
		job.report(_("Checking the router..."), 30)
		lines.append(_("Router {address}: {latency}").format(address=gateway, latency=_latency(gateway, job)))
	else:
		lines.append(_("There is no connection to a router."))
	job.report(_("Checking the internet..."), 65)
	lines.append(_("Internet {address}: {latency}").format(address=PUBLIC_HOST, latency=_latency(PUBLIC_HOST, job)))
	for item in online:
		lines += ["", item.label()]
		if item.speed:
			lines.append(_("Link speed: {speed} Mbit/s").format(speed=round(item.speed / 1_000_000)))
		addresses = [address for address in item.addresses if not address.startswith("fe80:")]
		if addresses:
			lines.append(_("Addresses: {list}").format(list=", ".join(addresses)))
		if item.gateways:
			lines.append(_("Router: {list}").format(list=", ".join(item.gateways)))
		if item.dns:
			origin = _("set by hand") if item.static_dns else _("from the router")
			lines.append(_("DNS servers ({origin}): {list}").format(origin=origin, list=", ".join(item.dns)))
	offline = [item.name for item in adapters if not item.up and item.physical]
	if offline:
		lines += ["", _("Not connected: {list}").format(list=", ".join(offline))]
	return "\n".join(lines)


def set_dns(adapter: Adapter, profile: DnsProfile, job: Job) -> Outcome:
	"""Apply a DNS profile and verify the servers that Windows really uses.

	IPv6 servers are set too: otherwise Windows would go on asking the provider's IPv6 servers.
	"""
	servers = [check_ip(address) for address in profile.ipv4]
	if servers and adapter.ipv6_index:
		servers += [check_ip(address) for address in profile.ipv6]
	result = run_elevated("dns", {"action": "set", "index": adapter.index, "servers": servers}, job=job, timeout=60)
	current = next((item for item in list_adapters() if item.guid == adapter.guid), None)
	details = "\n".join(filter(None, [result.error, *result.log]))
	if current is not None:
		details = "\n".join(
			filter(None, [details, _("DNS servers now: {list}").format(list=", ".join(current.dns) or _("none"))])
		)
	applied = current is not None and (set(profile.ipv4) <= set(current.dns) if servers else not current.static_dns)
	if result.ok and applied:
		return Outcome(
			Status.OK, _("{adapter}: DNS is now {profile}.").format(adapter=adapter.name, profile=profile.name), details
		)
	return Outcome(Status.FAILED, _("{adapter}: DNS was not changed.").format(adapter=adapter.name), details)


class FlushNeedsAdmin(WinMateError):
	"""This edition or policy lets only administrators clear the DNS cache."""


def flush_dns(job: Job) -> Outcome:
	result = process.run(system_executable("ipconfig.exe"), ["/flushdns"], job=job, timeout=20, encoding="oem")
	if result.exit_code == 0:
		return Outcome(Status.OK, _("The DNS cache has been cleared."))
	raise FlushNeedsAdmin(_("Windows allows only an administrator to clear the DNS cache."), result.output)


def flush_dns_elevated(job: Job) -> Outcome:
	result = run_elevated("dns", {"action": "flush"}, job=job, timeout=60)
	if result.ok:
		return Outcome(Status.OK, _("The DNS cache has been cleared."))
	return Outcome(Status.FAILED, _("The DNS cache was not cleared."), result.error)


def reset_stack(job: Job) -> Outcome:
	"""Reset Winsock and TCP/IP."""
	result = run_elevated("netreset", {}, job=job, timeout=120)
	if not result.ok:
		return Outcome(Status.FAILED, _("The network was not reset."), result.error)
	winsock, ip = result.data.get("winsock"), result.data.get("ip")
	details = _("Winsock code: {winsock}. TCP/IP code: {ip}.").format(winsock=winsock, ip=ip)
	if winsock == 0:
		# "netsh int ip reset" returns 1 on healthy systems because of one protected registry key.
		return Outcome(
			Status.OK, _("The network has been reset. Restart Windows to finish."), details, reboot_required=True
		)
	return Outcome(Status.FAILED, _("The network was not reset completely."), details, code=winsock)
