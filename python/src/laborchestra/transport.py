"""Transports for instruments: TCP sockets, serial ports and VISA, with one small interface.

A driver opens one, then writes and queries; one message is in flight at a time (a lock), so actions that run in parallel threads cannot
mix up the replies. Failures are two exceptions that the framework understands: :class:`TransportTimeout` (no reply in time; a
``TimeoutError``) and :class:`ConnectionLost` (the link is gone; a ``ConnectionError``). Raised in ``run()`` they make the device *offline*
and it reconnects by itself; raised in an action they reach the caller. For example::

    from laborchestra.transport import Tcp, Scpi

    def connect(self):
        self.scpi = Scpi(Tcp(self.host, self.tcp_port))
        self.scpi.open()
        self.state["identity"] = self.scpi.idn()
"""
# Some ideas here (discarding a late reply, several line endings, binary blocks, min_interval, serial line settings) come from
# reading pylablib's devio module (GPL-3.0); no code of it was taken.
from __future__ import annotations

import socket
import threading
import time
from typing import Callable


class TransportError(Exception):
    """Base of the transport errors."""


class TransportTimeout(TransportError, TimeoutError):
    """The instrument did not answer in time."""


class ConnectionLost(TransportError, ConnectionError):
    """The link to the instrument is closed or cannot be opened."""


