"""Transports for instruments: TCP sockets, serial ports and VISA, with one small interface.

A driver opens one, then writes and queries; one message is in flight at a time (a lock), so actions that run in parallel threads cannot
mix up the replies. Failures are two exceptions that the framework understands: :class:`TransportTimeout` (no reply in time; a
``TimeoutError``) and :class:`ConnectionLost` (the link is gone; a ``ConnectionError``). Raised in ``run()`` they make the device *offline*
and it reconnects by itself; raised in an action they reach the caller.

::

    from laborchestra.transport import Tcp, Scpi

    def connect(self):
        self.scpi = Scpi(Tcp(self.host, self.tcp_port))
        self.scpi.open()
        self.state["identity"] = self.scpi.idn()
"""
from __future__ import annotations

import socket
import threading
from typing import Callable


class TransportError(Exception):
    """Base of the transport errors."""


class TransportTimeout(TransportError, TimeoutError):
    """The instrument did not answer in time."""


class ConnectionLost(TransportError, ConnectionError):
    """The link to the instrument is closed or cannot be opened."""


class Transport:
    """What every transport offers. Subclasses implement ``_open``, ``_close``, ``_send`` and ``_recv_line``."""

    def __init__(self, timeout: float = 2.0, termination: str = "\n", read_termination: str | None = None, encoding: str = "ascii"):
        self.timeout = timeout
        self.termination = termination
        self.read_termination = read_termination if read_termination is not None else termination
        self.encoding = encoding
        self.lock = threading.RLock()
        self.is_open = False

    # to implement
    def _open(self) -> None: raise NotImplementedError
    def _close(self) -> None: raise NotImplementedError
    def _send(self, data: bytes) -> None: raise NotImplementedError
    def _recv_line(self, timeout: float) -> bytes: raise NotImplementedError

    # interface
    def open(self) -> "Transport":
        with self.lock:
            if not self.is_open:
                self._open()
                self.is_open = True
        return self

    def close(self) -> None:
        with self.lock:
            self.is_open = False
            try:
                self._close()
            except Exception:
                pass

    def __enter__(self): return self.open()
    def __exit__(self, *exc): self.close()

    def write(self, command: str) -> None:
        with self.lock:
            self._need_open()
            try:
                self._send((command + self.termination).encode(self.encoding))
            except OSError as e:
                self._lost(e)

    def read(self, timeout: float | None = None) -> str:
        with self.lock:
            self._need_open()
            return self._read(timeout)

    def query(self, command: str, timeout: float | None = None) -> str:
        """Write a command and return the reply line (without its termination). One message in flight."""
        with self.lock:
            self._need_open()
            self.write(command)
            return self._read(timeout, command)

    def query_float(self, command: str, timeout: float | None = None) -> float:
        reply = self.query(command, timeout)
        try:
            return float(reply)
        except ValueError:
            raise ValueError(f"{command!r} answered {reply!r}, which is not a number") from None

    def query_int(self, command: str, timeout: float | None = None) -> int:
        return int(float(self.query(command, timeout)))

    # helpers
    def _need_open(self) -> None:
        if not self.is_open:
            raise ConnectionLost("The connection is not open")

    def _read(self, timeout: float | None, command: str | None = None) -> str:
        try:
            raw = self._recv_line(self.timeout if timeout is None else timeout)
        except socket.timeout:
            raise TransportTimeout(f"No answer to {command!r} within {self.timeout if timeout is None else timeout:g} s" if command else "No data within the timeout") from None
        except TimeoutError as e:
            raise TransportTimeout(str(e) or "No data within the timeout") from None
        except OSError as e:
            self._lost(e)
        return raw.decode(self.encoding, errors="replace").rstrip("\r")

    def _lost(self, e: BaseException):
        self.is_open = False
        try:
            self._close()
        except Exception:
            pass
        raise ConnectionLost(f"Connection lost: {e}") from e


class Tcp(Transport):
    """A raw TCP socket (SCPI-RAW, usually port 5025)."""

    def __init__(self, host: str, port: int = 5025, **kw):
        super().__init__(**kw)
        self.host, self.port = host, port
        self._sock: socket.socket | None = None
        self._buf = b""

    def _open(self) -> None:
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except socket.timeout:
            raise TransportTimeout(f"No connection to {self.host}:{self.port} within {self.timeout:g} s") from None
        except OSError as e:
            raise ConnectionLost(f"Cannot connect to {self.host}:{self.port}: {e}") from e
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._buf = b""

    def _close(self) -> None:
        s, self._sock = self._sock, None
        if s:
            s.close()

    def _send(self, data: bytes) -> None:
        self._sock.sendall(data)

    def _recv_line(self, timeout: float) -> bytes:
        term = self.read_termination.encode(self.encoding)
        self._sock.settimeout(timeout)
        while term not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionResetError("the instrument closed the connection")
            self._buf += chunk
        line, self._buf = self._buf.split(term, 1)
        return line


