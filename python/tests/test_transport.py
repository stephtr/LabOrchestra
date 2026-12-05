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