class Transport:
    """What every transport offers. Subclasses implement ``_open``, ``_close``, ``_send`` and ``_recv_some`` (VISA, which reads whole
    messages, overrides ``_recv_line`` and ``_recv_bytes`` as well).

    Options of every transport:

    * ``timeout`` (s): how long a reply may take.
    * ``termination``: appended to every command (``"\\n"``; many instruments want ``"\\r\\n"``).
    * ``read_termination``: what ends a reply line, ``termination`` unless given. A tuple of several (``("\\r\\n", "\\r", "\\n")``) for an
      instrument that is not consistent: a line ends at the first of them, the longest where several start at the same place.
    * ``skip_empty``: an empty line is not a reply; read on (for instruments that send extra line endings).
    * ``echo``: the instrument sends every command back before its reply; the echo is read and dropped.
    * ``min_interval`` (s): the shortest pause between the end of one access and the next command, for an instrument that stops
      answering when it is asked too quickly.
    * ``encoding`` of the text.

    After a query timed out, whatever the instrument still sends (the late reply) is discarded before the next command, so that a reply is
    never taken for the answer to the command after it (``discarded`` counts the bytes)."""

    def __init__(self, timeout: float = 2.0, termination: str = "\n", read_termination: str | tuple[str, ...] | list[str] | None = None, encoding: str = "ascii",
                 skip_empty: bool = False, echo: bool = False, min_interval: float = 0.0):
        self.timeout = timeout
        self.termination = termination
        self.read_termination = read_termination if read_termination is not None else termination
        self.encoding = encoding
        self.skip_empty, self.echo, self.min_interval = skip_empty, echo, min_interval
        self.lock = threading.RLock()
        self.is_open = False
        self.discarded = 0
        self._buf = b""
        self._stale = False
        self._last = 0.0

    @property
    def _endings(self) -> list[bytes]:
        endings = [self.read_termination] if isinstance(self.read_termination, str) else list(self.read_termination)
        return [e.encode(self.encoding) for e in endings if e]

    # to implement
    def _open(self) -> None: raise NotImplementedError
    def _close(self) -> None: raise NotImplementedError
    def _send(self, data: bytes) -> None: raise NotImplementedError

    def _recv_some(self, timeout: float) -> bytes:
        """What arrives within ``timeout`` (``b""`` if nothing); raises ``OSError`` when the link is gone."""
        raise NotImplementedError

    def _take_line(self) -> bytes | None:
        best = None
        for ending in self._endings:
            i = self._buf.find(ending)
            if i >= 0 and (best is None or i < best[0] or (i == best[0] and len(ending) > best[1])):
                best = (i, len(ending))
        if best is None:
            return None
        line, self._buf = self._buf[:best[0]], self._buf[best[0] + best[1]:]
        return line

    def _recv_line(self, timeout: float) -> bytes:
        end = time.monotonic() + timeout
        while (line := self._take_line()) is None:
            left = end - time.monotonic()
            if left <= 0:
                raise TransportTimeout("No data within the timeout")
            self._buf += self._recv_some(left)
        return line

    def _recv_bytes(self, count: int, timeout: float) -> bytes:
        end = time.monotonic() + timeout
        while len(self._buf) < count:
            left = end - time.monotonic()
            if left <= 0:
                raise TransportTimeout(f"{len(self._buf)} of {count} bytes within the timeout")
            self._buf += self._recv_some(left)
        data, self._buf = self._buf[:count], self._buf[count:]
        return data

    # interface
    def open(self) -> "Transport":
        """Opens the link (a second call does nothing) and returns the transport, so ``t = Tcp(host).open()`` works."""
        with self.lock:
            if not self.is_open:
                self._buf, self._stale = b"", False
                self._open()
                self.is_open = True
        return self

    def close(self) -> None:
        """Closes the link; errors while closing are ignored. ``with Tcp(host) as t:`` opens and closes it."""
        with self.lock:
            self.is_open = False
            try:
                self._close()
            except Exception:
                pass

    def __enter__(self): return self.open()
    def __exit__(self, *exc): self.close()

    def write(self, command: str) -> None:
        """Sends a command with ``termination``; with ``echo`` the echo is read and dropped."""
        with self.lock:
            self.write_raw((command + self.termination).encode(self.encoding))
            if self.echo:
                self._read(None, command)

    def write_raw(self, data: bytes) -> None:
        """Send bytes as they are: no termination, no echo to read (a single control character such as ENQ, or a binary telegram).
        The pause of ``min_interval`` and the discarding of a late reply apply as to ``write``."""
        with self.lock:
            self._need_open()
            if self._stale:
                self._stale = False
                self.flush_input(wait=min(self.timeout, 0.5))
            pause = self._last + self.min_interval - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            try:
                self._send(bytes(data))
            except OSError as e:
                self._lost(e)
            self._last = time.monotonic()

    def read(self, timeout: float | None = None) -> str:
        """The next line the instrument sends, without its ending: for an instrument that talks by itself (a gauge controller in
        continuous mode), or a second line of a reply. A part of a line that arrived in time is kept for the next call."""
        with self.lock:
            self._need_open()
            return self._read(timeout)

    def read_bytes(self, count: int, timeout: float | None = None) -> bytes:
        """Exactly ``count`` bytes (binary data, which may contain line endings)."""
        with self.lock:
            self._need_open()
            try:
                data = self._recv_bytes(count, self.timeout if timeout is None else timeout)
            except TransportTimeout:
                raise
            except OSError as e:
                self._lost(e)
            self._last = time.monotonic()
            return data

    def query(self, command: str, timeout: float | None = None) -> str:
        """Write a command and return the reply line (without its termination). One message in flight."""
        with self.lock:
            self._need_open()
            self.write(command)
            try:
                return self._read(timeout, command)
            except TransportTimeout:
                self._stale = True  # its reply may still come: dropped before the next command
                raise

    def query_float(self, command: str, timeout: float | None = None) -> float:
        """The reply as a number; a reply that is not one raises ``ValueError`` and names it."""
        reply = self.query(command, timeout)
        try:
            return float(reply)
        except ValueError:
            raise ValueError(f"{command!r} answered {reply!r}, which is not a number") from None

    def query_int(self, command: str, timeout: float | None = None) -> int:
        """The reply as a whole number (``+1.000E+00`` counts as 1)."""
        return int(float(self.query(command, timeout)))

    def query_bool(self, command: str, timeout: float | None = None) -> bool:
        """``1``/``ON``/``TRUE`` is True, ``0``/``OFF``/``FALSE`` False (case does not matter)."""
        reply = self.query(command, timeout)
        word = reply.strip().upper()
        if word in ("1", "ON", "TRUE"):
            return True
        if word in ("0", "OFF", "FALSE"):
            return False
        raise ValueError(f"{command!r} answered {reply!r}, which is neither on nor off")

    def query_list(self, command: str, convert: Callable[[str], object] = float, separator: str = ",", timeout: float | None = None) -> list:
        """The reply split at ``separator``, each part converted (``float`` unless given)."""
        reply = self.query(command, timeout)
        try:
            return [convert(part.strip()) for part in reply.split(separator) if part.strip()]
        except ValueError:
            raise ValueError(f"{command!r} answered {reply!r}, which is not a list of {getattr(convert, '__name__', 'values')}") from None

    def query_block(self, command: str, dtype: str | None = None, timeout: float | None = None):
        """A reply in the binary block format of IEEE 488.2 (``#``, the number of digits, the length, the data), as oscilloscopes and
        analysers send traces: the data as ``bytes``, or with ``dtype`` (numpy's, such as ``"<f4"``) a numpy array."""
        with self.lock:
            self._need_open()
            self.write(command)
            try:
                head = self.read_bytes(2, timeout)
                if head[:1] != b"#" or not head[1:2].isdigit():
                    raise ValueError(f"{command!r} did not answer with a block of data (#...): {head + self._buf[:20]!r}")
                digits = int(head[1:2])
                if digits == 0:  # a block of unknown length: up to the end of the line
                    data = self._recv_line(self.timeout if timeout is None else timeout)
                else:
                    length = int(self.read_bytes(digits, timeout))
                    data = self.read_bytes(length, timeout)
                    self._skip_termination()
            except TransportTimeout:
                self._stale = True
                raise
            except ConnectionLost:
                raise
            except OSError as e:
                self._lost(e)
        if dtype is None:
            return data
        import numpy

        return numpy.frombuffer(bytearray(data), dtype=dtype)

    def flush_input(self, wait: float = 0.0) -> int:
        """Discards what the instrument sent that nobody has read, waiting up to ``wait`` s for something late; returns the bytes dropped."""
        with self.lock:
            self._need_open()
            dropped, self._buf = len(self._buf), b""
            deadline = time.monotonic() + wait
            try:
                while time.monotonic() < deadline + 1.0:  # a device that never stops talking cannot hold this up for long
                    chunk = self._recv_some(0.05)
                    if chunk:
                        dropped += len(chunk)
                    elif dropped or time.monotonic() >= deadline:
                        break
            except OSError as e:
                self._lost(e)
            self.discarded += dropped
            return dropped

    # helpers
    def _skip_termination(self) -> None:
        """After binary data most instruments end the line: drop that ending."""
        if not self._buf:
            try:
                self._buf += self._recv_some(0.05)
            except OSError:
                return
        for ending in sorted(self._endings, key=len, reverse=True):
            if self._buf.startswith(ending):
                self._buf = self._buf[len(ending):]
                return

    def _need_open(self) -> None:
        if not self.is_open:
            raise ConnectionLost("The connection is not open")

    def _read(self, timeout: float | None, command: str | None = None) -> str:
        wait = self.timeout if timeout is None else timeout
        end = time.monotonic() + wait
        while True:
            try:
                raw = self._recv_line(max(end - time.monotonic(), 0.0))
            except (socket.timeout, TimeoutError) as e:
                raise TransportTimeout(f"No answer to {command!r} within {wait:g} s" if command else (str(e) or "No data within the timeout")) from None
            except OSError as e:
                self._lost(e)
            self._last = time.monotonic()
            line = raw.decode(self.encoding, errors="replace").rstrip("\r")
            if line or not self.skip_empty:
                return line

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

    def _open(self) -> None:
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except socket.timeout:
            raise TransportTimeout(f"No connection to {self.host}:{self.port} within {self.timeout:g} s") from None
        except OSError as e:
            raise ConnectionLost(f"Cannot connect to {self.host}:{self.port}: {e}") from e
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def _close(self) -> None:
        s, self._sock = self._sock, None
        if s:
            s.close()

    def _send(self, data: bytes) -> None:
        self._sock.sendall(data)

    def _recv_some(self, timeout: float) -> bytes:
        self._sock.settimeout(max(timeout, 0.001))
        try:
            chunk = self._sock.recv(65536)
        except socket.timeout:
            return b""
        if not chunk:
            raise ConnectionResetError("the instrument closed the connection")
        return chunk


