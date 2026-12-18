"""Open Transport endpoint management, backed by host sockets.

Open Transport (OT) is Mac OS 8/9's networking API.  Apps open endpoints,
bind them to addresses, connect/listen/accept, then send and receive over
them; async completion arrives through an installed notifier UPP.

macrt supports two looks, exactly as for the Appearance Manager:

  * ``default`` -- no network provider: every OT call returns noErr but
    no endpoint can actually be opened, so networked titles degrade
    gracefully instead of crashing.  This is what 68k models (System 7,
    no Open Transport) see.
  * ``transport`` -- Open Transport present: endpoints open, bind,
    connect, send and receive through host sockets (a dummy Ethernet
    port backed by the host).  PPC models (Mac OS 8/9) report this.

The guest sees opaque endpoint references (integer handles) and address
blocks in guest memory; the real sockets live here on the host.  Notifier
callbacks are delivered by invoking the guest's notifier UPP through
CallUniversalProc, scheduled on the main runner thread so no guest code
runs from a worker thread.

Reference: Inside Macintosh: Networking with Open Transport.
"""

from __future__ import annotations

import socket
import threading
from dataclasses import dataclass, field
from typing import Callable

from .networking import kNoErr, kParamErr, kMemFullErr, kNoProvidersErr, \
    kNetworkBusyErr, kWouldBlock

# Open Transport result codes (OSStatus / OSErr, negative = error).
kOTNoError = 0
kOTNoProviderErr = -3153
kOTBadReferenceErr = -3153
kOTOutOfMemoryErr = -3152
kOTAddressBusyErr = -3145
kOTAddressNotAvailableErr = -3144
kOTIllegalAddressErr = -3143
kOTNotSupportedErr = -3142
kOTEndpointBusyErr = -3141
kOTOverflowErr = -3140
kOTProtocolErr = -3139
kOTLookErr = -3138
kOTReleaseErr = -3137
kOTNoDisconnectErr = -3136
kOTNoDataErr = -3135
kOTEventDisabledErr = -3134
kOTFlowErr = -3133
kOTStateChangeErr = -3132
kOTStructureTypeErr = -3131
kOTBadNameErr = -3130
kOTBadQueueErr = -3129
kOTBadOptionErr = -3128
kOTAccessErr = -3127
kOTBadEventErr = -3126
kOTBadAddressErr = -3125
kOTBurstModeErr = -3124
kOTNoEthernetAddressErr = -3123
kOTDeviceNotFoundErr = -3122

# Async event codes delivered to notifiers.
T_LISTEN = 1
T_CONNECT = 2
T_DATA = 3
T_DISCONNECT = 4
T_ORDREL = 5
T_ERROR = 6
T_EXDATA = 7


@dataclass
class OTInetAddress:
    """An Internet address as Open Transport lays it out in guest memory.

    struct OTInetAddress {
        unsigned long fAddress;   // IPv4, network byte order
        unsigned short fPort;
        unsigned char fFill[8];   // reserved
    };
    Size 16 bytes.
    """

    address: int = 0      # IPv4, host byte order
    port: int = 0

    def pack(self) -> bytes:
        import struct as _st
        return _st.pack(">IH", self.address & 0xFFFFFFFF, self.port) + b"\0" * 8

    @staticmethod
    def unpack(data: bytes) -> "OTInetAddress":
        import struct as _st
        if len(data) < 6:
            return OTInetAddress()
        address, port = _st.unpack(">IH", data[:6])
        return OTInetAddress(address=address, port=port)

    def host_port(self) -> tuple[str, int]:
        import socket as _s
        try:
            host = _s.inet_ntoa(_st.pack(">I", self.address))
        except Exception:
            host = "0.0.0.0"
        return host, self.port


