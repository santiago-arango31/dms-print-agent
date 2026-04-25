"""
scanner.py — Standalone network printer scanner for the WMS Print Agent.

Discovery strategy (both run in parallel):
  Phase 1 — mDNS/Bonjour: finds printers that advertise themselves
             (_ipp._tcp, _printer._tcp, _pdl-datastream._tcp).
             Works even with Wi-Fi AP client isolation.
             macOS: delegates to native dns-sd subprocess (avoids conflict
             with the system mDNSResponder daemon on UDP 5353).
             Linux: uses the Python zeroconf library.
  Phase 2 — TCP scan: probes ports 9100 (ZPL), 631 (IPP), 515 (LPD)
             across the full local subnet (real CIDR from interface netmask,
             never a hardcoded /24).

Results from both phases are merged; mDNS wins on metadata when the same
(host, port) is found by both methods.
"""

import asyncio
import ipaddress
import re
import socket
import sys
from typing import Optional

import netifaces


# ── Subnet detection ─────────────────────────────────────────────────────────

def detect_local_subnet() -> str:
    """Detect the machine's local subnet using the real interface netmask."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
    finally:
        s.close()

    for iface in netifaces.interfaces():
        for addr in netifaces.ifaddresses(iface).get(netifaces.AF_INET, []):
            if addr.get("addr") == local_ip:
                netmask = addr.get("netmask", "255.255.255.0")
                network = ipaddress.IPv4Network(f"{local_ip}/{netmask}", strict=False)
                return str(network)

    # Fallback: /24 derived from first 3 octets
    return f"{'.'.join(local_ip.split('.')[:3])}.0/24"


def generate_ip_range(subnet: str) -> list:
    return [str(ip) for ip in ipaddress.IPv4Network(subnet, strict=False).hosts()]


# ── mDNS discovery (Phase 1) ──────────────────────────────────────────────────

_MDNS_SERVICE_TYPES = [
    "_ipp._tcp",
    "_printer._tcp",
    "_pdl-datastream._tcp",
]


async def _run_dns_sd(*args: str, timeout: float) -> list:
    """Run dns-sd with given args; return stdout lines collected until timeout."""
    proc = await asyncio.create_subprocess_exec(
        "dns-sd", *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    lines: list = []
    try:
        async def _collect():
            async for raw in proc.stdout:
                lines.append(raw.decode("utf-8", errors="ignore").rstrip())
        await asyncio.wait_for(_collect(), timeout=timeout)
    except asyncio.TimeoutError:
        pass
    finally:
        try:
            proc.kill()
        except Exception:
            pass
        await proc.wait()
    return lines


def _parse_txt_props(line: str) -> dict:
    """
    Parse a dns-sd TXT-record line like:
      txtvers=1 ty=HP\ LaserJet\ MFP\ E62555 usb_MFG=Hewlett-Packard pdl=...
    Returns a dict of key→value.  Handles \032 and backslash-space escaping.
    """
    # Normalise escape sequences before parsing
    normalized = line.strip().replace("\\032", " ")

    # Extract 'ty' first (value may contain spaces before the next key)
    props: dict = {}
    ty_m = re.search(r"\bty=(.+?)(?:\s+[A-Za-z_][\w.-]*=|$)", normalized)
    if ty_m:
        props["ty"] = ty_m.group(1).replace("\\ ", " ").strip()

    # Extract remaining simple key=value tokens (no embedded spaces)
    for token in normalized.split():
        if "=" in token:
            k, _, v = token.partition("=")
            k = k.strip()
            if k and k not in props:
                props[k] = v.replace("\\ ", " ").strip()
    return props


async def _lookup_service(name: str, stype: str, lookup_time: float) -> Optional[dict]:
    """Resolve a discovered mDNS service to a printer dict via dns-sd -L / -G."""
    # Step 1: get hostname + port + TXT props
    lines = await _run_dns_sd("-L", name, stype, "local.", timeout=lookup_time)
    hostname = None
    port = None
    props: dict = {}
    for line in lines:
        m = re.search(r"can be reached at (\S+):(\d+)", line)
        if m:
            hostname = m.group(1).rstrip(".")
            port = int(m.group(2))
        elif "=" in line and not line.startswith("DATE"):
            props.update(_parse_txt_props(line))

    if not hostname or not port:
        return None

    # Step 2: resolve hostname to IPv4
    rlines = await _run_dns_sd("-G", "v4", hostname + ".", timeout=lookup_time)
    ip = None
    for line in rlines:
        m = re.search(r"\s(\d{1,3}(?:\.\d{1,3}){3})\s", line)
        if m:
            ip = m.group(1)
            break

    if not ip:
        return None

    pdl = props.get("pdl", "")
    if pdl:
        # PDL field is available: use it to determine type precisely
        is_zpl = "zpl" in pdl.lower()
    else:
        # No PDL info: raw datastream service is assumed ZPL (Zebra default)
        is_zpl = stype == "_pdl-datastream._tcp"
    manufacturer = props.get("usb_MFG", props.get("mfg", None))
    model = props.get("ty", None)

    return {
        "host": ip,
        "port": port,
        "printer_type": "zpl" if is_zpl else "ipp",
        "protocol": "zpl" if is_zpl else "ipp",
        "name": model or name,
        "model": model,
        "manufacturer": manufacturer,
        "firmware": None,
        "status": "online",
        "discovery_method": "mdns",
        "already_registered": False,
    }


async def _mdns_discover_darwin(timeout: float) -> list:
    """
    mDNS discovery via native dns-sd (macOS).
    Uses the system Bonjour daemon — avoids conflict with mDNSResponder on
    UDP 5353 that prevents pure-Python zeroconf from working on macOS.
    """
    browse_time = timeout * 0.45
    lookup_time = timeout * 0.35

    # Browse all service types in parallel
    browse_tasks = [
        _run_dns_sd("-B", stype, "local.", timeout=browse_time)
        for stype in _MDNS_SERVICE_TYPES
    ]
    browse_results = await asyncio.gather(*browse_tasks)

    # Parse service names from browse output
    # Line format: "HH:MM:SS.ms  Add  Flags  if  Domain  ServiceType.  Instance Name"
    services: list = []
    for stype, lines in zip(_MDNS_SERVICE_TYPES, browse_results):
        for line in lines:
            m = re.search(r"\bAdd\b.+?local\.\s+\S+\s+(.+)$", line)
            if m:
                services.append((m.group(1).strip(), stype))

    if not services:
        return []

    # Resolve all services in parallel
    lookup_tasks = [_lookup_service(name, stype, lookup_time) for name, stype in services]
    results = await asyncio.gather(*lookup_tasks)

    found: dict = {}
    for r in results:
        if r:
            found[(r["host"], r["port"])] = r
    return list(found.values())


async def _mdns_discover_zeroconf(timeout: float) -> list:
    """mDNS discovery via Python zeroconf library (Linux / non-macOS)."""
    from zeroconf import ServiceBrowser, Zeroconf

    found: dict = {}

    class _Listener:
        def add_service(self, zc, type_, name):
            info = zc.get_service_info(type_, name, timeout=2000)
            if not info or not info.addresses:
                return
            host = socket.inet_ntoa(info.addresses[0])
            port = info.port
            props = {
                (k.decode() if isinstance(k, bytes) else k): (
                    v.decode("utf-8", errors="ignore") if isinstance(v, bytes) else v
                )
                for k, v in (info.properties or {}).items()
            }
            pdl = props.get("pdl", "")
            is_zpl = "zpl" in pdl.lower() or type_ == "_pdl-datastream._tcp.local."
            manufacturer = props.get("usb_MFG", props.get("mfg", None))
            model = props.get("ty", None)
            found[(host, port)] = {
                "host": host,
                "port": port,
                "printer_type": "zpl" if is_zpl else "ipp",
                "protocol": "zpl" if is_zpl else "ipp",
                "name": model or name.split(".")[0],
                "model": model,
                "manufacturer": manufacturer,
                "firmware": None,
                "status": "online",
                "discovery_method": "mdns",
                "already_registered": False,
            }

        def remove_service(self, zc, type_, name): pass
        def update_service(self, zc, type_, name): pass

    def _browse_sync():
        zc = Zeroconf()
        browser = ServiceBrowser(  # noqa: F841
            zc,
            [f"{t}.local." for t in _MDNS_SERVICE_TYPES],
            _Listener(),
        )
        import time
        time.sleep(timeout)
        zc.close()
        return list(found.values())

    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, _browse_sync)


async def _mdns_discover(timeout: float = 4.0) -> list:
    """Discover printers via mDNS. Dispatches to native dns-sd on macOS."""
    if sys.platform == "darwin":
        return await _mdns_discover_darwin(timeout)
    return await _mdns_discover_zeroconf(timeout)


# ── TCP port scan (Phase 2) ───────────────────────────────────────────────────

_DEFAULT_SCAN_PORTS = [9100]
_ALL_SCAN_PORTS = [9100, 631, 515]


async def _probe_port(
    ip: str, port: int, semaphore: asyncio.Semaphore, timeout: float
) -> Optional[tuple]:
    """TCP connect to (ip, port). Returns (ip, port) on success, None otherwise."""
    async with semaphore:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(ip, port), timeout=timeout
            )
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
            except Exception:
                pass
            return (ip, port)
        except (TimeoutError, asyncio.TimeoutError, ConnectionRefusedError, OSError):
            return None


async def _get_zebra_info(host: str) -> Optional[dict]:
    """Send ~HI to port 9100 and parse the Zebra comma-separated response."""
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, 9100), timeout=2.0
        )
        writer.write(b"~HI\r\n")
        await writer.drain()
        data = await asyncio.wait_for(reader.read(512), timeout=2.0)
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
        except Exception:
            pass
        response = data.decode("utf-8", errors="ignore").strip()
        response = "".join(c for c in response if c.isprintable() or c == ",")
        if response:
            parts = [p.strip() for p in response.split(",")]
            model = parts[0].strip() if parts else None
            if model:
                return {
                    "manufacturer": "Zebra",
                    "model": model,
                    "name": f"Zebra {model}",
                    "firmware": parts[1] if len(parts) > 1 else None,
                }
    except Exception:
        pass
    return None


async def _tcp_scan(
    subnet: Optional[str],
    timeout: float,
    concurrency: int,
    scan_all_ports: bool = False,
) -> list:
    """Scan the local subnet for printers. Default: port 9100 only (ZPL)."""
    effective_subnet = subnet or detect_local_subnet()
    ips = generate_ip_range(effective_subnet)
    ports = _ALL_SCAN_PORTS if scan_all_ports else _DEFAULT_SCAN_PORTS

    semaphore = asyncio.Semaphore(concurrency)
    tasks = [
        _probe_port(ip, port, semaphore, timeout)
        for ip in ips
        for port in ports
    ]
    results = await asyncio.gather(*tasks)
    found_ports = [r for r in results if r is not None]

    enriched = []
    for (ip, port) in found_ports:
        if port == 9100:
            entry = {
                "host": ip, "port": 9100, "printer_type": "zpl", "protocol": "zpl",
                "status": "online", "name": f"Printer at {ip}", "model": None,
                "manufacturer": None, "firmware": None,
                "discovery_method": "tcp_scan", "already_registered": False,
            }
            info = await _get_zebra_info(ip)
            if info:
                entry.update(info)
            enriched.append(entry)
        elif port == 631:
            enriched.append({
                "host": ip, "port": 631, "printer_type": "ipp", "protocol": "ipp",
                "status": "online", "name": f"Printer at {ip}:631", "model": None,
                "manufacturer": None, "firmware": None,
                "discovery_method": "tcp_scan", "already_registered": False,
            })
        elif port == 515:
            enriched.append({
                "host": ip, "port": 515, "printer_type": "lpd", "protocol": "lpd",
                "status": "online", "name": f"Printer at {ip}:515", "model": None,
                "manufacturer": None, "firmware": None,
                "discovery_method": "tcp_scan", "already_registered": False,
            })
    return enriched


# ── Main discover function ────────────────────────────────────────────────────

async def discover_printers(
    subnet: Optional[str] = None,
    timeout: float = 1.5,
    concurrency: int = 100,
    mdns_timeout: float = 4.0,
    scan_all_ports: bool = False,
) -> list:
    """
    Discover all network printers (label printers and regular printers).

    Runs two phases in parallel:
      - mDNS/Bonjour: instant discovery for advertising printers; works even
        with Wi-Fi AP client isolation (multicast bypasses it).
      - TCP scan: port 9100 by default (ZPL). Pass scan_all_ports=True to
        also probe 631 (IPP) and 515 (LPD).

    Results are merged by (host, port); mDNS wins on metadata when both
    phases find the same device.

    Args:
        subnet:         CIDR like "192.168.1.0/24", or None to auto-detect.
        timeout:        Per-IP TCP connect timeout in seconds.
        concurrency:    Max simultaneous TCP probes.
        mdns_timeout:   Seconds to listen for mDNS announcements.
        scan_all_ports: Also scan ports 631 (IPP) and 515 (LPD).
    """
    mdns_task = asyncio.create_task(_mdns_discover(mdns_timeout))
    tcp_task = asyncio.create_task(_tcp_scan(subnet, timeout, concurrency, scan_all_ports))

    mdns_results, tcp_results = await asyncio.gather(mdns_task, tcp_task)

    # TCP result first, mDNS overwrites with richer metadata on collision
    registry: dict = {}
    for p in tcp_results:
        registry[(p["host"], p["port"])] = p
    for p in mdns_results:
        registry[(p["host"], p["port"])] = p

    return list(registry.values())