SERIAL_OPTIONS = ("bytesize", "parity", "stopbits", "xonxoff", "rtscts", "dsrdtr", "dtr_rts")


class Serial(Transport):
    """A serial port (pyserial; ``port`` may also be a URL such as ``loop://`` or ``socket://host:port``).

    The line settings are pyserial's: ``bytesize`` (5 to 8), ``parity`` (``"N"``, ``"E"``, ``"O"``, ``"M"``, ``"S"``), ``stopbits`` (1, 1.5, 2),
    flow control ``xonxoff``, ``rtscts``, ``dsrdtr``. Some instruments need other settings than 8N1 (a Lakeshore 218 wants 7 data bits and odd
    parity). ``dtr_rts=False`` keeps the DTR and RTS lines low when the port opens (an Arduino then does not reset)."""

    def __init__(self, port: str, baudrate: int = 9600, bytesize: int = 8, parity: str = "N", stopbits: float = 1, xonxoff: bool = False,
                 rtscts: bool = False, dsrdtr: bool = False, dtr_rts: bool = True, **kw):
        super().__init__(**kw)
        self.port, self.baudrate = port, baudrate
        self.line = dict(bytesize=bytesize, parity=parity, stopbits=stopbits, xonxoff=xonxoff, rtscts=rtscts, dsrdtr=dsrdtr)
        self.dtr_rts = dtr_rts
        self._serial = None

    def _open(self) -> None:
        import serial

        try:
            port = serial.serial_for_url(self.port, do_not_open=True, baudrate=self.baudrate, timeout=0.05, write_timeout=self.timeout, **self.line)
            if not self.dtr_rts:
                port.dtr = False
                port.rts = False
            port.open()
            self._serial = port
        except (serial.SerialException, OSError) as e:
            raise ConnectionLost(f"Cannot open {self.port}: {e}") from e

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

    def _recv_some(self, timeout: float) -> bytes:
        import serial

        try:
            return self._serial.read(max(1, self._serial.in_waiting))  # waits up to 0.05 s for the first byte
        except serial.SerialException as e:
            raise OSError(str(e)) from e