@dataclass
class OTEndpoint:
    """One Open Transport endpoint, backed by a host socket."""

    handle: int
    state: str = "closed"       # closed, bound, connecting, connected, listening, disconnecting
    sock: socket.socket | None = None
    remote: tuple[str, int] | None = None
    local: tuple[str, int] | None = None
    notifier_upp: int = 0       # guest routine descriptor for the notifier
    notifier_context: int = 0   # context passed to the notifier
    provider_flags: int = 0     # asynchronous/synchronous, blocking/non-blocking
    read_buffer: bytes = b""
    write_buffer: bytes = b""
    pending_connect: bool = False   # an async connect is in flight


class OTDriver:
    """Open Transport driver: endpoint registry and inet address resolution.

    Bound to one Runner; endpoints are integer handles allocated here.
    Host sockets do the real I/O.  Notifier callbacks invoke guest UPPs
    through call_ppc_routine, scheduled on the runner thread.
    """

    def __init__(self, runner):
        self.runner = runner
        self._endpoints: dict[int, OTEndpoint] = {}
        self._next_handle = 1
        self._lock = threading.Lock()
        self._configurations: dict[int, dict] = {}
        self._next_config = 1
        self._initialized = False

    # ---- endpoint allocation ----
    def _alloc_handle(self) -> int:
        with self._lock:
            handle = self._next_handle
            self._next_handle += 1
            while handle in self._endpoints:
                handle = self._next_handle
                self._next_handle += 1
            return handle

    def _new_endpoint(self) -> OTEndpoint:
        handle = self._alloc_handle()
        ep = OTEndpoint(handle=handle)
        self._endpoints[handle] = ep
        return ep

    def _free_endpoint(self, handle: int) -> OTEndpoint | None:
        with self._lock:
            return self._endpoints.pop(handle, None)

    def _get_endpoint(self, handle: int) -> OTEndpoint | None:
        return self._endpoints.get(handle)

    # ---- init / config ----
    def init(self) -> int:
        """OTInitialise: always succeeds."""
        self._initialized = True
        return kOTNoError

    def create_configuration(self) -> int:
        """OTCreateConfiguration: return a dummy configuration ref."""
        cid = self._next_config
        self._next_config += 1
        self._configurations[cid] = {}
        return cid

    def destroy_configuration(self, config_id: int) -> int:
        self._configurations.pop(config_id, None)
        return kOTNoError

    def set_attribute_value(self, config_id: int, attribute: int,
                            value: int, size: int) -> int:
        self._configurations.setdefault(config_id, {})[attribute] = value
        return kOTNoError

    def open_configurations_db(self) -> int:
        return self.create_configuration()

    def close_configurations_db(self, db_id: int) -> int:
        return self.destroy_configuration(db_id)

    def get_active_config_id(self) -> int:
        return 1

    # ---- endpoint open / close ----
    def open_endpoint(self, config: int, name: bytes, flags: int,
                      out_endpoint_ref: int) -> int:
        """OTOpenEndpoint: allocate an endpoint and write its ref out."""
        ep = self._new_endpoint()
        if out_endpoint_ref:
            self.runner.mem.w32(out_endpoint_ref, ep.handle)
        return kOTNoError

    def close_provider(self, handle: int) -> int:
        ep = self._free_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        if ep.sock is not None:
            try:
                ep.sock.close()
            except OSError:
                pass
        return kOTNoError

    # ---- bind / unbind ----
    def bind(self, handle: int, address: OTInetAddress,
             addr_len: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        if ep.state != "closed":
            return kOTEndpointBusyErr
        host, port = address.host_port()
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setblocking(False)
            if port != 0:
                # Passive bind: bind the local port; listen() starts accepting.
                sock.bind(("0.0.0.0", port))
                ep.state = "bound"
            else:
                ep.state = "bound"
            ep.sock = sock
            ep.local = ("0.0.0.0", port)
            return kOTNoError
        except OSError:
            return kOTAddressBusyErr

    def unbind(self, handle: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        ep.state = "closed"
        if ep.sock is not None:
            try:
                ep.sock.close()
            except OSError:
                pass
            ep.sock = None
        ep.remote = None
        ep.local = None
        return kOTNoError

    # ---- connect / listen / accept ----
    def connect(self, handle: int, address: OTInetAddress,
                addr_len: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        if ep.state not in ("closed", "bound", "connected"):
            return kOTEndpointBusyErr
        host, port = address.host_port()
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setblocking(False)
            ep.sock = sock
            ep.remote = (host, port)
            ep.state = "connecting"
            ep.pending_connect = True
            try:
                sock.connect_ex((host, port))
            except OSError:
                pass
            # Report completion asynchronously via the notifier.
            self._notify(handle, T_CONNECT, kOTNoError)
            return kOTNoError
        except OSError:
            return kOTAddressBusyErr

    def listen(self, handle: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        if ep.state != "bound":
            return kOTEndpointBusyErr
        ep.state = "listening"
        if ep.sock is not None:
            try:
                ep.sock.listen(1)
            except OSError:
                pass
        return kOTNoError

    def accept(self, handle: int, out_new_endpoint_ref: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None or ep.state != "listening" or ep.sock is None:
            return kOTBadReferenceErr
        try:
            conn, addr = ep.sock.accept()
        except (BlockingIOError, InterruptedError):
            return kOTNoDataErr
        except OSError:
            return kOTEndpointBusyErr
        new_ep = self._new_endpoint()
        new_ep.sock = conn
        new_ep.remote = addr
        new_ep.state = "connected"
        new_ep.local = conn.getsockname()
        if out_new_endpoint_ref:
            self.runner.mem.w32(out_new_endpoint_ref, new_ep.handle)
        self._notify(handle, T_CONNECT, kOTNoError)
        return kOTNoError

    # ---- send / receive ----
    def send(self, handle: int, data_addr: int, size: int,
             flags: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None or ep.sock is None:
            return kOTBadReferenceErr
        if ep.state not in ("connected", "connecting"):
            return kOTEndpointBusyErr
        try:
            data = self.runner.mem.read(data_addr, min(size, 1 << 20))
        except Exception:
            return kOTBadAddressErr
        try:
            sent = ep.sock.send(data)
            ep.write_buffer = ep.write_buffer[sent:]
            self._notify(handle, T_DATA, kOTNoError)
            return sent
        except (BlockingIOError, InterruptedError):
            return kWouldBlock
        except OSError:
            return kNetworkBusyErr

    def receive(self, handle: int, data_addr: int, size: int,
                flags: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None or ep.sock is None:
            return kOTBadReferenceErr
        if ep.state not in ("connected", "connecting"):
            return kOTEndpointBusyErr
        # Return buffered data first.
        if ep.read_buffer:
            data = ep.read_buffer[:size]
            ep.read_buffer = ep.read_buffer[size:]
            try:
                self.runner.mem.write(data_addr, data)
            except Exception:
                return kOTBadAddressErr
            self._notify(handle, T_DATA, kOTNoError)
            return len(data)
        try:
            data = ep.sock.recv(min(size, 1 << 20))
        except (BlockingIOError, InterruptedError):
            return kWouldBlock
        except OSError:
            return kNetworkBusyErr
        if data:
            try:
                self.runner.mem.write(data_addr, data)
            except Exception:
                return kOTBadAddressErr
            self._notify(handle, T_DATA, kOTNoError)
            return len(data)
        return kOTNoDisconnectErr

    def count_data_bytes(self, handle: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        return len(ep.read_buffer)

    # ---- disconnect ----
    def snd_disconnect(self, handle: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        self._notify(handle, T_DISCONNECT, kOTNoError)
        return kOTNoError

    def rcv_disconnect(self, handle: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        ep.state = "disconnecting"
        self._notify(handle, T_DISCONNECT, kOTNoError)
        return kOTNoError

    def snd_orderly_disconnect(self, handle: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        self._notify(handle, T_ORDREL, kOTNoError)
        return kOTNoError

    def rcv_orderly_disconnect(self, handle: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        self._notify(handle, T_ORDREL, kOTNoError)
        return kOTNoError

    # ---- notifier ----
    def install_notifier(self, handle: int, upp: int, context: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        ep.notifier_upp = upp
        ep.notifier_context = context
        return kOTNoError

    def remove_notifier(self, handle: int, upp: int, context: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        ep.notifier_upp = 0
        ep.notifier_context = 0
        return kOTNoError

    def _notify(self, handle: int, event_code: int, result: int) -> None:
        """Deliver an async event to the endpoint's notifier UPP.

        Runs on the runner thread (called from OT handlers directly, which
        are themselves on the runner thread)."""
        ep = self._get_endpoint(handle)
        if ep is None or not ep.notifier_upp:
            return
        # notifier(eventCode, result, context) -> void
        self.runner._call_notifier(ep.notifier_upp, event_code, result,
                                   ep.notifier_context)

    # ---- async/sync mode ----
    def set_asynchronous(self, handle: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        ep.provider_flags |= 1
        return kOTNoError

    def set_synchronous(self, handle: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        ep.provider_flags &= ~1
        return kOTNoError

    def set_blocking(self, handle: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        ep.provider_flags &= ~2
        return kOTNoError

    def set_non_blocking(self, handle: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        ep.provider_flags |= 2
        return kOTNoError

    def use_sync_idle_events(self, handle: int) -> int:
        return kOTNoError

    def cancel_synchronous_calls(self, handle: int) -> int:
        return kOTNoError

    # ---- misc ----
    def look(self, handle: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        # Report pending data as T_DATA if buffered.
        if ep.read_buffer:
            return T_DATA
        return 0

    def idle(self, handle: int) -> int:
        return 0

    def get_endpoint_state(self, handle: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None:
            return kOTBadReferenceErr
        return {"closed": 0, "bound": 1, "connecting": 2,
                "connected": 3, "listening": 4,
                "disconnecting": 5}.get(ep.state, 0)

    def get_prot_address(self, handle: int, addr_addr: int,
                         addr_len_addr: int) -> int:
        ep = self._get_endpoint(handle)
        if ep is None or ep.local is None:
            return kOTBadReferenceErr
        host, port = ep.local
        try:
            import socket as _s
            ip = _s.inet_aton(host)
            self.runner.mem.write(addr_addr, ip + _st_pack(port))
            if addr_len_addr:
                self.runner.mem.w16(addr_len_addr, 6)
        except Exception:
            return kOTBadAddressErr
        return kOTNoError

    # ---- inet address resolution ----
    def inet_string_to_address(self, string_addr: int,
                               out_address_addr: int) -> int:
        host = _read_cstr(self.runner.mem, string_addr)
        try:
            import socket as _s
            ip = _s.gethostbyname(host)
            self.runner.mem.write(out_address_addr,
                                  _s.inet_aton(ip) + _st_pack(0))
        except Exception:
            return kOTBadAddressErr
        return kOTNoError

    def init_inet_address(self, family: int, port: int,
                          out_address_addr: int) -> int:
        addr = OTInetAddress(address=0, port=port)
        try:
            self.runner.mem.write(out_address_addr, addr.pack())
        except Exception:
            return kOTBadAddressErr
        return kOTNoError

    def inet_address_to_name(self, address_addr: int,
                             out_name_addr: int, name_size: int) -> int:
        try:
            data = self.runner.mem.read(address_addr, 16)
            addr = OTInetAddress.unpack(data)
            host, _ = addr.host_port()
            self.runner.mem.write(out_name_addr,
                                  host.encode("ascii")[:name_size - 1] + b"\0")
        except Exception:
            return kOTBadAddressErr
        return kOTNoError

    def inet_get_interface_info(self) -> int:
        return kOTNoError

    def init_dns_address(self) -> int:
        return kOTNoError

    def inet_string_to_host(self, string_addr: int,
                            out_host_addr: int) -> int:
        return self.inet_string_to_address(string_addr, out_host_addr)

    def inet_get_secondary_addresses(self) -> int:
        return kOTNoError

    # ---- memory ----
    def memzero(self, addr: int, size: int) -> None:
        try:
            self.runner.mem.write(addr, b"\0" * min(size, 1 << 20))
        except Exception:
            pass

    def memset(self, addr: int, byte: int, size: int) -> None:
        try:
            self.runner.mem.write(addr, bytes([byte & 0xFF]) * min(size, 1 << 20))
        except Exception:
            pass

    def memcpy(self, dst: int, src: int, size: int) -> None:
        try:
            self.runner.mem.write(dst, self.runner.mem.read(src, min(size, 1 << 20)))
        except Exception:
            pass

    def strcopy(self, dst: int, src: int) -> None:
        data = _read_cstr(self.runner.mem, src) + b"\0"
        try:
            self.runner.mem.write(dst, data)
        except Exception:
            pass

    def alloc_mem(self, size: int) -> int:
        try:
            block = self.runner.process.heap.new_ptr(min(size, 1 << 20), clear=True)
            return block
        except Exception:
            return 0

    def free_mem(self, addr: int) -> None:
        try:
            self.runner.process.heap.dispose_ptr(addr)
        except Exception:
            pass

    # ---- util ----
    def enter_interrupt(self) -> None:
        pass

    def leave_interrupt(self) -> None:
        pass

    def get_indexed_port(self) -> int:
        return 0

    def get_user_port_name_from_portref(self, port_ref: int,
                                        out_name_addr: int) -> int:
        return kOTNoError

    # ---- TCP change configuration (MacTCP emulation) ----
    def tcp_change_configuration(self, config_id: int,
                                 new_config_id: int) -> int:
        return kOTNoError

    # ---- shutdown ----
    def shutdown(self) -> None:
        with self._lock:
            eps = list(self._endpoints.values())
            self._endpoints.clear()
        for ep in eps:
            if ep.sock is not None:
                try:
                    ep.sock.close()
                except OSError:
                    pass


def _st_pack(port: int) -> bytes:
    import struct as _st
    return _st.pack(">H", port)


def _read_cstr(runner_mem_or_driver, addr: int, limit: int = 256) -> bytes:
    """Read a null-terminated C string from guest memory."""
    out = bytearray()
    mem = runner_mem_or_driver.runner.mem if hasattr(
        runner_mem_or_driver, "runner") else runner_mem_or_driver
    for i in range(limit):
        b = mem.r8(addr + i)
        if not b:
            break
        out.append(b)
    return bytes(out)


__all__ = [
    "OTDriver", "OTEndpoint", "OTInetAddress",
    "kOTNoError", "kOTNoProviderErr", "kOTBadReferenceErr",
    "kOTOutOfMemoryErr", "kOTAddressBusyErr", "kOTAddressNotAvailableErr",
    "kOTIllegalAddressErr", "kOTNotSupportedErr", "kOTEndpointBusyErr",
    "kOTOverflowErr", "kOTProtocolErr", "kOTLookErr", "kOTReleaseErr",
    "kOTNoDisconnectErr", "kOTNoDataErr", "kOTEventDisabledErr",
    "kOTFlowErr", "kOTStateChangeErr", "kOTStructureTypeErr",
    "kOTBadNameErr", "kOTBadQueueErr", "kOTBadOptionErr", "kOTAccessErr",
    "kOTBadEventErr", "kOTBadAddressErr", "kOTBurstModeErr",
    "kOTNoEthernetAddressErr", "kOTDeviceNotFoundErr",
    "T_LISTEN", "T_CONNECT", "T_DATA", "T_DISCONNECT", "T_ORDREL",
    "T_ERROR", "T_EXDATA",
]
