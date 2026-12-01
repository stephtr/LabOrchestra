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
from helpers import DEVICES, PASSPHRASE, build_server, free_port, launch
from laborchestra import _tls, cli, trust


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
        env = {f"LABORCHESTRA_{name.upper()}": value for name, value in self.settings.items()}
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
        urllib.request.urlopen(urllib.request.Request(f"{server.local}/hub/control/negotiate?negotiateVersion=1&protocol=1&access_token={PASSPHRASE}", method="POST", data=b""), timeout=10)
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
