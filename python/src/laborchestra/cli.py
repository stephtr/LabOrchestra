"""The ``laborchestra`` command: trusts a server's certificate, and connects AI clients to a LabOrchestra server over MCP.

    laborchestra trust       --url https://lab-pc:5443 --fingerprint AB:CD:..   trust the server's certificate (once per computer)
    laborchestra mcp serve   --url https://lab-pc:5443            a local MCP server (stdio) that forwards to the server's /mcp
    laborchestra mcp install --url https://lab-pc:5443 --token .. sets up Claude Code / Claude Desktop / a project file on this computer
    laborchestra dev devices/gauge.py                              runs a device of the server in this process, to debug it
    laborchestra new procedure scan --template parameter_scan --device rf --action set_frequency
                                                                   a file from a template in the workspace of the server on this computer
                                                                   (also: new device, new service, new widget, new plugin)
    laborchestra check [files]                                     finds mistakes in device, procedure and widget files, without a server

The token is made in the dashboard of LabOrchestra (Settings, Access, AI access) and can be given as ``--token`` or in ``LABORCHESTRA_MCP_TOKEN``.
Everything the AI may do is decided by the server (its mode and the token's); this program only carries messages.

Every command reads an option that is not given from the environment: --url from LABORCHESTRA_URL, --token from LABORCHESTRA_TOKEN (the
passphrase, or a worker's token; for mcp an MCP token, LABORCHESTRA_MCP_TOKEN). Without either, new, dev, worker and connect() use the server
on this computer and its passphrase; trust and mcp need an address.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import ssl
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

from . import PROTOCOL, __version__, _tls
from .errors import LabOrchestraError
from . import trust as _trust

NAME = "laborchestra"
TOKEN_ENV = "LABORCHESTRA_MCP_TOKEN"


def mcp_url(url: str) -> str:
    url = url.rstrip("/")
    return url if url.endswith("/mcp") else url + "/mcp"


# --- serve: stdio <-> HTTP ----------------------------------------------------------------------------------------------
def _error(message_id, code: int, text: str) -> dict:
    return {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": text}}


def forward(url: str, token: str, line: str, context: ssl.SSLContext | None = None, timeout: float = 180.0) -> list[str]:
    """Sends one message to the server and returns the messages to write back (none for a notification)."""
    try:
        message = json.loads(line)
    except json.JSONDecodeError:
        return [json.dumps(_error(None, -32700, "Parse error"))]
    message_id = message.get("id") if isinstance(message, dict) else None
    request = urllib.request.Request(
        mcp_url(url),
        data=line.encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            body = response.read().decode()
            kind = response.headers.get("Content-Type", "")
            if response.status == 202 or not body.strip():
                return []
            if "text/event-stream" in kind:
                return [chunk[5:].strip() for chunk in body.splitlines() if chunk.startswith("data:") and chunk[5:].strip()]
            return [json.dumps(json.loads(body))]
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")
        try:
            detail = json.loads(detail).get("error", detail)
        except (json.JSONDecodeError, AttributeError):
            pass
        why = {401: "The token was not accepted: make a new one in the dashboard of LabOrchestra (Settings, Access, AI access).", 403: str(detail)}.get(e.code, f"HTTP {e.code}: {detail}")
        return [json.dumps(_error(message_id, -32000, why))] if message_id is not None else []
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        text = _tls.not_trusted(reason.verify_message, url) if isinstance(reason, ssl.SSLCertVerificationError) else f"Cannot reach LabOrchestra at {url}: {reason}"
        return [json.dumps(_error(message_id, -32000, text))] if message_id is not None else []


def serve(url: str, token: str, ca_file: str | None = None, stdin=None, stdout=None) -> int:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    context = _tls.context(url, ca_file) if url.startswith("https") else None
    lock = threading.Lock()
    workers: list[threading.Thread] = []

    def handle(line: str) -> None:
        for out in forward(url, token, line, context):
            with lock:
                stdout.write(out + "\n")
                stdout.flush()

    for line in stdin:
        if line.strip():
            worker = threading.Thread(target=handle, args=(line,), daemon=True)  # a long wait_for must not hold up the next message
            worker.start()
            workers.append(worker)
    for worker in workers:
        worker.join()
    return 0


# --- install ------------------------------------------------------------------------------------------------------------
def desktop_config_path() -> Path:
    if os.environ.get("LABORCHESTRA_CLAUDE_DESKTOP_CONFIG"):  # for tests and unusual installations
        return Path(os.environ["LABORCHESTRA_CLAUDE_DESKTOP_CONFIG"])
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / "Claude/claude_desktop_config.json"
    return Path.home() / ".config/Claude/claude_desktop_config.json"


def bridge_command(url: str, bridge: str) -> tuple[str, list[str]]:
    """The command that Claude Desktop starts (it only knows local programs): our bridge, from this Python or through uvx."""
    if bridge == "uvx":
        return "uvx", ["--from", "laborchestra", "laborchestra", "mcp", "serve", "--url", url]
    return sys.executable, ["-m", "laborchestra.cli", "mcp", "serve", "--url", url]


def install_desktop(url: str, token: str, bridge: str, path: Path | None = None, name: str = NAME) -> Path:
    path = path or desktop_config_path()
    config = {}
    if path.exists():
        try:
            config = json.loads(path.read_text("utf-8") or "{}")
        except json.JSONDecodeError as e:
            raise SystemExit(f"{path} is not valid JSON ({e}): fix or remove it, nothing was changed")
    command, args = bridge_command(url, bridge)
    config.setdefault("mcpServers", {})[name] = {"command": command, "args": args, "env": {TOKEN_ENV: token}}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(config, indent=2) + "\n", "utf-8")
    temporary.replace(path)
    return path


def install_claude_code(url: str, token: str, claude: str | None = None, name: str = NAME) -> str:
    """Registers the server for the user in Claude Code (HTTP, the token as a header); returns what ran."""
    claude = claude or os.environ.get("LABORCHESTRA_CLAUDE") or shutil.which("claude")
    if not claude:
        raise FileNotFoundError("Claude Code (`claude`) was not found on this computer")
    subprocess.run([claude, "mcp", "remove", name, "--scope", "user"], capture_output=True, text=True)  # a former registration, if any
    add = [claude, "mcp", "add", "--transport", "http", "--scope", "user", name, mcp_url(url), "--header", f"Authorization: Bearer {token}"]
    done = subprocess.run(add, capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError((done.stderr or done.stdout).strip() or f"`claude mcp add` failed ({done.returncode})")
    return "claude mcp add --transport http --scope user {} {} --header 'Authorization: Bearer ***'".format(name, mcp_url(url))


def install_project(url: str, directory: Path, name: str = NAME) -> Path:
    """A `.mcp.json` for a project folder (Claude Code): the token stays in an environment variable, so the file can be committed."""
    path = directory / ".mcp.json"
    config = json.loads(path.read_text("utf-8")) if path.exists() else {}
    config.setdefault("mcpServers", {})[name] = {"type": "http", "url": mcp_url(url), "headers": {"Authorization": f"Bearer ${{{TOKEN_ENV}}}"}}
    path.write_text(json.dumps(config, indent=2) + "\n", "utf-8")
    return path


def install(args) -> int:
    token = args.token or os.environ.get(TOKEN_ENV)
    if not token and args.client != "project":
        print(f"A token is needed: --token or {TOKEN_ENV} (make one in the dashboard of LabOrchestra: Settings, Access, AI access).", file=sys.stderr)
        return 2
    clients = ["claude-code", "claude-desktop"] if args.client == "all" else [args.client]
    failed = 0
    for client in clients:
        try:
            if client == "claude-code":
                print("Claude Code:", install_claude_code(args.url, token, args.claude))
                print("  Start a new Claude Code session; /mcp shows the connection.")
            elif client == "claude-desktop":
                path = install_desktop(args.url, token, args.bridge, Path(args.desktop_config) if args.desktop_config else None)
                print(f"Claude Desktop: written to {path}\n  Quit and start Claude Desktop again.")
            else:
                path = install_project(args.url, Path(args.project or "."))
                print(f"Project file written: {path}\n  Set {TOKEN_ENV} in the environment that starts Claude Code.")
        except (FileNotFoundError, RuntimeError, OSError) as e:
            failed += 1
            print(f"{client}: {e}", file=sys.stderr)
    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    """All commands and options (also read by the documentation's generator; ``dev`` has its own, see ``dev.build_parser``)."""
    parser = argparse.ArgumentParser(prog="laborchestra", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"laborchestra {__version__} (protocol {PROTOCOL})")
    top = parser.add_subparsers(dest="command", required=True)
    mcp = top.add_parser("mcp", help="connect an AI client to LabOrchestra").add_subparsers(dest="action", required=True)
    for action, help_text in (("serve", "a local MCP server (stdio) that forwards to LabOrchestra"), ("install", "set up an AI client on this computer")):
        sub = mcp.add_parser(action, help=help_text)
        sub.add_argument("--url", help="the LabOrchestra server, e.g. https://lab-pc:5443 (or LABORCHESTRA_URL)")
        sub.add_argument("--token", help=f"an MCP token (or {TOKEN_ENV})")
        sub.set_defaults(parser=sub)
    serve_parser = mcp.choices["serve"]
    serve_parser.add_argument("--ca-file", help="a CA file for a certificate from your IT (or LABORCHESTRA_CA_FILE); a LabOrchestra certificate is trusted with laborchestra trust")
    install_parser = mcp.choices["install"]
    install_parser.add_argument("--client", choices=["claude-code", "claude-desktop", "all", "project"], default="all", help="what to set up (default: all that are found; project: a .mcp.json in this folder)")
    install_parser.add_argument("--bridge", choices=["python", "uvx"], default="python", help="how Claude Desktop starts the bridge: with this Python, or through uvx (default: python)")
    install_parser.add_argument("--project", help="folder for --client project (default: here)")
    install_parser.add_argument("--claude", help="path of the claude program (default: found on the PATH)")
    install_parser.add_argument("--desktop-config", help="claude_desktop_config.json (default: where Claude Desktop keeps it)")
    new = top.add_parser("new", help="make something new in the workspace of the server on this computer").add_subparsers(dest="what", required=True)
    plugin = new.add_parser("plugin", help="a project for a C# plugin (devices that run inside the server)")
    plugin.add_argument("name", help="its name, like a C# class: Camera")
    device = new.add_parser("device", help="a Python device from a template (devices/<id>.py); it is added and starts simulated")
    device.add_argument("id", help="its id, snake_case: vacuum_gauge")
    device.add_argument("--template", default="blank", help="blank (default), pressure_sensor, frequency_generator, positioner, or one of the workspace's templates/device/")
    device.add_argument("--connection", default="none", choices=["none", "serial", "tcp", "visa"], help="how it talks to the instrument (default: none)")
    device.add_argument("--python", help="the Python version or interpreter of its environment")
    service = new.add_parser("service", help="a background service from a template (services/<id>.py); it is added and starts")
    service.add_argument("id", help="its id, snake_case: pressure_upload")
    service.add_argument("--template", default="blank", help="blank (default), uploader, slack_notifier, slack_pumps, particle_name, or the workspace's own")
    service.add_argument("--python", help="the Python version or interpreter of its environment")
    procedure = new.add_parser("procedure", help="a procedure from a template (procedures/<name>.py)")
    procedure.add_argument("name", help="its name, snake_case: detuning_scan")
    procedure.add_argument("--template", default="blank", help="blank (default), parameter_scan (needs --device and --action), analysis, or the workspace's own")
    procedure.add_argument("--device", help="parameter_scan: the device whose action it steps")
    procedure.add_argument("--action", help="parameter_scan: the action, with a number parameter (set_frequency)")
    widget = new.add_parser("widget", help="a widget from a template (widgets/<name>.tsx)")
    widget.add_argument("name", help="its name, snake_case: big_pressure")
    widget.add_argument("--template", default="blank", help="blank (default), device_control, or the workspace's own")
    for sub in (plugin, device, service, procedure, widget):
        sub.add_argument("--url", help="the server (or LABORCHESTRA_URL; default: the one on this computer)")
        sub.add_argument("--token", help="its passphrase (or LABORCHESTRA_TOKEN; default: read from the settings of the server on this computer)")
    top.add_parser("check", help="find mistakes in device, service, procedure and widget files, without hardware or a server (see laborchestra check --help)", add_help=False)
    top.add_parser("worker", help="run a device in this process, connected to a server (a worker on another computer; see laborchestra worker --help)", add_help=False)
    top.add_parser("dev", help="run a device of the server in this process, for debugging (see laborchestra dev --help)", add_help=False)
    trusting = top.add_parser("trust", help="trust the certificate of a LabOrchestra server on this computer")
    trusting.add_argument("--url", required=True, help="the server, e.g. https://lab-pc:5443")
    trusting.add_argument("--fingerprint", help="SHA-256 fingerprint, as the LabOrchestra computer shows it (required unless --remove)")
    trusting.add_argument("--remove", action="store_true", help="stop trusting it")
    trusting.add_argument("--python-only", action="store_true", help="do not change the system's trust (browsers)")
    trusting.set_defaults(parser=trusting)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    given = sys.argv[1:] if argv is None else list(argv)
    if given[:1] == ["worker"]:  # the options are the worker's own
        from . import worker

        worker.main(given[1:])  # ends the process with the worker's exit code
    if given[:1] == ["dev"]:  # has options of its own
        from . import dev

        return dev.main(given[1:])
    if given[:1] == ["check"]:  # has options of its own
        from . import check

        return check.main(given[1:])
    args = parser.parse_args(argv)
    if args.command == "new":
        from ._local import find_server
        from .lab import Lab

        call = {
            "plugin": lambda: ("scaffold_plugin", args.name),
            "device": lambda: ("scaffold_device", args.template, args.id, args.connection, args.python),
            "service": lambda: ("scaffold_service", args.template, args.id, args.python),
            "procedure": lambda: ("scaffold_procedure", args.template, args.name, args.device, args.action),
            "widget": lambda: ("scaffold_widget", args.template, args.name),
        }[args.what]()
        try:
            url, token = find_server(args.url, args.token)
            with Lab(url, token, name="cli") as lab:
                made = lab._run(lab._async._hub.invoke(*call))
        except LabOrchestraError as e:
            print(getattr(e, "message", None) or e, file=sys.stderr)
            return 1
        if args.what == "plugin":
            print(f"Created {made['project']}\n\n"
                  f"  cd \"{made['path']}\" && dotnet build     (needs the .NET SDK)\n"
                  f"  The plugin lands in {made['output']}, which the server watches: the driver '{made['driver']}' is there at once.\n"
                  f"  README.md in that folder says how to add the device, replace the plugin while the server runs, and debug it.")
        else:
            after = {
                "device": f"The device '{args.id if args.what == 'device' else ''}' is added and runs simulated; edit the file, then restart it on the Devices page.",
                "service": "The service is added and running; it restarts by itself when the file changes.",
                "procedure": "It is on the Procedures page; every run uses the file as it is saved.",
                "widget": "The server builds it at every save; it is offered under \"Add widget\".",
            }[args.what]
            print(f"Created {made['path']}\n  {after}\n  laborchestra check \"{made['path']}\" finds mistakes without starting it.")
        return 0
    if args.command == "trust":
        if not args.remove and not args.fingerprint:
            args.parser.error("--fingerprint is needed: read it on the LabOrchestra computer (tray menu, Settings, Network tab)")
        try:
            if args.remove:
                _trust.untrust(args.url, system=not args.python_only)
            else:
                _trust.trust(args.url, args.fingerprint, system=not args.python_only)
        except (_trust.TrustError, ValueError, OSError) as e:
            print(e, file=sys.stderr)
            return 1
        return 0
    args.url = args.url or os.environ.get("LABORCHESTRA_URL")
    if not args.url:
        args.parser.error("--url is needed (or LABORCHESTRA_URL): the LabOrchestra server, e.g. https://lab-pc:5443")
    if args.action == "serve":
        token = args.token or os.environ.get(TOKEN_ENV)
        if not token:
            print(f"A token is needed: --token or {TOKEN_ENV}", file=sys.stderr)
            return 2
        return serve(args.url, token, args.ca_file)
    return install(args)


if __name__ == "__main__":
    sys.exit(main())
