import time

import pytest

from laborchestra.testing import FakeScpiServer
from laborchestra.transport import ConnectionLost, Scpi, Serial, Tcp, TransportTimeout, Visa, open_transport


@pytest.fixture()
def server():
    values = {"VOLT?": "1.5"}
    s = FakeScpiServer(lambda c: values.get(c.upper()))
    yield s
    s.stop()


def test_query_and_scpi_helpers(server):
    with Tcp(server.host, server.port, timeout=1) as t:
        assert t.query_float("VOLT?") == 1.5
        scpi = Scpi(t)
        assert scpi.idn().startswith("LabOrchestra")
        assert scpi.opc() is True
        scpi.check_errors()
        server.push_error(-113, "Undefined header")
        with pytest.raises(ValueError, match="Undefined header"):
            scpi.check_errors("FOO")
        scpi.check_errors()  # the queue was emptied by reading


def test_timeout_is_a_timeout_error_and_the_link_stays_usable(server):
    with Tcp(server.host, server.port, timeout=0.3) as t:
        server.silent_for(0.6)
        with pytest.raises(TransportTimeout) as e:
            t.query("VOLT?")
        assert isinstance(e.value, TimeoutError)
        time.sleep(0.5)
        assert t.is_open


def test_a_dropped_connection_is_connection_lost_and_a_refused_one_too(server):
    t = Tcp(server.host, server.port, timeout=0.5).open()
    time.sleep(0.1)  # the server has taken the connection
    server.drop()
    with pytest.raises(ConnectionLost) as e:
        t.query("VOLT?")
    assert isinstance(e.value, ConnectionError)
    assert not t.is_open
    with pytest.raises(ConnectionLost, match="not open"):
        t.write("X")
    server.refuse_for(5)
    with pytest.raises(ConnectionLost):
        Tcp(server.host, server.port, timeout=0.5).open().query("VOLT?")


def test_a_number_that_is_not_one_is_named(server):
    with Tcp(server.host, server.port, timeout=1) as t:
        with pytest.raises(ValueError, match="not a number"):
            t.query_float("*IDN?")


def test_parallel_queries_do_not_mix_up_replies():
    import threading

    s = FakeScpiServer(lambda c: c.upper().replace("ECHO ", ""))
    try:
        with Tcp(s.host, s.port, timeout=2) as t:
            bad = []

            def work(n):
                for i in range(50):
                    if t.query(f"ECHO {n}-{i}") != f"{n}-{i}":
                        bad.append((n, i))

            threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
            [x.start() for x in threads]
            [x.join() for x in threads]
            assert bad == []
    finally:
        s.stop()


def test_serial_over_a_loopback_url():
    pytest.importorskip("serial")
    with Serial("loop://", timeout=0.5) as t:
        assert t.query("HELLO") == "HELLO"  # the loop returns what was written
        with pytest.raises(TransportTimeout):
            t.read(0.2)


def test_visa_without_the_package_says_what_to_install(monkeypatch):
    import builtins

    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "pyvisa":
            raise ImportError(name)
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    with pytest.raises(ConnectionLost, match="pyvisa"):
        Visa("TCPIP0::1.2.3.4::inst0::INSTR").open()


def test_open_transport_picks_by_options():
    assert isinstance(open_transport(host="a"), Tcp)
    assert isinstance(open_transport(port="COM1"), Serial)
    assert isinstance(open_transport(resource="TCPIP::x::INSTR"), Visa)
    with pytest.raises(ValueError, match="host"):
        open_transport()


def test_a_late_reply_is_dropped_instead_of_answering_the_next_command():
    """A reply that comes after the timeout must not be taken for the answer to the command after it (every reply would be one behind)."""
    s = FakeScpiServer(lambda c: (time.sleep(0.4), "late")[1] if c == "SLOW?" else {"VOLT?": "1.5", "CURR?": "0.2"}.get(c))
    try:
        with Tcp(s.host, s.port, timeout=0.2) as t:
            with pytest.raises(TransportTimeout):
                t.query("SLOW?")
            assert t.query("VOLT?") == "1.5" and t.query("CURR?") == "0.2"
            assert t.discarded == len("late\n")
    finally:
        s.stop()


def test_binary_blocks_and_the_line_after_them():
    numpy = pytest.importorskip("numpy")
    trace = numpy.array([10, 13, 2570, 65535], dtype="<u2")  # bytes 0x0a and 0x0d inside the data: not line endings here
    s = FakeScpiServer(lambda c: {"CURV?": b"#18" + trace.tobytes(), "VOLT?": "1.5", "BAD?": "1,2,3"}.get(c), termination="\r\n")
    try:
        with Tcp(s.host, s.port, timeout=1, termination="\r\n") as t:
            scpi = Scpi(t)
            assert scpi.query_block("CURV?") == trace.tobytes()
            assert scpi.query("VOLT?") == "1.5"  # the line ending after the block was taken away
            assert scpi.query_block("CURV?", dtype="<u2").tolist() == trace.tolist()
            with pytest.raises(ValueError, match="block of data"):
                scpi.query_block("BAD?")
    finally:
        s.stop()


def test_several_line_endings_empty_lines_and_echoes():
    s = FakeScpiServer(lambda c: {"TWO?": "ONE\rTWO", "GAPS?": "\n\nTHREE", "VOLT?": "1.5"}.get(c))
    try:
        with Tcp(s.host, s.port, timeout=1, read_termination=("\r\n", "\r", "\n"), skip_empty=True) as t:
            assert t.query("TWO?") == "ONE" and t.read() == "TWO"
            assert t.query("GAPS?") == "THREE"
    finally:
        s.stop()
    s = FakeScpiServer(lambda c: {"VOLT?": "1.5"}.get(c), echo=True)
    try:
        with Tcp(s.host, s.port, timeout=1, echo=True) as t:
            assert t.query("VOLT?") == "1.5" and t.query("VOLT?") == "1.5"  # the echo of each command is dropped
    finally:
        s.stop()


def test_a_pause_between_accesses(server):
    with Tcp(server.host, server.port, timeout=1, min_interval=0.15) as t:
        start = time.monotonic()
        for _ in range(3):
            t.query("VOLT?")
        assert time.monotonic() - start >= 0.3  # two pauses between three queries


def test_typed_replies_and_a_write_that_waits(server):
    replies = {"OUTP?": "ON", "FLAG?": "0", "LIST?": "1.5, 2,3e-3", "ODD?": "maybe"}
    s = FakeScpiServer(lambda c: replies.get(c.upper()))
    try:
        with Tcp(s.host, s.port, timeout=1) as t:
            scpi = Scpi(t)
            assert scpi.query_bool("OUTP?") is True and scpi.query_bool("FLAG?") is False
            assert scpi.query_list("LIST?") == [1.5, 2.0, 0.003]
            with pytest.raises(ValueError, match="neither on nor off"):
                scpi.query_bool("ODD?")
            scpi.write("FREQ 1e9", wait=True)  # returns once *OPC? said 1
            assert s.commands[-1] == "FREQ 1e9;*OPC?"
    finally:
        s.stop()


def test_serial_line_settings():
    pytest.importorskip("serial")
    with Serial("loop://", timeout=0.5, bytesize=7, parity="O", stopbits=2, dtr_rts=False) as t:
        port = t._serial
        assert (port.bytesize, port.parity, port.stopbits, port.dtr, port.rts) == (7, "O", 2, False, False)
        assert t.query("HELLO") == "HELLO"
    assert open_transport(port="loop://", parity="E").line["parity"] == "E"
    assert isinstance(open_transport(host="a", parity="E"), Tcp)  # line settings are for serial ports only
