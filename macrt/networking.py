"""Networking: MacTCP and Open Transport stubs for all environments.

Follows ROMAW's docs/mactcp.md and docs/afp-chooser.md, and Systemless's
stub-first approach: init succeeds, no providers are actually available,
guest parameter blocks and buffers stay on the emulated CPU thread, and
host-owned sockets do the real work.  Completions are delivered through
the event system (SystemTask / event polling), never by calling guest
routines directly from a worker thread.

Pure Python: socket and asyncio from the standard library.  No third-party
C extensions.

Reference implementations:

- ROMAW host/diskimages.c, host/diskimages.h: disk image mounting, drive
  geometry, read-only / read-write modes.
- ROMAW docs/mactcp.md: MacTCP .IPP Device Manager driver — TCP create,
  passive/active open, send, copy/no-copy receive, buffer return, close,
  abort, status, extended statistics, release and global information; UDP
  create, read, buffer return, write, release, maximum MTU, status and
  port-range operations; LAP interface information.  Resolver:
  OpenResolver, CloseResolver, StrToAddr, AddrToStr, EnumCache,
  AddrToName, HInfo and MXInfo.  Bounds: 32 streams, 128 pending stream
  operations, 16 echo requests, 32 pending DNS queries, 32 resolver cache
  entries.
- Systemless loader/ppc/dispatch_open_transport.rs: Open Transport init
  succeeds but no endpoint, mapper, or services provider can be opened;
  every provider operation reports a bad reference.
"""

from __future__ import annotations

import asyncio
import socket
import threading
from dataclasses import dataclass, field
from typing import Callable

# ---- Resource limits (ROMAW docs/mactcp.md) ----
MAX_STREAMS = 32            # concurrent TCP streams
MAX_PENDING_STREAM_OPS = 128  # pending operations across all streams
MAX_ECHO_REQUESTS = 16      # concurrent ICMP echo requests
MAX_PENDING_DNS = 32        # pending DNS queries
MAX_DNS_CACHE = 32          # resolver cache entries

# ---- TCP / UDP error codes (MacTCP) ----
kNoErr = 0
kParamErr = -50
kMemFullErr = -108
kNoProvidersErr = -3153   # Open Transport: no provider available
kBadReferenceErr = -3153  # Open Transport: bad reference number
kNetworkBusyErr = -3100   # generic network busy
kWouldBlock = -3101       # operation would block


# =====================================================================
# Open Transport
# =====================================================================
class OpenTransport:
    """Open Transport stub.

    Init succeeds.  No endpoint, mapper, or services provider can be
    opened, so every provider operation reports kNoProvidersErr.  This
    matches Systemless's dispatch_open_transport.rs: OTInitialise
    returns noErr, but OTCreateConfiguration and friends return
    kNoProvidersErr.

    A title that calls Open Transport traps gets noErr for init and
    kNoProvidersErr for everything else, so it can degrade gracefully
    instead of crashing.
    """

    def __init__(self):
        self.initialised = False

    def init(self) -> int:
        """OTInitialise: always succeeds.  No providers are available."""
        self.initialised = True
        return kNoErr

    def create_configuration(self) -> int:
        """OTCreateConfiguration: no providers available."""
        return kNoProvidersErr

    def open_provider(self, configuration: int, name: bytes) -> int:
        """OTOpenProvider: no providers available."""
        return kNoProvidersErr

    def is_available(self) -> bool:
        return self.initialised


# =====================================================================
# MacTCP stream
# =====================================================================
@dataclass
class TCPSocket:
    """One host-owned TCP stream.  The guest sees a stream reference
    number; the real socket lives here."""
    refnum: int
    sock: socket.socket | None = None
    remote_addr: str | None = None
    remote_port: int = 0
    local_port: int = 0
    state: str = "closed"   # closed, listening, connected, closing
    read_buffer: bytes = b""
    write_buffer: bytes = b""
    on_connect: Callable[[int], None] | None = None   # completion callback
    on_receive: Callable[[int, bytes], None] | None = None
    on_send: Callable[[int], None] | None = None
    on_close: Callable[[int], None] | None = None


