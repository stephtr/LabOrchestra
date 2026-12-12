"""Helpers for testing and simulating drivers without hardware."""
from __future__ import annotations

import socket
import threading
import time
from typing import Callable


class FakeScpiServer:
    """A fake SCPI instrument on a loopback TCP port, so that ``simulate = True`` takes the same path as hardware: real sockets, real
    termination, real timeouts.

    It answers ``*IDN?``, ``*OPC?``, ``*CLS`` and ``SYST:ERR?`` itself (``*OPC?`` also at the end of a command, ``FREQ 1e9;*OPC?``). For the
    rest give it ``handler(command: str) -> str | bytes | None`` (the command without its termination; return the reply, ``bytes`` for
    binary data such as a block ``#41000...``, or ``None`` for a command that has none; a handler that sleeps answers late). Instrument errors:
    ``push_error(-113, "Undefined header")`` shows up in ``SYST:ERR?``.

    It listens on ``self.host``, ``self.port`` (a free port unless one is given): connect the driver's transport there, for example
    ``Scpi(Tcp(fake.host, fake.port, termination="\\r\\n"))``. Commands may end with LF, CR LF or CR; replies end with ``termination`` (LF
    unless given), so give it the termination of the real instrument and the driver uses the same setting for both. ``greeting`` is sent to
    every new connection before anything else (some instruments start with a telnet negotiation, which a driver has to cope with). With
    ``echo`` every command is sent back before its reply, as some serial instruments do.

    ``drop()`` closes the current connection (a lost link), ``refuse_for(seconds)`` makes it refuse new ones, ``silent_for(seconds)`` makes it
    stop answering (a timeout), ``stop()`` ends it."""

    def __init__(self, handler: Callable[[str], str | None] | None = None, idn: str = "LabOrchestra,Simulated,0,1.0", port: int = 0, host: str = "127.0.0.1",
                 termination: str = "\n", greeting: bytes = b"", echo: bool = False):
        self.greeting, self.echo = greeting, echo
        self.handler = handler or (lambda command: None)
        self.idn = idn
        self.termination = termination
        self.errors: list[str] = []
        self.commands: list[str] = []
        self._refuse_until = 0.0
        self._silent_until = 0.0
        self._alive = True
        self._conns: list[socket.socket] = []
        self._srv = socket.socket()
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind((host, port))
        self._srv.listen(2)
        self.host, self.port = self._srv.getsockname()
        threading.Thread(target=self._accept, name="fake-scpi", daemon=True).start()

    def push_error(self, code: int, message: str) -> None:
        """An instrument error that the next ``SYST:ERR?`` reports."""
        self.errors.append(f'{code},"{message}"')

    def drop(self) -> None:
        """Closes the open connections: the link is lost (a cable pulled, the instrument switched off)."""
        for c in list(self._conns):
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            c.close()
        self._conns.clear()

    def refuse_for(self, seconds: float) -> None:
        """Refuses new connections for a while (an instrument that is still off)."""
        self._refuse_until = time.monotonic() + seconds

    def silent_for(self, seconds: float) -> None:
        """Answers nothing for a while: queries time out."""
        self._silent_until = time.monotonic() + seconds

    def stop(self) -> None:
        """Ends the fake instrument."""
        self._alive = False
        self.drop()
        self._srv.close()

    def _accept(self) -> None:
        while self._alive:
            try:
                c, _ = self._srv.accept()
            except OSError:
                return
            if time.monotonic() < self._refuse_until:
                c.close()
                continue
            self._conns.append(c)
            threading.Thread(target=self._serve, args=(c,), name="fake-scpi-conn", daemon=True).start()

    def _serve(self, c: socket.socket) -> None:
        buf = b""
        try:
            if self.greeting:
                c.sendall(self.greeting)
            while self._alive:
                data = c.recv(4096)
                if not data:
                    return
                buf += data
                buf = buf.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    command = line.decode("ascii", "replace").strip()
                    if not command:
                        continue
                    self.commands.append(command)
                    if self.echo:
                        c.sendall((command + self.termination).encode("ascii"))
                    wait = command.upper().endswith(";*OPC?")
                    reply = self._answer(command[:-6] if wait else command)
                    if wait:
                        reply = "1" if reply is None else f"{reply};1"
                    if reply is not None and time.monotonic() >= self._silent_until:
                        data = reply if isinstance(reply, bytes) else reply.encode("ascii")
                        c.sendall(data + self.termination.encode("ascii"))
        except OSError:
            pass
        finally:
            c.close()

    def _answer(self, command: str) -> str | bytes | None:
        upper = command.upper()
        if upper == "*IDN?":
            return self.idn
        if upper == "*OPC?":
            return "1"
        if upper == "*CLS":
            self.errors.clear()
            return None
        if upper in ("SYST:ERR?", "SYSTEM:ERROR?"):
            return self.errors.pop(0) if self.errors else '0,"No error"'
        return self.handler(command)