class Visa(Transport):
    """A VISA resource (``TCPIP0::192.168.1.5::inst0::INSTR``, ``USB0::...``; needs ``pip install pyvisa`` and, for hardware, a VISA library
    or ``pyvisa-py``). Prefer :class:`Tcp` for a plain socket: it has no dependencies. VISA ends a read at one character: with several
    ``read_termination`` the first is given to VISA and any of them is taken off the reply."""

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
            self._inst.read_termination = self._endings[0].decode(self.encoding) if self._endings else None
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

    def _visa(self, timeout: float, read):
        import pyvisa

        self._inst.timeout = max(int(timeout * 1000), 1)
        try:
            return read()
        except pyvisa.VisaIOError as e:
            if "TMO" in str(e.abbreviation):
                raise TransportTimeout("No data within the timeout") from None
            raise OSError(str(e)) from e

    def _recv_line(self, timeout: float) -> bytes:
        if self._buf:  # left over from a binary read
            line = self._take_line()
            if line is not None:
                return line
        data = self._buf + self._visa(timeout, self._inst.read_raw)
        self._buf = b""
        for ending in sorted(self._endings, key=len, reverse=True):
            if data.endswith(ending):
                return data[:-len(ending)]
        return data

    def _recv_bytes(self, count: int, timeout: float) -> bytes:
        if len(self._buf) < count:
            self._buf += self._visa(timeout, lambda: self._inst.read_bytes(count - len(self._buf)))
        data, self._buf = self._buf[:count], self._buf[count:]
        return data

    def _recv_some(self, timeout: float) -> bytes:
        try:
            return self._visa(timeout, self._inst.read_raw)
        except TransportTimeout:
            return b""


def open_transport(*, host: str = "", tcp_port: int = 5025, resource: str = "", port: str = "", baudrate: int = 9600, **kw) -> Transport:
    """The transport that the given options name (a VISA ``resource``, a ``host`` for TCP or a serial ``port``), not opened yet."""
    line = {k: kw.pop(k) for k in SERIAL_OPTIONS if k in kw}  # serial line settings only matter for a serial port
    if resource:
        return Visa(resource, **kw)
    if host:
        return Tcp(host, tcp_port, **kw)
    if port:
        return Serial(port, baudrate, **line, **kw)
    raise ValueError("Set the option 'host' (TCP), 'resource' (VISA) or 'port' (serial)")


class Scpi:
    """SCPI conveniences around a transport: identification, operation complete, the error queue."""

    def __init__(self, transport: Transport):
        self.t = transport

    def open(self) -> "Scpi":
        """Opens the transport and returns this, so ``scpi = Scpi(Tcp(host)).open()`` works."""
        self.t.open()
        return self

    def close(self) -> None:
        """Closes the transport."""
        self.t.close()

    def write(self, command: str, wait: bool = False, timeout: float | None = None) -> None:
        """Sends a command; with ``wait`` it returns when the instrument has carried it out (``command;*OPC?``), for a slow setting
        after which the instrument would ignore the next commands."""
        if not wait:
            self.t.write(command)
            return
        reply = self.t.query(command + ";*OPC?", timeout)
        if reply.strip() != "1":
            raise ValueError(f"{command!r} was not confirmed by *OPC? (it answered {reply!r})")

    def query(self, command: str, timeout: float | None = None) -> str:
        """The reply line, as ``Transport.query``."""
        return self.t.query(command, timeout)

    def query_float(self, command: str, timeout: float | None = None) -> float:
        """As ``Transport.query_float``."""
        return self.t.query_float(command, timeout)

    def query_int(self, command: str, timeout: float | None = None) -> int:
        """As ``Transport.query_int``."""
        return self.t.query_int(command, timeout)

    def query_bool(self, command: str, timeout: float | None = None) -> bool:
        """As ``Transport.query_bool``."""
        return self.t.query_bool(command, timeout)

    def query_list(self, command: str, convert: Callable[[str], object] = float, separator: str = ",", timeout: float | None = None) -> list:
        """As ``Transport.query_list``."""
        return self.t.query_list(command, convert, separator, timeout)

    def query_block(self, command: str, dtype: str | None = None, timeout: float | None = None):
        """A trace in the binary block format (``CURV?``, ``TRAC:DATA?``): bytes, or a numpy array with ``dtype``."""
        return self.t.query_block(command, dtype, timeout)

    def idn(self) -> str:
        """The instrument's identification (``*IDN?``): maker, model, serial number, firmware."""
        return self.t.query("*IDN?")

    def opc(self, timeout: float | None = None) -> bool:
        """Waits until the instrument has finished the commands before (``*OPC?``)."""
        return self.t.query("*OPC?", timeout).strip() == "1"

    def clear(self) -> None:
        """Clears the status and the error queue (``*CLS``)."""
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
