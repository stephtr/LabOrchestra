"""The signing tool (packaging/sign): it makes the update keys and the signed version file, whose reading code is the tray app's own. Throwaway
keys in a temporary folder; the repository's update-keys.json is never touched."""

import base64
import io
import json
import os
import stat
import subprocess
import sys
import tarfile
import zipfile

import pytest

from helpers import DOTNET, ROOT

TOOL = ROOT / "packaging" / "sign"
DLL = TOOL / "bin" / "Release" / "net11.0" / "laborchestra-sign.dll"
PASSPHRASE = "a throwaway passphrase"
COMMIT = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture(scope="module")
def built():
    done = subprocess.run([DOTNET, "build", str(TOOL), "-c", "Release", "-v", "q", "--nologo"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


def tool(*arguments, ok=True, passphrase=PASSPHRASE):
    environment = {**os.environ, "LABORCHESTRA_SIGNING_PASSPHRASE": passphrase}
    done = subprocess.run([DOTNET, str(DLL), *map(str, arguments)], capture_output=True, text=True, encoding="utf-8", env=environment, timeout=120, stdin=subprocess.DEVNULL)
    assert (done.returncode == 0) == ok, f"{arguments}: {done.returncode}\n{done.stdout}\n{done.stderr}"
    return done.stdout if ok else done.stderr


def make_keys(folder):
    keys_file = folder / "update-keys.json"
    keys_file.write_text('{"keys": []}')
    tool("keys", "--folder", folder / "private", "--keys-file", keys_file)
    return folder / "private", keys_file


def make_packages(folder, version="1.2.0", commits=(COMMIT,) * 3):
    """Three archives shaped like releases, as far as the tool reads them: each says what it is in its release.json."""
    folder.mkdir(exist_ok=True)
    for platform, commit in zip(("linux-x64", "osx-arm64", "win-x64"), commits):
        name = f"LabOrchestra-{version}-{platform}"
        inside = f"{name}/LabOrchestra.app/Contents/Resources/server" if platform.startswith("osx") else f"{name}/versions/{version}"
        info = json.dumps({"name": "LabOrchestra", "version": version, "protocol": 1, "layout": 1, "platform": platform, "commit": commit}).encode()
        files = {f"{inside}/release.json": info, f"{inside}/LabOrchestra.Server": b"not really " + platform.encode()}
        if platform.startswith("win"):
            with zipfile.ZipFile(folder / f"{name}.zip", "w") as z:
                for path, content in files.items():
                    z.writestr(path, content)
        else:
            with tarfile.open(folder / f"{name}.tar.gz", "w:gz") as t:
                for path, content in files.items():
                    entry = tarfile.TarInfo(path)
                    entry.size = len(content)
                    t.addfile(entry, io.BytesIO(content))
    return folder


@pytest.fixture(scope="module")
def keys(built, tmp_path_factory):
    return make_keys(tmp_path_factory.mktemp("keys"))


def sign(keys, packages, ok=True, key="release", **more):
    private, keys_file = keys
    notes = packages / "notes.md"
    notes.write_text("- something new, with umlauts: Ü\n", encoding="utf-8")
    return tool("sign", "--packages", packages, "--base-url", "https://example.org/download/v1.2.0", "--notes", notes,
                "--key", private / f"{key}.key.pem", "--keys-file", keys_file, ok=ok, **more)


def test_the_keys_are_encrypted_and_not_overwritten(keys, tmp_path):
    private, keys_file = keys
    entries = json.loads(keys_file.read_text())["keys"]
    assert [e["name"] for e in entries] == ["release", "spare"]
    for name in ("release", "spare"):
        text = (private / f"{name}.key.pem").read_text()
        assert text.startswith("-----BEGIN ENCRYPTED PRIVATE KEY-----")
        if sys.platform != "win32":
            assert stat.S_IMODE((private / f"{name}.key.pem").stat().st_mode) == 0o600
    # a keys file that has keys is what released copies believe
    assert "could not be updated" in tool("keys", "--folder", tmp_path / "again", "--keys-file", keys_file, ok=False)
    assert "not overwritten" in tool("keys", "--folder", private, "--keys-file", keys_file, "--replace", ok=False)
    empty = tmp_path / "update-keys.json"
    empty.write_text('{"keys": []}')
    assert "git repository" in tool("keys", "--folder", ROOT / "packaging" / "private", "--keys-file", empty, ok=False)
    assert "12 characters" in tool("keys", "--folder", tmp_path / "weak", "--keys-file", empty, ok=False, passphrase="short")
    assert not (tmp_path / "weak").exists()


def test_a_signed_version_file_is_believed_and_describes_the_packages(keys, tmp_path):
    packages = make_packages(tmp_path / "packages")
    output = sign(keys, packages)
    assert "LabOrchestra 1.2.0, channel stable" in output and "WARNING" in output  # no such tag here
    file = packages / "stable.json"
    checked = tool("verify", file, "--packages", packages, "--keys-file", keys[1])
    assert "Good signature: LabOrchestra 1.2.0" in checked and checked.count("is the signed file") == 3
    payload = json.loads(base64.b64decode(json.loads(file.read_text())["payload"]))
    assert payload["commit"] == COMMIT and payload["layout"] == 1 and "Ü" in payload["notes"]
    windows = payload["packages"]["win-x64"]
    assert windows["url"] == "https://example.org/download/v1.2.0/LabOrchestra-1.2.0-win-x64.zip"
    assert windows["size"] == (packages / "LabOrchestra-1.2.0-win-x64.zip").stat().st_size

    # the spare key is believed too
    sign(keys, packages, key="spare")
    tool("verify", file, "--keys-file", keys[1])

    # another package under the same name
    (packages / "LabOrchestra-1.2.0-win-x64.zip").write_bytes(b"something else")
    assert "not the file that was signed" in tool("verify", file, "--packages", packages, "--keys-file", keys[1], ok=False)


def test_a_version_file_that_was_changed_or_signed_by_someone_else_is_refused(keys, tmp_path):
    packages = make_packages(tmp_path / "packages")
    sign(keys, packages)
    file = packages / "stable.json"
    envelope = json.loads(file.read_text())

    payload = json.loads(base64.b64decode(envelope["payload"]))
    payload["packages"]["win-x64"]["url"] = "https://attacker.example/bad.zip"
    changed = tmp_path / "changed.json"
    changed.write_text(json.dumps({**envelope, "payload": base64.b64encode(json.dumps(payload).encode()).decode()}))
    assert "not signed with a key" in tool("verify", changed, "--keys-file", keys[1], ok=False)

    unsigned = tmp_path / "unsigned.json"
    unsigned.write_text(json.dumps({**envelope, "signatures": []}))
    assert "not signed with a key" in tool("verify", unsigned, "--keys-file", keys[1], ok=False)

    (tmp_path / "other").mkdir()
    others = make_keys(tmp_path / "other")
    assert "not signed with a key" in tool("verify", file, "--keys-file", others[1], ok=False)
    # and a key that the app does not know cannot make a version file at all
    private, _ = others
    assert "not signed with a key" in sign((private, keys[1]), packages, ok=False)

    for broken in ("not json", "{}", '{"format": 1, "payload": "%%", "signatures": []}'):
        changed.write_text(broken)
        assert "cannot be read" in tool("verify", changed, "--keys-file", keys[1], ok=False)
    changed.write_text(json.dumps({**envelope, "format": 2}))
    assert "newer format" in tool("verify", changed, "--keys-file", keys[1], ok=False)


def test_a_test_release_cannot_pass_as_a_stable_one(keys, tmp_path):
    packages = make_packages(tmp_path / "packages", version="1.3.0-rc.1")
    sign(keys, packages)
    file = packages / "preview.json"
    tool("verify", file, "--channel", "preview", "--keys-file", keys[1])
    assert "channel 'preview'" in tool("verify", file, "--keys-file", keys[1], ok=False)


def test_a_stable_release_is_also_signed_for_those_who_follow_the_test_versions(keys, tmp_path):
    packages = make_packages(tmp_path / "packages")
    sign(keys, packages)
    stable, preview = (json.loads(base64.b64decode(json.loads((packages / f).read_text())["payload"])) for f in ("stable.json", "preview.json"))
    assert stable["channel"] == "stable" and preview["channel"] == "preview"
    assert {**stable, "channel": ""} == {**preview, "channel": ""}  # the same version, the same files
    tool("verify", packages / "preview.json", "--channel", "preview", "--packages", packages, "--keys-file", keys[1])
    # a test version is for the test channel only
    candidate = make_packages(tmp_path / "candidate", version="1.3.0-rc.1")
    sign(keys, candidate)
    assert (candidate / "preview.json").exists() and not (candidate / "stable.json").exists()


def test_only_a_whole_release_of_one_commit_is_signed(keys, tmp_path):
    mixed = make_packages(tmp_path / "mixed", commits=(COMMIT, COMMIT, "f" * 40))
    assert "differ in 'commit'" in sign(keys, mixed, ok=False)
    partial = make_packages(tmp_path / "partial")
    (partial / "LabOrchestra-1.2.0-win-x64.zip").unlink()
    assert "a package each" in sign(keys, partial, ok=False)
    assert not (mixed / "stable.json").exists() and not (partial / "stable.json").exists()
    incomplete = make_packages(tmp_path / "incomplete")
    with zipfile.ZipFile(incomplete / "LabOrchestra-1.2.0-win-x64.zip", "w") as z:
        z.writestr("x/versions/1.2.0/release.json", json.dumps({"name": "LabOrchestra", "version": "1.2.0", "platform": "win-x64", "protocol": 1, "layout": 1}))
    assert "does not say its 'commit'" in sign(keys, incomplete, ok=False)
    whole = make_packages(tmp_path / "whole")
    assert "Wrong passphrase" in sign(keys, whole, ok=False, passphrase="not the passphrase at all")
    assert not (whole / "stable.json").exists()
