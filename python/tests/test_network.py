"""Network access: the HTTPS listener with the server's own certificate, and `laborchestra trust`."""

import json
import shutil
import socket
import ssl
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import laborchestra
from helpers import DEVICES, PASSPHRASE, build_server, free_port, launch, wait_for
from laborchestra import PROTOCOL, _tls, cli, trust


@pytest.fixture(scope="module", autouse=True)
def built():
    build_server()


@pytest.fixture(autouse=True)
def own_trust(tmp_path, monkeypatch):
    monkeypatch.setenv("LABORCHESTRA_TRUST_DIR", str(tmp_path / "trusted"))
    monkeypatch.delenv("LABORCHESTRA_CA_FILE", raising=False)


class Server:
    def __init__(self, tmp_path: Path, **settings):
        self.workspace, self.data = tmp_path / "workspace", tmp_path / "data"
        (self.workspace / "devices").mkdir(parents=True, exist_ok=True)
        shutil.copy(DEVICES / "counter.py", self.workspace / "devices" / "counter.py")
        (self.workspace / "devices.json").write_text(json.dumps({"devices": {"counter": {"file": "devices/counter.py"}}}))
        self.local = f"http://127.0.0.1:{free_port()}"
        self.port = free_port()
        self.url = f"https://localhost:{self.port}"
        self.settings = {"network": "true", "network_names": "localhost", "network_port": str(self.port), **settings}
        self.process = None

    def __enter__(self):
        env = {f"LABORCHESTRA_{name.upper()}": value for name, value in self.settings.items() if value}  # an empty one would override config.json
        self.process, self.log = launch(self.workspace, self.data, self.local, env=env)
        return self

    def __exit__(self, *_):
        self.process.terminate()
        try:
            self.process.wait(15)
        except Exception:
            self.process.kill()
        self.log.close()

    def output(self) -> str:
        self.log.flush()
        return Path(self.log.name).read_text(errors="replace")

    def call(self, path: str, method: str = "GET"):
        request = urllib.request.Request(self.local + path, method=method, headers={"Authorization": f"Bearer {PASSPHRASE}"}, data=b"" if method == "POST" else None)
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)

    def network(self) -> dict:
        return self.call("/api/status")["network"]


def test_other_computers_connect_over_https_after_trusting_the_certificate(tmp_path):
    with Server(tmp_path) as server:
        network = server.network()
        assert network["active"] and network["problem"] is None and network["urls"] == [server.url]
        assert 750 < network["days_left"] <= 820 and not network["expires_soon"]
        assert network["fingerprint"] in server.output(), "the server prints the fingerprint"
        with laborchestra.connect(server.local, PASSPHRASE) as lab:
            lab.counter.wait_ready(30)  # the local worker goes on without TLS

        with pytest.raises(Exception, match="laborchestra trust"):  # not trusted yet: refused, and says what to do
            laborchestra.connect(server.url, PASSPHRASE, timeout=10)
        with pytest.raises(Exception):  # no unencrypted access on the network port
            urllib.request.urlopen(f"http://localhost:{server.port}/api/protocol", timeout=5)

        wrong = ":".join(["00"] * 32)
        assert cli.main(["trust", "--url", server.url, "--fingerprint", wrong, "--python-only"]) == 1
        assert not _tls.trusted_file(server.url).exists(), "nothing is saved when the fingerprints differ"
        assert cli.main(["trust", "--url", server.url, "--fingerprint", network["fingerprint"].lower(), "--python-only"]) == 0
        with laborchestra.connect(server.url, PASSPHRASE) as lab:
            lab.counter.increment()
            assert lab.counter.state["count"] == 1
        with pytest.raises(Exception, match="401|Unauthorized|rejected"):  # trusting the certificate is not signing in
            laborchestra.connect(server.url, "not the passphrase", timeout=10)

        # an address the certificate is not made for is refused before anything is saved
        other = f"https://127.0.0.1:{server.port}"
        with pytest.raises(trust.TrustError, match="cannot be used for '127.0.0.1'"):
            trust.trust(other, network["fingerprint"], system=False)
        assert not _tls.trusted_file(other).exists()

        assert cli.main(["trust", "--url", server.url, "--remove", "--python-only"]) == 0
        with pytest.raises(Exception, match="not trusted"):
            laborchestra.connect(server.url, PASSPHRASE, timeout=10)


def test_the_certificate_is_not_an_authority_and_is_kept_until_it_has_to_change(tmp_path):
    with Server(tmp_path) as server:
        first = server.network()["fingerprint"]
        der = trust.fetch(server.url)
        assert trust.fingerprint(der) == first
        request = urllib.request.urlopen(server.local + "/api/certificate", timeout=10).read().decode()  # public: no token
        assert trust.fingerprint(ssl.PEM_cert_to_DER_cert(request)) == first and "PRIVATE" not in request
        # basicConstraints, critical, CA:FALSE (an empty sequence)
        assert bytes.fromhex("0603551d130101ff04023000") in der
        key = server.data / "network" / "certificate.pfx"
        if key.stat().st_mode & 0o777 and __import__("os").name != "nt":
            assert key.stat().st_mode & 0o077 == 0, "the private key is for this user only"
    with Server(tmp_path) as server:
        assert server.network()["fingerprint"] == first, "a restart keeps it"
    with Server(tmp_path, network_names="localhost, lab-pc.test 127.0.0.1") as server:
        added = server.network()
        assert added["fingerprint"] != first, "a new name needs a new certificate"
        assert added["names"] == ["localhost", "lab-pc.test", "127.0.0.1"]
        assert "A new certificate for the network was made" in server.output()
        cli.main(["trust", "--url", server.url, "--fingerprint", added["fingerprint"], "--python-only"])
    with Server(tmp_path) as server:
        assert server.network()["fingerprint"] == added["fingerprint"], "fewer names keep it"
        trust.trust(server.url, added["fingerprint"], system=False)
        renewed = server.call("/api/certificate/renew", "POST")
        assert renewed["fingerprint"] != added["fingerprint"]
        assert trust.fingerprint(trust.fetch(server.url)) == renewed["fingerprint"], "served at once, without a restart"
        with pytest.raises(Exception, match="not trusted"):
            laborchestra.connect(server.url, PASSPHRASE, timeout=10)