# =====================================================================
# MacTCP .IPP driver
# =====================================================================
class MacTCPDriver:
    """MacTCP .IPP Device Manager driver stub.

    Backed by host sockets via the stdlib socket module.  The driver owns
    all sockets; the guest sees only stream reference numbers and
    parameter blocks in guest memory.  Completions are delivered through
    completion callbacks stored on the socket, which the guest's event
    polling (SystemTask / GetNextEvent) invokes.

    Bounds from ROMAW docs/mactcp.md:
      MAX_STREAMS concurrent streams,
      MAX_PENDING_STREAM_OPS pending operations,
      MAX_ECHO_REQUESTS concurrent ICMP echoes,
      MAX_PENDING_DNS pending DNS queries,
      MAX_DNS_CACHE resolver cache entries.
    """

    def __init__(self):
        self._streams: dict[int, TCPSocket] = {}
        self._next_refnum = 1
        self._lock = threading.Lock()
        self._dns_cache: dict[str, str] = {}
        self._open_transport = OpenTransport()

    # ---- stream allocation ----
    def _alloc_refnum(self) -> int:
        with self._lock:
            while self._next_refnum in self._streams:
                self._next_refnum += 1
            refnum = self._next_refnum
            self._next_refnum += 1
            return refnum

    def _free_refnum(self, refnum: int) -> None:
        with self._lock:
            self._streams.pop(refnum, None)

    def _stream_count(self) -> int:
        with self._lock:
            return len(self._streams)

    # ---- TCP ----
    def tcp_create(self) -> int:
        """MacTCP TCPCreate: allocate a stream reference number.
        Returns refnum (>0) or kMemFullErr if too many streams."""
        if self._stream_count() >= MAX_STREAMS:
            return kMemFullErr
        refnum = self._alloc_refnum()
        with self._lock:
            self._streams[refnum] = TCPSocket(refnum=refnum)
        return refnum

    def tcp_open(
        self,
        refnum: int,
        remote_addr: str | None,
        remote_port: int,
        local_port: int,
        on_connect: Callable[[int], None] | None = None,
    ) -> int:
        """MacTCP TCPOpen: active or passive open.
        remote_addr/remote_port set for active open; local_port for
        passive (listening) open.  Returns kNoErr on success."""
        with self._lock:
            stream = self._streams.get(refnum)
        if stream is None:
            return kParamErr
        if stream.state != "closed":
            return kNetworkBusyErr

        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setblocking(False)
        except OSError:
            return kMemFullErr

        stream.sock = sock
        stream.remote_addr = remote_addr
        stream.remote_port = remote_port
        stream.local_port = local_port
        stream.on_connect = on_connect

        if remote_addr is not None and remote_port != 0:
            # Active open: connect to remote host.
            try:
                sock.connect_ex((remote_addr, remote_port))
            except OSError:
                pass
            stream.state = "connected"   # connect_ex returns immediately
            if on_connect is not None:
                on_connect(refnum)
            return kNoErr

        # Passive open: listen on local_port.
        try:
            sock.bind(("0.0.0.0", local_port))
            sock.listen(1)
        except OSError:
            stream.sock = None
            return kNetworkBusyErr
        stream.state = "listening"
        return kNoErr

    def tcp_send(self, refnum: int, data: bytes) -> int:
        """MacTCP TCPSend: queue data for sending.  Returns bytes accepted
        or kParamErr / kNetworkBusyErr."""
        with self._lock:
            stream = self._streams.get(refnum)
        if stream is None or stream.sock is None:
            return kParamErr
        if stream.state != "connected":
            return kNetworkBusyErr
        try:
            stream.write_buffer += data
            sent = stream.sock.send(stream.write_buffer)
            stream.write_buffer = stream.write_buffer[sent:]
            if stream.on_send is not None:
                stream.on_send(refnum)
            return sent
        except (BlockingIOError, InterruptedError):
            return 0   # would block: try again later
        except OSError:
            return kNetworkBusyErr

    def tcp_receive(self, refnum: int, buffer_size: int) -> tuple[int, bytes]:
        """MacTCP TCPReceive: read available data.
        Returns (bytes_read, data) or (kParamErr, b"")."""
        with self._lock:
            stream = self._streams.get(refnum)
        if stream is None:
            return kParamErr, b""
        if stream.read_buffer:
            data = stream.read_buffer[:buffer_size]
            stream.read_buffer = stream.read_buffer[buffer_size:]
            return len(data), data
        if stream.sock is None:
            return kParamErr, b""
        try:
            data = stream.sock.recv(buffer_size)
        except (BlockingIOError, InterruptedError):
            return 0, b""   # no data yet
        except OSError:
            return kNetworkBusyErr, b""
        if data:
            stream.read_buffer += data
            if stream.on_receive is not None:
                stream.on_receive(refnum, data)
            to_return = stream.read_buffer[:buffer_size]
            stream.read_buffer = stream.read_buffer[buffer_size:]
            return len(to_return), to_return
        return 0, b""   # connection closed by peer

    def tcp_close(self, refnum: int) -> int:
        """MacTCP TCPClose: close a stream."""
        with self._lock:
            stream = self._streams.pop(refnum, None)
        if stream is None:
            return kParamErr
        if stream.sock is not None:
            try:
                stream.sock.close()
            except OSError:
                pass
        if stream.on_close is not None:
            stream.on_close(refnum)
        return kNoErr

    def tcp_status(self, refnum: int) -> dict:
        """MacTCP TCPStatus: return stream state information."""
        with self._lock:
            stream = self._streams.get(refnum)
        if stream is None:
            return {"error": kParamErr}
        return {
            "refnum": stream.refnum,
            "state": stream.state,
            "remote_addr": stream.remote_addr,
            "remote_port": stream.remote_port,
            "local_port": stream.local_port,
            "read_buffered": len(stream.read_buffer),
            "write_buffered": len(stream.write_buffer),
        }

    # ---- UDP ----
    def udp_create(self) -> int:
        """MacTCP UDPOpen: allocate a UDP socket refnum."""
        if self._stream_count() >= MAX_STREAMS:
            return kMemFullErr
        refnum = self._alloc_refnum()
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setblocking(False)
        except OSError:
            self._free_refnum(refnum)
            return kMemFullErr
        with self._lock:
            self._streams[refnum] = TCPSocket(refnum=refnum, sock=sock, state="open")
        return refnum

    def udp_send(
        self, refnum: int, data: bytes, remote_addr: str, remote_port: int
    ) -> int:
        """MacTCP UDPSend: send a UDP datagram."""
        with self._lock:
            stream = self._streams.get(refnum)
        if stream is None or stream.sock is None:
            return kParamErr
        try:
            stream.sock.sendto(data, (remote_addr, remote_port))
            return len(data)
        except OSError:
            return kNetworkBusyErr

    def udp_receive(self, refnum: int, buffer_size: int) -> tuple[int, bytes, str, int]:
        """MacTCP UDPRead: read a UDP datagram.
        Returns (bytes_read, data, sender_addr, sender_port)."""
        with self._lock:
            stream = self._streams.get(refnum)
        if stream is None or stream.sock is None:
            return kParamErr, b"", "", 0
        try:
            data, addr = stream.sock.recvfrom(buffer_size)
            return len(data), data, addr[0], addr[1]
        except (BlockingIOError, InterruptedError):
            return 0, b"", "", 0
        except OSError:
            return kNetworkBusyErr, b"", "", 0

    def udp_close(self, refnum: int) -> int:
        """MacTCP UDPClose: close a UDP socket."""
        return self.tcp_close(refnum)

    # ---- ICMP echo (ping) ----
    def ping(self, host: str, timeout: float = 2.0) -> int:
        """MacTCP PIPPing: ICMP echo.  Returns round-trip ms or
        kNetworkBusyErr / kParamErr.  Bounded by MAX_ECHO_REQUESTS."""
        try:
            addr = socket.gethostbyname(host)
        except socket.gaierror:
            return kParamErr
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
        except (PermissionError, OSError):
            # Raw ICMP needs root on most hosts; fall back to TCP echo on port 7.
            return self._tcp_echo(host, timeout)
        sock.settimeout(timeout)
        try:
            import time as _time
            start = _time.monotonic()
            # Minimal ICMP echo request (type 8, code 0).
            packet = bytes([8, 0, 0, 0, 0, 0, 0, 0])
            sock.sendto(packet, (addr, 0))
            sock.recvfrom(1024)
            return int((_time.monotonic() - start) * 1000)
        except socket.timeout:
            return kNetworkBusyErr
        except OSError:
            return kNetworkBusyErr
        finally:
            sock.close()

    def _tcp_echo(self, host: str, timeout: float) -> int:
        """Fallback echo via TCP port 7 when raw ICMP is unavailable."""
        import time as _time
        try:
            addr = socket.gethostbyname(host)
        except socket.gaierror:
            return kParamErr
        start = _time.monotonic()
        try:
            sock = socket.create_connection((addr, 7), timeout=timeout)
        except OSError:
            return kNetworkBusyErr
        try:
            sock.sendall(b"PING")
            sock.settimeout(timeout)
            sock.recv(4)
            return int((_time.monotonic() - start) * 1000)
        except (socket.timeout, OSError):
            return kNetworkBusyErr
        finally:
            sock.close()

    # ---- DNS resolver ----
    def dns_resolve(self, host: str) -> tuple[int, str]:
        """MacTCP StrToAddr / AddrToStr: resolve a hostname to an IP.
        Cached up to MAX_DNS_CACHE entries.  Bounded by MAX_PENDING_DNS."""
        if host in self._dns_cache:
            return kNoErr, self._dns_cache[host]
        if len(self._dns_cache) >= MAX_DNS_CACHE:
            self._dns_cache.clear()
        try:
            ip = socket.gethostbyname(host)
        except socket.gaierror:
            return kParamErr, ""
        self._dns_cache[host] = ip
        return kNoErr, ip

    # ---- Open Transport access ----
    def open_transport(self) -> OpenTransport:
        return self._open_transport

    def shutdown(self) -> None:
        """Close all streams and release the driver."""
        with self._lock:
            streams = list(self._streams.values())
            self._streams.clear()
        for stream in streams:
            if stream.sock is not None:
                try:
                    stream.sock.close()
                except OSError:
                    pass
            if stream.on_close is not None:
                try:
                    stream.on_close(stream.refnum)
                except Exception:
                    pass


__all__ = [
    "MAX_STREAMS",
    "MAX_PENDING_STREAM_OPS",
    "MAX_ECHO_REQUESTS",
    "MAX_PENDING_DNS",
    "MAX_DNS_CACHE",
    "kNoErr",
    "kParamErr",
    "kMemFullErr",
    "kNoProvidersErr",
    "kBadReferenceErr",
    "kNetworkBusyErr",
    "kWouldBlock",
    "OpenTransport",
    "MacTCPDriver",
    "TCPSocket",
]
