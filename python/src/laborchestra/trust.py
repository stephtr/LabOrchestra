"""``laborchestra trust``: makes this computer trust the certificate of one LabOrchestra server.

The certificate is fetched from the server itself, so the connection says nothing about whether it is the right one. What does is the
fingerprint, read on the LabOrchestra computer and given here: nothing is installed unless they match.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import socket
import ssl
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

from . import _tls


class TrustError(Exception):
    pass


def normalize_fingerprint(text: str) -> str:
    plain = "".join(c for c in text if c not in ": -\t\n").upper()
    if len(plain) != 64 or any(c not in "0123456789ABCDEF" for c in plain):
        raise TrustError("A fingerprint is the SHA-256 of the certificate: 64 hexadecimal digits, as the LabOrchestra computer shows it")
    return ":".join(plain[i : i + 2] for i in range(0, 64, 2))


def fingerprint(der: bytes) -> str:
    return normalize_fingerprint(hashlib.sha256(der).hexdigest())


def fetch(url: str, timeout: float = 10.0) -> bytes:
    """The certificate that the server shows (DER), taken without believing it."""
    host, port = _tls.host_and_port(url)
    anyone = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    anyone.check_hostname = False
    anyone.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, port), timeout) as raw, anyone.wrap_socket(raw, server_hostname=host) as secure:
            return secure.getpeercert(binary_form=True)
    except (OSError, ssl.SSLError) as e:
        raise TrustError(f"Cannot get the certificate of {url}: {e}. Is network access switched on there, and is the address right?")


def check_name(url: str, pem: str, timeout: float = 10.0) -> None:
    """A connection that believes only this certificate: finds out that it is not for the name used here before anything is installed."""
    host, port = _tls.host_and_port(url)
    only = ssl.create_default_context(cadata=pem)
    try:
        with socket.create_connection((host, port), timeout) as raw, only.wrap_socket(raw, server_hostname=host):
            pass
    except ssl.SSLCertVerificationError as e:
        raise TrustError(f"The certificate cannot be used for '{host}': {e.verify_message}. Use one of the addresses that the LabOrchestra computer shows (or add this name there).")
    except (OSError, ssl.SSLError) as e:
        raise TrustError(f"Cannot connect to {url}: {e}")


def system_commands(action: str, file: Path, host: str, der: bytes, platform: str | None = None) -> list[list[str]] | None:
    """What adds the certificate to (or removes it from) the current user's trust, which browsers use. None: nothing that can be done here."""
    platform = platform or sys.platform
    if platform == "darwin":
        if action == "add":  # for TLS only; macOS asks for the password
            return [["security", "add-trusted-cert", "-r", "trustRoot", "-p", "ssl", "-k", str(Path.home() / "Library/Keychains/login.keychain-db"), str(file)]]
        return [["security", "remove-trusted-cert", str(file)]]
    if platform == "win32":
        if action == "add":  # Windows asks for confirmation; for this user only
            return [["certutil", "-user", "-addstore", "Root", str(file)]]
        return [["certutil", "-user", "-delstore", "Root", hashlib.sha1(der).hexdigest()]]  # certutil names certificates by SHA-1
    database = Path.home() / ".pki/nssdb"  # what Chrome and Edge read on Linux
    if shutil.which("certutil") and database.is_dir():
        name = f"LabOrchestra {host}"
        if action == "add":
            return [["certutil", "-d", f"sql:{database}", "-A", "-t", "P,,", "-n", name, "-i", str(file)]]
        return [["certutil", "-d", f"sql:{database}", "-D", "-n", name]]
    return None


def run_system(commands: list[list[str]]) -> None:
    for command in commands:
        try:
            done = subprocess.run(command, capture_output=True, text=True)
        except OSError as e:
            raise TrustError(f"{command[0]} could not be run: {e}")
        if done.returncode != 0:
            raise TrustError((done.stderr or done.stdout).strip() or f"{command[0]} failed ({done.returncode})")


def trust(url: str, expected: str, system: bool = True, say=print) -> Path:
    if urlsplit(url).scheme != "https":
        raise TrustError("Give the https address of the server, such as https://lab-pc:5443")
    expected = normalize_fingerprint(expected)
    der = fetch(url)
    found = fingerprint(der)
    if found != expected:
        raise TrustError(
            "THE FINGERPRINTS DO NOT MATCH. Nothing was changed.\n"
            f"  you gave:         {expected}\n  the server shows: {found}\n"
            "Either the server has a new certificate (read the fingerprint on the LabOrchestra computer again), or something between you and it pretends to be it."
        )
    pem = ssl.DER_cert_to_PEM_cert(der)
    check_name(url, pem)
    file = _tls.trusted_file(url)
    file.parent.mkdir(parents=True, exist_ok=True)
    temporary = file.with_suffix(".tmp")
    temporary.write_text(pem, "ascii")
    temporary.replace(file)
    say(f"Saved for Python (scripts, remote workers, the MCP bridge): {file}")
    host, _ = _tls.host_and_port(url)
    if system:
        commands = system_commands("add", file, host, der)
        if commands is None:
            say(f"Browsers here are not set up automatically: import {file} in the browser's certificate settings.")
        else:
            say("Adding it for this user's browsers (the system may ask you to confirm)…")
            try:
                run_system(commands)
                say("Browsers that use the system's trust accept it now (restart a running browser).")
            except TrustError as e:
                raise TrustError(f"Python trusts the server now, but adding it for the browsers failed: {e}")
        say("Firefox may use its own list: import the file under Settings › Certificates.")
    say(f"Programs built on Node.js (Claude Code connected directly) need the environment variable NODE_EXTRA_CA_CERTS={file}")
    return file


def untrust(url: str, system: bool = True, say=print) -> None:
    file = _tls.trusted_file(url)
    if not file.is_file():
        raise TrustError(f"No certificate was saved for {url} on this computer")
    host, _ = _tls.host_and_port(url)
    if system:
        der = ssl.PEM_cert_to_DER_cert(file.read_text("ascii"))
        commands = system_commands("remove", file, host, der)
        if commands:
            try:
                run_system(commands)
            except TrustError as e:
                say(f"Not removed from the system's trust (it may not be there): {e}")
    os.remove(file)
    say(f"This computer no longer trusts the saved certificate of {url}")