def test_network_settings_apply_while_running_without_disturbing_anything(tmp_path):
    config = tmp_path / "config.json"
    config.write_text('{"version": 1}')
    with Server(tmp_path, network="", network_names="", network_port="", config_file=str(config)) as server:
        def apply(**settings) -> dict:
            config.write_text(json.dumps({"version": 1, **settings}))
            return server.call("/api/network/reload", "POST")

        def reachable(port) -> bool:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                return True
            except OSError:
                return False

        with laborchestra.connect(server.local, PASSPHRASE) as lab:
            lab.counter.wait_ready(30)
            lab.counter.increment()
            def undisturbed(count):
                assert lab.counter.state["count"] == count and lab.counter.state["scratch"] == count, "the device was not restarted (scratch does not survive that)"
                assert lab._async._hub.connects == 1, "the local connection was never lost"
                assert server.output().count("Started the worker of counter") == 1

            first, second = free_port(), free_port()
            assert not reachable(first)
            on = apply(network="true", network_names="localhost", network_port=str(first))
            assert on["active"] and on["urls"] == [f"https://localhost:{first}"] and reachable(first), "listening when the call returns"
            undisturbed(1)
            url = on["urls"][0]
            trust.trust(url, on["fingerprint"], system=False)
            remote = laborchestra.connect(url, PASSPHRASE)
            try:
                assert remote.counter.state["count"] == 1
                # a name is added: new certificate, same port, nobody is thrown out
                renamed = apply(network="true", network_names="localhost, lab-pc.test", network_port=str(first))
                assert renamed["active"] and renamed["fingerprint"] != on["fingerprint"] and reachable(first)
                remote.counter.increment()
                assert remote.counter.state["count"] == 2
                undisturbed(2)

                moved = apply(network="true", network_names="localhost, lab-pc.test", network_port=str(second))
                assert moved["active"] and moved["port"] == second and reachable(second) and not reachable(first)
                bad = apply(network="true", network_names="not a name!", network_port=str(second))
                assert not bad["active"] and "not a computer name" in bad["problem"] and not reachable(second)
                undisturbed(2)

                back = apply(network="true", network_names="localhost, lab-pc.test", network_port=str(first))
                assert back["fingerprint"] == renamed["fingerprint"], "the certificate is kept"
            finally:
                remote.close()
            trust.trust(url, back["fingerprint"], system=False)
            with laborchestra.connect(url, PASSPHRASE) as remote:
                remote.counter.wait_ready(30)
                off = apply(network="false")
                assert not off["wanted"] and not off["active"] and not reachable(first)
                # switched off means off: whoever was connected from the network is not any more
                wait_for(lambda: not remote._async._hub._connected.is_set(), 40, "the remote connection to end")
            undisturbed(2)
            lab.counter.increment()
            assert lab.counter.state["count"] == 3


@pytest.mark.parametrize(
    "settings, reason",
    [
        ({"network_names": "https://lab-pc:5443"}, "not a computer name"),
        ({"network_names": ""}, "at least one name"),
        ({"network_port": "many"}, "port number"),
    ],
)
def test_a_network_that_cannot_be_set_up_leaves_the_server_running_locally(tmp_path, settings, reason):
    with Server(tmp_path, **settings) as server:
        network = server.network()
        assert network["wanted"] and not network["active"] and reason in network["problem"]
        assert reason in server.output()
        with pytest.raises(urllib.error.HTTPError):
            server.call("/api/certificate")


def test_a_taken_port_leaves_the_server_running_locally(tmp_path):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as taken:
        taken.bind(("0.0.0.0", 0))
        taken.listen()
        with Server(tmp_path, network_port=str(taken.getsockname()[1])) as server:
            network = server.network()
            assert not network["active"] and "cannot be used" in network["problem"]


def test_it_is_off_by_default_and_tokens_are_not_logged(tmp_path):
    with Server(tmp_path, network="") as server:
        network = server.network()
        assert not network["wanted"] and not network["active"] and network["urls"] == []
        urllib.request.urlopen(urllib.request.Request(f"{server.local}/hub/control/negotiate?negotiateVersion=1&protocol={PROTOCOL}&access_token={PASSPHRASE}", method="POST", data=b""), timeout=10)
        # (the line with the login link, which the server prints on purpose, aside)
        assert not [line for line in server.output().splitlines() if PASSPHRASE in line and not line.startswith("Login:")]


def test_the_system_commands_for_trusting(tmp_path):
    file, der = tmp_path / "c.pem", b"certificate"
    mac = trust.system_commands("add", file, "lab-pc", der, "darwin")[0]
    assert mac[:2] == ["security", "add-trusted-cert"] and "ssl" in mac and mac[-1] == str(file)
    assert trust.system_commands("add", file, "lab-pc", der, "win32") == [["certutil", "-user", "-addstore", "Root", str(file)]]
    assert trust.system_commands("remove", file, "lab-pc", der, "win32")[0][:4] == ["certutil", "-user", "-delstore", "Root"]
    with pytest.raises(trust.TrustError, match="64 hexadecimal"):
        trust.normalize_fingerprint("AB:CD")
