"""The instrument network: a DHCP server that writes down every device that asks and answers only the ones that were allowed. A fake network card
(the only one there is, on loopback) and a client made here, which speaks the protocol of a real device."""

import json
import socket
import struct

import pytest

import laborchestra
from helpers import PASSPHRASE, build_server, free_port, launch, stop_server, wait_for
from laborchestra import RemoteError

MAC = "00:11:22:33:44:55"


def packet(kind, mac=MAC, xid=0x1234, options=(), ciaddr="0.0.0.0"):
    raw = bytes(int(b, 16) for b in mac.split(":"))
    head = struct.pack("!BBBBIHH4s4s4s4s16s64s128s", 1, 1, 6, 0, xid, 0, 0x8000, socket.inet_aton(ciaddr), b"\0" * 4, b"\0" * 4, b"\0" * 4, raw, b"", b"")
    body = bytes([99, 130, 83, 99, 53, 1, kind])
    for code, value in options:
        body += bytes([code, len(value)]) + value
    return head + body + b"\xff"


def parse(data):
    options, i = {}, 240
    while data[i] != 255:
        options[data[i]] = data[i + 2 : i + 2 + data[i + 1]]
        i += 2 + data[i + 1]
    return {"type": options[53][0], "yiaddr": socket.inet_ntoa(data[16:20]), "options": options}


def ask(port, message, wait=1.0):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.settimeout(wait)
        client.sendto(message, ("127.0.0.1", port))
        try:
            return parse(client.recvfrom(1500)[0])
        except TimeoutError:
            return None


def test_only_allowed_devices_get_an_answer_and_every_request_is_written_down(tmp_path):
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    workspace.mkdir()
    # a device whose options hold an address (its file need not exist: only the entry is read)
    (workspace / "devices.json").write_text(json.dumps({"devices": {"generator": {"file": "devices/none.py", "config": {"host": "127.0.0.21"}}}}))
    port, url = free_port(), f"http://127.0.0.1:{free_port()}"
    web = socket.socket()  # a device with a web page: the probe for port 80 is pointed at this listener (loopback addresses other than 127.0.0.1 do not exist everywhere)
    web.bind(("127.0.0.1", 0))
    web.listen()
    env = {"LABORCHESTRA_DHCP_TEST_ADAPTER": "127.0.0.1/255.255.255.0", "LABORCHESTRA_DHCP_PORT": str(port), "LABORCHESTRA_DHCP_REPLY_TO_SENDER": "1",
           "LABORCHESTRA_WEB_PROBE_TEST": f"127.0.0.1:{web.getsockname()[1]}"}
    process, log = launch(workspace, data, url, env=env)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            call = lambda method, *args: lab._run(lab._async._hub.invoke(method, *args))
            status = lambda: call("get_instrument_network")
            assert status()["enabled"] is False and status()["adapters"][0]["id"] == "test"
            call("set_instrument_network", True, "test", None, None, 3600)
            assert status()["pool_start"] == "127.0.0.20" and status()["problem"] is None

            discover = lambda **kw: packet(1, options=[(60, b"Pico"), (12, b"ps6000")], **kw)
            # nobody is allowed yet: no answer, but the request is written down (the server needs a moment to start listening)
            wait_for(lambda: status()["unknown"] or ask(port, discover(), 0.3) is None and status()["unknown"], 30, "the first request to be written down")
            assert ask(port, discover()) is None
            unknown = status()["unknown"]
            assert [(u["mac"], u["vendor_class"], u["hostname"]) for u in unknown] == [(MAC, "Pico", "ps6000")] and unknown[0]["count"] >= 2

            # allowed: it gets the next free address, its name, and the network's mask
            device = call("allow_network_device", MAC, "picoscope", None)
            assert device["ip"] == "127.0.0.20" and status()["unknown"] == []
            wait_for(lambda: status()["devices"][0]["web"] is True, 10, "the probe finds a web page on port 80")  # the page shows a button to open it
            offer = ask(port, discover())
            assert offer["type"] == 2 and offer["yiaddr"] == "127.0.0.20"
            assert offer["options"][12] == b"picoscope" and socket.inet_ntoa(offer["options"][1]) == "255.255.255.0" and struct.unpack("!I", offer["options"][51])[0] == 3600
            server_id = offer["options"][54]
            accept = ask(port, packet(3, options=[(50, socket.inet_aton("127.0.0.20")), (54, server_id)]))
            assert accept["type"] == 5 and accept["yiaddr"] == "127.0.0.20"
            # another address than the one it was given is refused; an offer of another server being taken is none of our business
            assert ask(port, packet(3, options=[(50, socket.inet_aton("127.0.0.99")), (54, server_id)]))["type"] == 6
            assert ask(port, packet(3, options=[(50, socket.inet_aton("127.0.0.20")), (54, socket.inet_aton("10.1.1.1"))])) is None
            assert status()["devices"][0]["name"] == "picoscope" and status()["devices"][0]["last_seen"]

            # a second device, a chosen address, and mistakes
            other = "aa:bb:cc:00:00:01"
            assert call("allow_network_device", other, "laser_1", "127.0.0.50")["ip"] == "127.0.0.50"
            for args, message in [((MAC, "laser_1", None), "used by"), (("aa:bb:cc:00:00:02", "x", "127.0.0.50"), "belongs to"), (("aa:bb:cc:00:00:02", "x", "10.0.0.5"), "not in the network"),
                                  (("aa:bb:cc:00:00:02", "Not Snake", None), "must be written like"), (("nonsense", "x", None), "hardware address")]:
                with pytest.raises(RemoteError, match=message):
                    call("allow_network_device", *args)

            # the device says the address is taken: no answer for a while, and the list says why; a new address ends that
            assert ask(port, packet(4, options=[(50, socket.inet_aton("127.0.0.20")), (54, server_id)])) is None
            pico = lambda: next(d for d in status()["devices"] if d["mac"] == MAC)
            wait_for(lambda: pico()["problem"], 10, "the decline to be shown")
            assert "taken by another device" in pico()["problem"] and ask(port, discover(), 0.5) is None
            # changed: another name and address; the device that holds the new address in its options is named
            call("allow_network_device", MAC, "pico_scope", "127.0.0.21")
            row = pico()
            assert (row["name"], row["ip"], row["problem"], row["used_by"]) == ("pico_scope", "127.0.0.21", None, ["generator"])
            assert ask(port, discover())["yiaddr"] == "127.0.0.21"
            with pytest.raises(RemoteError, match="longer than 63"):
                call("allow_network_device", MAC, "a" * 64, None)
            # the lists of IP-address options in device dialogs offer the allowed devices
            assert {"value": "127.0.0.21", "label": "pico_scope (127.0.0.21)"} in call("list_ip_addresses")

            # ignored devices stay unanswered and leave the list of new ones; forgetting makes them new again
            third = "aa:bb:cc:00:00:09"
            assert ask(port, packet(1, mac=third)) is None and [u["mac"] for u in status()["unknown"]] == [third]
            call("ignore_network_device", third)
            assert status()["unknown"] == [] and [u["mac"] for u in status()["ignored"]] == [third]
            call("forget_network_device", third)
            assert ask(port, packet(1, mac=third)) is None and [u["mac"] for u in status()["unknown"]] == [third]
            # shown again: new again, with what it said about itself kept
            call("ignore_network_device", third)
            call("unignore_network_device", third)
            assert status()["ignored"] == [] and [u["mac"] for u in status()["unknown"]] == [third]

            # switched off: nobody is answered any more
            call("set_instrument_network", False, "test", None, None, None)
            wait_for(lambda: ask(port, discover(), 0.3) is None, 15, "the server to stop answering")
    finally:
        print(stop_server(process, log, workspace, url))
        web.close()
    saved = json.loads((data / "instrument-network.json").read_text())
    assert saved["devices"][MAC]["name"] == "pico_scope" and saved["devices"][MAC]["ip"] == "127.0.0.21"