class Serial(Transport):
    """A serial port (pyserial; ``port`` may also be a URL such as ``loop://`` or ``socket://host:port``)."""

    def __init__(self, port: str, baudrate: int = 9600, **kw):
        super().__init__(**kw)
        self.port, self.baudrate = port, baudrate
        self._serial = None
        self._buf = b""

    def _open(self) -> None:
        import serial

        try:
            self._serial = serial.serial_for_url(self.port, baudrate=self.baudrate, timeout=0.05, write_timeout=self.timeout)
        except (serial.SerialException, OSError) as e:
            raise ConnectionLost(f"Cannot open {self.port}: {e}") from e
        self._buf = b""

    def _close(self) -> None:
        s, self._serial = self._serial, None
        if s:
            s.close()

    def _send(self, data: bytes) -> None:
        import serial

        try:
            self._serial.write(data)
        except serial.SerialException as e:
            raise OSError(str(e)) from e

    def _recv_line(self, timeout: float) -> bytes:
        import serial, time

        term = self.read_termination.encode(self.encoding)
        end = time.monotonic() + timeout
        while term not in self._buf:
            if time.monotonic() >= end:
                raise TransportTimeout("No data within the timeout")
            try:
                self._buf += self._serial.read(256)
            except serial.SerialException as e:
                raise OSError(str(e)) from e
        line, self._buf = self._buf.split(term, 1)
        return line


class Visa(Transport):
    """A VISA resource (``TCPIP0::192.168.1.5::inst0::INSTR``, ``USB0::...``; needs ``pip install pyvisa`` and, for hardware, a VISA library
    or ``pyvisa-py``). Prefer :class:`Tcp` for a plain socket: it has no dependencies."""

    def __init__(self, resource: str, backend: str = "", **kw):
        super().__init__(**kw)
        self.resource, self.backend = resource, backend
        self._rm = self._inst = None

    def _open(self) -> None:
        try:
            import pyvisa
        except ImportError:
            raise ConnectionLost("VISA needs the package 'pyvisa' (add it to the device's dependencies)") from None
        try:
            self._rm = pyvisa.ResourceManager(self.backend) if self.backend else pyvisa.ResourceManager()
            self._inst = self._rm.open_resource(self.resource, timeout=int(self.timeout * 1000))
            self._inst.write_termination = self.termination
            self._inst.read_termination = self.read_termination
        except pyvisa.VisaIOError as e:
            raise (TransportTimeout if "TMO" in str(e.abbreviation) else ConnectionLost)(f"Cannot open {self.resource}: {e}") from e
        except Exception as e:
            raise ConnectionLost(f"Cannot open {self.resource}: {e}") from e

    def _close(self) -> None:
        inst, rm, self._inst, self._rm = self._inst, self._rm, None, None
        for x in (inst, rm):
            if x:
                x.close()

    def _send(self, data: bytes) -> None:
        import pyvisa

        try:
            self._inst.write_raw(data)
        except pyvisa.VisaIOError as e:
            raise OSError(str(e)) from e

    def _recv_line(self, timeout: float) -> bytes:
        import pyvisa

        self._inst.timeout = int(timeout * 1000)
        try:
            return self._inst.read_raw().rstrip(self.read_termination.encode(self.encoding))
        except pyvisa.VisaIOError as e:
            if "TMO" in str(e.abbreviation):
                raise TransportTimeout("No data within the timeout") from None
            raise OSError(str(e)) from e


def open_transport(*, host: str = "", tcp_port: int = 5025, resource: str = "", port: str = "", baudrate: int = 9600, **kw) -> Transport:
    """The transport that the given options name (a VISA ``resource``, a ``host`` for TCP or a serial ``port``), not opened yet."""
    if resource:
        return Visa(resource, **kw)
    if host:
        return Tcp(host, tcp_port, **kw)
    if port:
        return Serial(port, baudrate, **kw)
    raise ValueError("Set the option 'host' (TCP), 'resource' (VISA) or 'port' (serial)")


class Scpi:
    """SCPI conveniences around a transport: identification, operation complete, the error queue."""

    def __init__(self, transport: Transport):
        self.t = transport

    def open(self) -> "Scpi":
        self.t.open()
        return self

    def close(self) -> None:
        self.t.close()

    def write(self, command: str) -> None: self.t.write(command)
    def query(self, command: str, timeout: float | None = None) -> str: return self.t.query(command, timeout)
    def query_float(self, command: str, timeout: float | None = None) -> float: return self.t.query_float(command, timeout)

    def idn(self) -> str:
        return self.t.query("*IDN?")

    def opc(self, timeout: float | None = None) -> bool:
        """Waits until the instrument has finished the commands before (``*OPC?``)."""
        return self.t.query("*OPC?", timeout).strip() == "1"

    def clear(self) -> None:
        self.t.write("*CLS")

    def errors(self) -> list[str]:
        """Reads and empties the error queue (``SYST:ERR?``); an empty list means no error."""
        found = []
        for _ in range(20):
            reply = self.t.query("SYST:ERR?")
            code = reply.split(",", 1)[0].strip()
            if code in ("0", "+0", ""):
                break
            found.append(reply.strip())
        return found

    def check_errors(self, context: str = "") -> None:
        """Raises ``ValueError`` with the instrument's own messages when its error queue is not empty."""
        found = self.errors()
        if found:
            raise ValueError((context + ": " if context else "") + "; ".join(found))
