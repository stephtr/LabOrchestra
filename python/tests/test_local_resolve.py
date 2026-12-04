"""``laborchestra.connect()`` on the lab PC finds the passphrase of the server installed there, and never sends it to another computer."""

import json

from laborchestra._local import resolve


def settings(tmp_path, monkeypatch, **values):
    file = tmp_path / "config.json"
    file.write_text(json.dumps({"version": 1, **values}))
    monkeypatch.setenv("LABORCHESTRA_CONFIG_FILE", str(file))
    monkeypatch.delenv("LABORCHESTRA_URL", raising=False)
    monkeypatch.delenv("LABORCHESTRA_TOKEN", raising=False)


def test_local_server_without_token_uses_its_passphrase(tmp_path, monkeypatch):
    settings(tmp_path, monkeypatch, passphrase="secret", urls="http://*:6001")
    assert resolve() == ("http://127.0.0.1:6001", "secret")
    assert resolve("http://localhost:6001") == ("http://localhost:6001", "secret")


def test_passphrase_is_read_from_the_data_folder(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "passphrase").write_text("from-file\n")
    settings(tmp_path, monkeypatch, data_dir="data")
    assert resolve() == ("http://127.0.0.1:5095", "from-file")


def test_another_computer_never_gets_the_local_passphrase(tmp_path, monkeypatch):
    settings(tmp_path, monkeypatch, passphrase="secret")
    assert resolve("https://lab-pc:5443") == ("https://lab-pc:5443", None)


def test_given_token_or_environment_wins(tmp_path, monkeypatch):
    settings(tmp_path, monkeypatch, passphrase="secret")
    assert resolve(token="mine") == ("http://127.0.0.1:5095", "mine")
    assert resolve(token="") == ("http://127.0.0.1:5095", "")
    monkeypatch.setenv("LABORCHESTRA_TOKEN", "env")
    assert resolve()[1] == "env"


def test_nothing_installed_gives_no_token(tmp_path, monkeypatch):
    monkeypatch.setenv("LABORCHESTRA_CONFIG_FILE", str(tmp_path / "missing.json"))
    monkeypatch.delenv("LABORCHESTRA_URL", raising=False)
    monkeypatch.delenv("LABORCHESTRA_TOKEN", raising=False)
    assert resolve() == ("http://127.0.0.1:5095", None)