def test_a_link_local_network_keeps_out_of_the_reserved_addresses(tmp_path):
    """169.254.0.0/16 is a fine network for instruments when its card has a fixed address; its first and last 256 addresses are reserved (RFC 3927)."""
    build_server()
    workspace, data = tmp_path / "workspace", tmp_path / "data"
    workspace.mkdir()
    (workspace / "devices.json").write_text(json.dumps({"devices": {}}))
    url = f"http://127.0.0.1:{free_port()}"
    env = {"LABORCHESTRA_DHCP_TEST_ADAPTER": "169.254.5.1/255.255.0.0", "LABORCHESTRA_DHCP_PORT": str(free_port())}
    process, log = launch(workspace, data, url, env=env)
    try:
        with laborchestra.connect(url, PASSPHRASE) as lab:
            call = lambda method, *args: lab._run(lab._async._hub.invoke(method, *args))
            call("set_instrument_network", False, "test", None, None, None)  # chooses the card without switching on (no such address here to listen on)
            info = call("get_instrument_network")
            assert (info["pool_start"], info["pool_end"]) == ("169.254.1.20", "169.254.1.250") and info["adapters"][0]["unfit"] is None
            assert call("allow_network_device", MAC, "picoscope", None)["ip"] == "169.254.1.20"
            for ip in ("169.254.0.7", "169.254.255.7"):
                with pytest.raises(RemoteError, match="reserved"):
                    call("allow_network_device", "aa:bb:cc:00:00:01", "laser_1", ip)
            with pytest.raises(RemoteError, match="reserved"):
                call("set_instrument_network", False, "test", "169.254.0.20", "169.254.0.250", None)
            assert call("allow_network_device", "aa:bb:cc:00:00:01", "laser_1", "169.254.9.9")["ip"] == "169.254.9.9"
    finally:
        print(stop_server(process, log, workspace, url))
