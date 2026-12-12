# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
# title: Thorlabs Kinesis / APT motion controllers
# maker: Thorlabs
# category: motion
"""KDC101, TDC001, KBD101, K10CR1, KST, LTS, BSC racks, KIM101 and the MFF flip mount; USB.

Thorlabs motion controllers that speak the APT protocol ("Kinesis" is Thorlabs' software for them): DC servo (KDC101, TDC001),
brushless DC (KBD101, TBD001), stepper (KST101, KST201, TST101, the K10CR1 rotation mount, the LTS150/LTS300 stages, and the BSC201,
BSC202 and BSC203 benchtop racks, one channel per occupied bay), piezo inertia motors (KIM101 with four channels, KIM001 with one) and
the MFF101/MFF102 flipper. At the start the controller is asked who it is (HW_REQ_INFO): its model decides how it is driven; a model
not in this list is an error that names it.

**Connection:** the controller's USB port is an FTDI chip that the computer sees as a serial port (115200 baud, 8N1, RTS/CTS
handshake). `port` is that port (Windows `COM5`, Linux `/dev/ttyUSB0`, macOS `/dev/cu.usbserial-27000001`), or the controller's
8-digit serial number (on its label), which finds the port whatever number it got. On Windows the device's "Load VCP" setting
(Device Manager, the USB Serial Converter's Advanced properties, installed with Kinesis or FTDI's driver) must be on, or no COM port
appears; on Linux the kernel's ftdi_sio driver knows Thorlabs' USB ID and the user must be allowed to open the port (group dialout).
Kinesis or APT must not have the controller open at the same time. (pylablib can talk to the chip through FTDI's D2XX library
instead; this driver does not need it.)

**Units and modes:** motor channels are linear (micrometres) or rotation (degrees). How many encoder counts (DC, brushless) or
microsteps (stepper) make a millimetre or a degree depends on the stage attached, so set the option `stage` ("MTS50-Z8", "Z825",
"PRM1-Z8", "DDS300", "DDR100", "ZST25", "NR360", ...: the table below, from the protocol document's section 8); the K10CR1 and LTS
know their own, and a KDC101/TDC001 usually reports its Z8/PRM1 stage. For a stage not in the table give `counts_per_unit` and
`stage_type` ("linear" or "rotation"). Velocities are in micrometres or degrees per second; the conversion to the controller's units differs by family (section 8:
DC servo and brushless `counts * T * 65536` per unit/s with T = 2048/6e6 s and 102.4e-6 s; the Trinamic steppers `microsteps *
53.68`). A stage that has to find its reference after power-up says so in `is_referenced` (the controller's "homed" bit); `home`
finds it. KIM channels are in step mode (unit "steps", counted by the controller from where it was switched on or `set_zero`; a piezo
inertia motor has no sensor), and a KIM101 moves one channel at a time (it enables one channel for a move). The flipper is a channel
of type "discrete" with slots 1 and 2.

**Behaviour:** status and positions are read every `poll_seconds`; a DC servo, brushless or KIM controller also gets the "server
alive" message then, which it wants at least once a second over USB. A move returns when the controller reports the channel at rest;
`stop` stops it with the profiled deceleration (a KIM: by a move to where it is, as pylablib does on hardware), the interrupted call
fails with InterruptedError and the state says where it stopped. A flipper cannot be stopped. Messages the controller sends by itself
(end of a move, status updates, error reports) are read past and never taken for a reply; an error report is logged. A lost port
makes the device offline and it reconnects by itself.

`simulate = True` runs a fake controller (the model in `simulate_model`) that answers the APT messages, so the simulation runs the
driver's own encoding and decoding; its moves take time, so `stop` can be tried.

Written from Thorlabs' "Thorlabs Motion Controllers Host-Controller Communications Protocol", Issue 39 (1 December 2024), with ideas
from pylablib's Thorlabs.kinesis (Alexey Shkarin; no code taken): the status and position messages it uses, stopping a KIM by a move,
the KDC101's stage code in the hardware information, the flipper's positions, the order of the Trinamic scales. Untested on hardware."""

import re
import struct
import threading
import time
from collections import defaultdict, namedtuple

from laborchestra import Device, action
from laborchestra.profiles import Positioner
from laborchestra.transport import ConnectionLost, Serial, Transport, TransportTimeout

# addresses (section 4 of the protocol document)
HOST, USB, RACK = 0x01, 0x50, 0x11


def bay_address(bay: int) -> int:
    """The address of a bay of a rack (BSC20x), counted from 0."""
    return 0x21 + bay


# message ids (the names of the protocol document)
HW_DISCONNECT, HW_REQ_INFO, HW_GET_INFO = 0x0002, 0x0005, 0x0006
HW_STOP_UPDATEMSGS, HW_NO_FLASH_PROGRAMMING = 0x0012, 0x0018
HW_RESPONSE, HW_RICHRESPONSE = 0x0080, 0x0081
RACK_REQ_BAYUSED, RACK_GET_BAYUSED = 0x0060, 0x0061
MOT_REQ_POSCOUNTER, MOT_GET_POSCOUNTER = 0x0411, 0x0412
MOT_SET_VELPARAMS, MOT_REQ_VELPARAMS, MOT_GET_VELPARAMS = 0x0413, 0x0414, 0x0415
MOT_REQ_STATUSBITS, MOT_GET_STATUSBITS = 0x0429, 0x042A
MOT_MOVE_HOME, MOT_MOVE_HOMED, MOT_MOVE_ABSOLUTE = 0x0443, 0x0444, 0x0453
MOT_MOVE_COMPLETED, MOT_MOVE_STOP, MOT_MOVE_STOPPED, MOT_MOVE_JOG = 0x0464, 0x0465, 0x0466, 0x046A
MOT_REQ_STATUSUPDATE, MOT_GET_STATUSUPDATE, MOT_ACK_USTATUSUPDATE = 0x0480, 0x0481, 0x0492
PZMOT_SET_PARAMS, PZMOT_REQ_PARAMS, PZMOT_GET_PARAMS = 0x08C0, 0x08C1, 0x08C2
PZMOT_MOVE_ABSOLUTE, PZMOT_MOVE_COMPLETED = 0x08D4, 0x08D6
PZMOT_REQ_STATUSUPDATE, PZMOT_GET_STATUSUPDATE, PZMOT_ACK_STATUSUPDATE = 0x08E0, 0x08E1, 0x08E2
PZ_POSCOUNTS, PZ_DRIVE, PZ_CHANENABLE = 0x05, 0x07, 0x2B  # sub-messages of PZMOT_SET/REQ/GET_PARAMS
ENDS = (MOT_MOVE_COMPLETED, MOT_MOVE_STOPPED, MOT_MOVE_HOMED, PZMOT_MOVE_COMPLETED)  # sent by the controller at the end of a move
NAMES = {v: k for k, v in list(globals().items()) if k.startswith(("HW_", "RACK_", "MOT_", "PZMOT_")) and isinstance(v, int)}

# status bits (MOT_GET_STATUSUPDATE / PZMOT_GET_STATUSUPDATE)
FORWARD_LIMIT, REVERSE_LIMIT, HOMING, HOMED = 0x01, 0x02, 0x200, 0x400
MOVING = 0x10 | 0x20 | 0x40 | 0x80 | HOMING | 0x20000000  # moving or jogging either way, homing, "active" (pylablib counts it as moving)
FAULTS = {"motor": {0x4000: "position error (blocked?)", 0x20000: "over temperature", 0x40000: "supply voltage too low",
                    0x80000: "commutation error", 0x1000000: "motor overload", 0x2000000: "encoder fault", 0x8000000: "supply current fault"},
          "piezo": {0x1000000: "excessive current", 0x2000000: "excessive temperature", 0x4000000: "abnormal stage movement",
                    0x8000000: "wrong stage detected"}}
ERROR = 0x40000000  # "an error condition", alone when none of the bits above says which

# models (by the start of the model number in the hardware information) and how they are driven
MODELS = [("KDC101", "dc"), ("TDC001", "dc"), ("KBD101", "brushless"), ("TBD001", "brushless"), ("KST101", "stepper"),
          ("KST201", "stepper"), ("TST101", "stepper"), ("K10CR", "stepper"), ("LTS", "stepper"), ("BSC20", "stepper"),
          ("KIM101", "piezo"), ("KIM001", "piezo"), ("MFF10", "flipper")]
SUPPORTED = "KDC101, TDC001, KBD101, TBD001, KST101, KST201, TST101, K10CR1, LTS150/300, BSC201/202/203, KIM101, KIM001 and MFF101/102"
SIMULATED_MODELS = ("KDC101", "TDC001", "KBD101", "TBD001", "KST101", "KST201", "TST101", "K10CR1", "LTS150", "LTS300", "BSC201",
                    "BSC202", "BSC203", "KIM101", "KIM001", "MFF101", "MFF102")
KEEP_ALIVE = {"dc": MOT_ACK_USTATUSUPDATE, "brushless": MOT_ACK_USTATUSUPDATE, "piezo": PZMOT_ACK_STATUSUPDATE}  # "server alive", over USB at least once a second


def family_of(model: str) -> str | None:
    """How a controller is driven ("dc", "brushless", "stepper", "piezo", "flipper"), from its model number; None: not known."""
    model = model.strip().upper()
    return next((family for prefix, family in MODELS if model.startswith(prefix)), None)


# Section 8 of the protocol document: velocity (and acceleration) in the controller's units per count per unit and second
T_DC, T_BRUSHLESS = 2048 / 6e6, 102.4e-6
VELOCITY = {"dc": T_DC * 65536, "brushless": T_BRUSHLESS * 65536, "stepper": 53.68}
ACCELERATION = {"dc": T_DC ** 2 * 65536, "brushless": T_BRUSHLESS ** 2 * 65536, "stepper": 1 / 90.9}

# Stages: counts (DC, brushless) or microsteps (Trinamic steppers) per mm or per degree, the kind, and the travel in mm where the
# name says it (moves outside are refused; the controller's own limits still apply). From section 8 of the protocol document,
# checked against pylablib's table; where they differ the document wins (noted).
_Z8, _Z6, _PRM1 = 34554.96, 24600.0, 1919.6418578623391  # Z8: pylablib (and an older issue of the document) has 34304
_TRINAMIC = 409600.0  # microsteps per turn of a 200-step motor (2048 per full step)
STAGES = {
    "dc": {"Z8": (_Z8, "linear"), "MTS25-Z8": (_Z8, "linear", 25), "MTS50-Z8": (_Z8, "linear", 50), "Z6": (_Z6, "linear"),
           "PRM1-Z8": (_PRM1, "rotation"), "PRM1TZ8": (_PRM1, "rotation"), "PRMTZ8": (_PRM1, "rotation")},
    "brushless": {"DDSM50": (2000.0, "linear", 50), "DDSM100": (2000.0, "linear", 100), "DDS220": (20000.0, "linear", 220),
                  "DDS300": (20000.0, "linear", 300), "DDS600": (20000.0, "linear", 600), "MLS203": (20000.0, "linear"),
                  "DDR100": (3276800 / 360, "rotation"), "DDR05": (2000000 / 360, "rotation"), "DDR25": (1440000 / 360, "rotation")},
    "stepper": {"ZST": (24 * 2048 * 40.866, "linear"), "ZFS": (24 * 2048 * 400 / 9, "linear"), "DRV001": (_TRINAMIC * 2, "linear"),
                "DRV208": (_TRINAMIC * 2, "linear"), "DRV013": (_TRINAMIC, "linear"), "DRV014": (_TRINAMIC, "linear"),
                "NRT100": (_TRINAMIC, "linear", 100), "NRT150": (_TRINAMIC, "linear", 150), "LTS150": (_TRINAMIC, "linear", 150),
                "LTS300": (_TRINAMIC, "linear", 300), "MLJ050": (_TRINAMIC, "linear"), "MLJ150": (_TRINAMIC, "linear"),
                "DRV113": (_TRINAMIC / 1.25, "linear"), "DRV114": (_TRINAMIC / 1.25, "linear"), "FW103": (_TRINAMIC / 360, "rotation"),
                "NR360": (_TRINAMIC * 66 / 360, "rotation"), "HDR50": (_TRINAMIC * 66 / 360, "rotation"), "K10CR1": (_TRINAMIC / 3, "rotation")},
}
STAGE_CODES = {6: "PRM1-Z8", 7: "MTS25-Z8", 8: "MTS50-Z8", 9: "Z825", 10: "Z812", 11: "Z806"}  # KDC101/TDC001: bytes 76-77 of the hardware information (pylablib; not in the document)

Scale = namedtuple("Scale", "name counts kind travel")  # counts per mm or per degree; travel in mm or None


def stage_names(family: str) -> str:
    """The stages of the table for a controller family, for a message."""
    short = {"Z8": "Z8xx", "Z6": "Z6xx", "ZST": "ZSTxx", "ZFS": "ZFSxx"}
    return ", ".join(sorted(short.get(k, k) for k in STAGES.get(family, {})))


def stage_scale(family: str, name: str) -> Scale:
    """The scale of a stage on a controller of this family; a ValueError that lists the stages when the name is not known."""
    key = name.strip().upper().replace("/M", "")
    travel = None
    if m := re.fullmatch(r"(Z8|Z6|ZST|ZFS)(\d+)(B|BV|E)?", key):  # actuators named by their travel: Z825B, ZST13, ZFS06
        key, travel = m.group(1), int(m.group(2))
    entry = STAGES.get(family, {}).get(key)
    if entry is None:
        raise ValueError(f"The stage '{name}' is not known for this controller ({family}): one of {stage_names(family)}; or give counts_per_unit and stage_type")
    return Scale(name.strip(), entry[0], entry[1], entry[2] if len(entry) > 2 else travel)


# --- messages ------------------------------------------------------------------------------------------------------------------
Message = namedtuple("Message", "id param1 param2 dest source data")  # data: None for a message of the header only


def encode(msg_id: int, param1: int = 0, param2: int = 0, dest: int = USB, source: int = HOST) -> bytes:
    """A message of the 6-byte header only: id, two parameter bytes, destination, source (little-endian)."""
    return struct.pack("<HBBBB", msg_id, param1, param2, dest, source)


def encode_data(msg_id: int, data: bytes, dest: int = USB, source: int = HOST) -> bytes:
    """A header that announces a data packet (its length; the destination with 0x80) and the packet."""
    return struct.pack("<HHBB", msg_id, len(data), dest | 0x80, source) + data


def parse_info(data: bytes) -> dict:
    """The data packet of HW_GET_INFO (84 bytes): serial number, model, type, firmware, number of channels, and the stage code that a
    KDC101 puts into bytes 76-77."""
    if len(data) < 84:
        raise ValueError(f"The hardware information is too short ({len(data)} bytes)")
    minor, interim, major = data[14], data[15], data[16]
    return {"serial_number": str(struct.unpack_from("<I", data, 0)[0]), "model": data[4:12].split(b"\0")[0].decode("ascii", "replace").strip(),
            "type": struct.unpack_from("<H", data, 12)[0], "firmware": f"{major}.{interim}.{minor}", "stage_code": struct.unpack_from("<H", data, 76)[0],
            "channels": struct.unpack_from("<H", data, 82)[0]}


class _Apt:
    """The controller's message stream: one question at a time, answered by the message whose id and source fit; messages the controller
    sends by itself in between (end of a move, status updates, error reports) are read past: ends are counted per channel, error reports
    go to `report`. After a timeout the bytes that come late are thrown away before the next message, so the stream stays in step."""

    def __init__(self, transport: Transport, report):
        self.t, self.report = transport, report
        self.ended = defaultdict(int)  # (source, channel ident) -> end-of-move messages seen
        self._late = False
        self._alive = 0.0

    def _catch_up(self) -> None:
        if self._late:
            self._late = False
            self.t.flush_input(wait=0.2)

    def send(self, message: bytes) -> None:
        with self.t.lock:
            self._catch_up()
            self.t.write_raw(message)

    def _receive(self, timeout: float) -> Message:
        head = self.t.read_bytes(6, timeout)
        msg_id, p1, p2, dest, source = struct.unpack("<HBBBB", head)
        if dest & 0x7F != HOST or (dest & 0x80 and p1 | p2 << 8 > 255):  # the stream is out of step: start again after it
            self._late = True
            raise TransportTimeout(f"Unreadable data from the controller ({head.hex(' ')})")
        data = self.t.read_bytes(p1 | p2 << 8, timeout) if dest & 0x80 else None
        return Message(msg_id, p1, p2, dest & 0x7F, source, data)

    def query(self, message: bytes, reply: int, source: int, timeout: float | None = None, match=None) -> Message:
        """Sends a message and returns the reply `reply` from `source` (for which `match` is true, if given)."""
        wait = self.t.timeout if timeout is None else timeout
        asked = NAMES.get(struct.unpack_from("<H", message)[0], "?")
        with self.t.lock:
            self._catch_up()
            self.t.write_raw(message)
            end = time.monotonic() + wait
            while True:
                try:
                    m = self._receive(max(end - time.monotonic(), 0.001))
                except TransportTimeout as e:
                    self._late = True
                    raise TransportTimeout(f"No answer from the controller to {asked} within {wait:g} s ({e})") from None
                if m.id == reply and m.source == source and (match is None or match(m)):
                    return m
                self._unasked(m)

    def _unasked(self, m: Message) -> None:
        if m.id in ENDS:
            channel = m.param1 if m.data is None else struct.unpack_from("<H", m.data)[0]
            self.ended[(m.source, channel)] += 1
        elif m.id == HW_RICHRESPONSE and m.data:
            code = struct.unpack_from("<H", m.data, 2)[0]
            text = m.data[4:].split(b"\0")[0].decode("ascii", "replace").strip()
            self.report(m.source, f"code {code}: {text}")
        elif m.id == HW_RESPONSE:
            self.report(m.source, f"code {m.param1 | m.param2 << 8} (an event that needs attention)")
        elif m.id == HW_DISCONNECT:
            raise ConnectionLost("The controller disconnected (HW_DISCONNECT)")
        # status updates (MOT_GET_STATUSUPDATE, ...) sent by themselves: the poll asks for the same values

    def keep_alive(self, message: bytes | None) -> None:
        """The "server alive" message, at most every 0.5 s (the controllers want it at least once a second over USB)."""
        if message is not None and time.monotonic() - self._alive > 0.5:
            self._alive = time.monotonic()
            self.send(message)


class _Channel:
    """What the driver knows of one channel: where to send its messages, its family and scale."""

    def __init__(self, dest: int, ident: int, family: str, scale: Scale | None, label: str):
        self.dest, self.ident, self.family, self.scale, self.label = dest, ident, family, scale, label
        self.lts = False  # an LTS stage reads status and position with MOT_REQ_STATUSUPDATE (it has no MOT_REQ_POSCOUNTER)

    def to_counts(self, value: float) -> int:
        return round(self.counts_of(value))

    def counts_of(self, value: float) -> float:
        """Counts (not rounded) of a position, or per second of a velocity."""
        if self.scale is None:
            return value  # steps of a piezo motor
        return value * self.scale.counts / (1000.0 if self.scale.kind == "linear" else 1.0)

    def from_counts(self, counts: int) -> float:
        if self.scale is None:
            return float(counts)
        if self.scale.kind == "linear":
            return round(counts * 1000.0 / self.scale.counts, 3)
        return round(counts / self.scale.counts, 5)

    def tolerance(self) -> int:
        """Counts within which a move counts as arrived: 1 um or 0.001 degree (a DC servo settles within a few counts)."""
        return 0 if self.scale is None else max(2, round(self.scale.counts / 1000.0))


# --- simulation ----------------------------------------------------------------------------------------------------------------
class _FakeController(Transport):
    """A controller that is not there, for `simulate`: it answers the APT messages of `model` as the protocol document describes them,
    moves its channels at their velocity (each its own, at the same time), sends the end-of-move messages by itself, stops on
    MOT_MOVE_STOP, and with `lost` the port is gone. A rack answers at 0x11 and its bays only; the others at 0x50."""

    PREFIX = {"KDC": 27, "KBD": 28, "KST": 26, "TDC": 83, "TBD": 67, "TST": 80, "K10": 55, "LTS": 45, "BSC": 70, "KIM": 97, "MFF": 37}

    def __init__(self, model: str, **kw):
        super().__init__(**kw)
        self.model, self.family = model, family_of(model)
        self.rack = model.startswith("BSC")
        count = {"BSC201": 1, "BSC202": 2, "BSC203": 3, "KIM101": 4}.get(model, 1)
        speed = {"dc": 80000.0, "brushless": 200000.0, "stepper": 1000000.0, "piezo": 500.0, "flipper": 1.0}.get(self.family, 1.0)
        self.axes = [{"from": 0, "to": 0, "t0": 0.0, "t1": 0.0, "end": None, "homed": False, "speed": speed, "acc": 1000} for _ in range(count)]
        if self.family == "flipper":
            self.axes[0]["from"] = self.axes[0]["to"] = 1  # at slot 1
        self.enabled = 0  # KIM: the channel enabled for moves (0: none)
        self.stage_code = 8 if self.family == "dc" else 0  # a KDC101 with an MTS50-Z8
        self.lost = False
        self._in, self._out, self._mutex = b"", b"", threading.RLock()

    def _open(self): pass
    def _close(self): pass

    def inject(self, message: bytes) -> None:
        """A message as if the controller sent it by itself (for tests)."""
        with self._mutex:
            self._out += message

    # the channels
    def _where(self, a: dict) -> int:
        if time.monotonic() >= a["t1"]:
            return a["to"]
        return round(a["from"] + (a["to"] - a["from"]) * (time.monotonic() - a["t0"]) / (a["t1"] - a["t0"]))

    def _start(self, a: dict, target: int, end: str, seconds: float | None = None) -> None:
        here, now = self._where(a), time.monotonic()
        a.update({"from": here, "to": target, "t0": now, "t1": now + (abs(target - here) / a["speed"] if seconds is None else seconds), "end": end})
        if end == "homed":
            a["homed"] = False

    def _bits(self, a: dict) -> int:
        moving = time.monotonic() < a["t1"]
        bits = 0x80000000 | 0x100  # enabled, connected
        if self.family == "flipper":
            return bits | (0x10 if moving else FORWARD_LIMIT if a["to"] == 1 else REVERSE_LIMIT)
        if moving:
            bits |= HOMING if a["end"] == "homed" else 0x10 if a["to"] > a["from"] else 0x20
        return bits | (HOMED if a["homed"] else 0)

    def _tick(self) -> None:
        """Ends moves that have arrived, with their messages."""
        for i, a in enumerate(self.axes):
            if a["end"] and time.monotonic() >= a["t1"]:
                end, a["end"] = a["end"], None
                src, ident = (bay_address(i), 1) if self.rack else (USB, 1 << i if self.family == "piezo" else 1)
                if end == "homed":
                    a["homed"] = True
                    self._out += encode(MOT_MOVE_HOMED, ident, 0, HOST, src)
                elif self.family == "piezo":
                    self._out += encode_data(PZMOT_MOVE_COMPLETED, struct.pack("<HiiI", ident, a["to"], 0, self._bits(a)), HOST, src)
                else:
                    self._out += encode_data(MOT_MOVE_COMPLETED, struct.pack("<HiHHI", ident, a["to"], 0, 0, self._bits(a)), HOST, src)

    # the protocol
    def _send(self, data: bytes) -> None:
        if self.lost:
            raise OSError("the device is gone")
        with self._mutex:
            self._in += data
            while len(self._in) >= 6:
                msg_id, p1, p2, dest, _ = struct.unpack_from("<HBBBB", self._in)
                length = (p1 | p2 << 8) if dest & 0x80 else 0
                if len(self._in) < 6 + length:
                    return
                payload, self._in = (self._in[6:6 + length] if dest & 0x80 else None), self._in[6 + length:]
                self._tick()
                self._handle(msg_id, p1, p2, dest & 0x7F, payload)

    def _axis(self, dest: int, ident: int) -> tuple[int, dict] | None:
        if self.rack:
            i = dest - 0x21
        elif dest != USB:
            return None
        else:
            i = {1: 0, 2: 1, 4: 2, 8: 3}.get(ident, -1) if self.family == "piezo" else ident - 1
        return (i, self.axes[i]) if 0 <= i < len(self.axes) else None

    def _handle(self, msg_id: int, p1: int, p2: int, dest: int, data: bytes | None) -> None:
        def reply(mid, payload=None, q1=0, q2=0):
            self._out += encode(mid, q1, q2, HOST, dest) if payload is None else encode_data(mid, payload, HOST, dest)

        if msg_id == HW_REQ_INFO and dest == (RACK if self.rack else USB):
            serial = self.PREFIX.get(self.model[:3], 99) * 1000000 + 12345
            info = struct.pack("<I8sHBBBB", serial, self.model.encode(), 16, 3, 0, 1, 0) + bytes(58) + struct.pack("<HHHH", self.stage_code, 1, 0, len(self.axes))
            return reply(HW_GET_INFO, info)
        if msg_id == RACK_REQ_BAYUSED and self.rack and dest == RACK:
            return reply(RACK_GET_BAYUSED, None, p1, 1 if p1 < len(self.axes) else 2)
        if msg_id == PZMOT_REQ_STATUSUPDATE and self.family == "piezo" and dest == USB:
            return reply(PZMOT_GET_STATUSUPDATE, b"".join(struct.pack("<HiiI", 1 << i, self._where(a), 0, self._bits(a) if self.enabled == i + 1 else self._bits(a) & ~0x80000000)
                                                          for i, a in enumerate(self.axes)).ljust(56, b"\0"))
        if msg_id in (PZMOT_REQ_PARAMS, PZMOT_SET_PARAMS) and self.family == "piezo" and dest == USB:
            sub, ident = (p1, p2) if msg_id == PZMOT_REQ_PARAMS else struct.unpack_from("<HH", data)
            if sub == PZ_CHANENABLE:
                if msg_id == PZMOT_SET_PARAMS:
                    self.enabled = ident
                else:
                    reply(PZMOT_GET_PARAMS, struct.pack("<HH", PZ_CHANENABLE, self.enabled))
                return
            found = self._axis(dest, ident)
            if found is None:
                return
            _, a = found
            if msg_id == PZMOT_SET_PARAMS:
                if sub == PZ_POSCOUNTS:
                    a["from"] = a["to"] = struct.unpack_from("<i", data, 4)[0]
                elif sub == PZ_DRIVE:
                    a["speed"], a["acc"] = float(struct.unpack_from("<i", data, 6)[0]), struct.unpack_from("<i", data, 10)[0]
                return
            if sub == PZ_POSCOUNTS:
                return reply(PZMOT_GET_PARAMS, struct.pack("<HHii", sub, ident, self._where(a), 0))
            if sub == PZ_DRIVE:
                return reply(PZMOT_GET_PARAMS, struct.pack("<HHHii", sub, ident, 110, round(a["speed"]), a["acc"]))
            return
        if msg_id == PZMOT_MOVE_ABSOLUTE and self.family == "piezo" and data:
            ident, target = struct.unpack_from("<Hi", data)
            found = self._axis(dest, ident)
            if found and self.enabled == found[0] + 1:  # a channel that is not enabled does not move
                self._start(found[1], target, "completed")
            return
        ident = struct.unpack_from("<H", data)[0] if data else p1
        found = self._axis(dest, ident)
        if found is None or self.family == "piezo":
            return  # nobody there, or a message this controller does not know: no answer, as the hardware
        _, a = found
        if msg_id == MOT_REQ_STATUSBITS:
            reply(MOT_GET_STATUSBITS, struct.pack("<HI", ident, self._bits(a)))
        elif msg_id == MOT_REQ_POSCOUNTER and self.family != "flipper":
            reply(MOT_GET_POSCOUNTER, struct.pack("<Hi", ident, self._where(a)))
        elif msg_id == MOT_REQ_STATUSUPDATE:
            reply(MOT_GET_STATUSUPDATE, struct.pack("<HiiIH12x", ident, self._where(a), self._where(a), self._bits(a), ident))
        elif msg_id == MOT_REQ_VELPARAMS and self.family in VELOCITY:
            reply(MOT_GET_VELPARAMS, struct.pack("<Hiii", ident, 0, a["acc"], round(a["speed"] * VELOCITY[self.family])))
        elif msg_id == MOT_SET_VELPARAMS and self.family in VELOCITY and data:
            _, _, acc, top = struct.unpack_from("<Hiii", data)
            a["acc"], a["speed"] = acc, max(top / VELOCITY[self.family], 1.0)
        elif msg_id == MOT_MOVE_ABSOLUTE and data and self.family != "flipper":
            self._start(a, struct.unpack_from("<i", data, 2)[0], "completed")
        elif msg_id == MOT_MOVE_HOME and self.family != "flipper":
            self._start(a, 0, "homed")
        elif msg_id == MOT_MOVE_JOG and self.family == "flipper" and p2 in (1, 2):
            self._start(a, p2, "completed", 0.0 if p2 == self._where(a) else 0.5)
        elif msg_id == MOT_MOVE_STOP and self.family != "flipper":
            here = self._where(a)
            a.update({"from": here, "to": here, "t1": 0.0, "end": None})
            self._out += encode_data(MOT_MOVE_STOPPED, struct.pack("<HiHHI", ident, here, 0, 0, self._bits(a)), HOST, dest)

    def _recv_some(self, timeout: float) -> bytes:
        end = time.monotonic() + timeout
        while True:
            if self.lost:
                raise OSError("the device is gone")
            with self._mutex:
                self._tick()
                if self._out:
                    out, self._out = self._out, b""
                    return out
            if time.monotonic() >= end:
                return b""
            time.sleep(0.003)


class _AptSerial(Serial):
    """The controller's FTDI serial port: 115200 baud, RTS/CTS; after opening, the purge and RTS of the document's section 2.1."""

    def __init__(self, port: str, timeout: float):
        super().__init__(port, 115200, rtscts=True, timeout=timeout, termination="", min_interval=0.003)  # 3 ms between messages, as pylablib

    def _open(self) -> None:
        super()._open()
        import serial

        try:
            time.sleep(0.05)
            self._serial.reset_input_buffer()
            self._serial.reset_output_buffer()
            time.sleep(0.05)
            self._serial.rts = True
        except (serial.SerialException, OSError) as e:
            self._close()
            raise ConnectionLost(f"Cannot prepare {self.port}: {e}") from e


def find_port(port: str) -> str:
    """The port itself, or for an 8-digit serial number the port whose USB serial number it is."""
    if not (port.isdigit() and len(port) >= 8):
        return port
    from serial.tools import list_ports

    for p in list_ports.comports():
        if (p.serial_number or "").upper().startswith(port):  # Windows may add a letter for the chip's interface (27000001A)
            return p.device
    raise ConnectionLost(f"No serial port belongs to the controller with serial number {port}: is it connected and on (on Windows: is 'Load VCP' set)?")


# --- the device ----------------------------------------------------------------------------------------------------------------
class ThorlabsKinesis(Device):
    """A Thorlabs APT/Kinesis motion controller. Positions are micrometres (linear), degrees (rotation), steps (KIM) or slots (flipper)."""

    profiles = [Positioner]

    port: str = ""  # COM5, /dev/ttyUSB0, or the controller's 8-digit serial number; not needed when simulating
    option_choices = {"port": "serial_ports"}
    stage: str = ""  # what a motor controller drives (MTS50-Z8, Z825, PRM1-Z8, DDS300, DDR100, ZST25, NR360, ...): one for all channels, or one per channel separated by commas; K10CR1 and LTS know their own
    counts_per_unit: float = 0.0  # instead of `stage`: encoder counts or microsteps per mm (linear) or per degree (rotation)
    stage_type: str = ""  # with counts_per_unit, and for a KIM's channels: "linear" or "rotation"
    simulate = False  # no hardware: a fake controller that answers the protocol
    simulate_model = "KDC101"  # with simulate: which controller (KDC101, TDC001, KBD101, TBD001, KST101, KST201, TST101, K10CR1, LTS150, LTS300, BSC201, BSC202, BSC203, KIM101, KIM001, MFF101, MFF102)
    poll_seconds = 0.5  # how often status and positions are read (with the controller's "server alive": keep it at most 1 s)
    timeout_s = 1.0  # for an answer
    move_timeout_s = 300.0  # for a move or homing to end; then it is stopped and fails

    state = {"simulated": False, "model": None, "serial_number": None, "firmware": None, "stages": None, "channels": []}  # stages: per channel, for a motor controller

    # --- connecting ----------------------------------------------------------------------------------------------------------
    def connect(self):
        if self.stage_type not in ("", "linear", "rotation"):
            raise ValueError(f"'stage_type' is \"linear\" or \"rotation\", not {self.stage_type!r}")
        if self.simulate:
            model = self.simulate_model.strip().upper()
            if model not in SIMULATED_MODELS:
                raise ValueError(f"simulate_model is one of {', '.join(SIMULATED_MODELS)}, not {self.simulate_model!r}")
            self._fake = _FakeController(model, timeout=self.timeout_s, termination="")
            link = self._fake
        elif not self.port:
            raise ValueError("Set the option 'port' (the controller's serial port, or its 8-digit serial number), or 'simulate' to run without hardware")
        else:
            link = _AptSerial(find_port(self.port.strip()), self.timeout_s)
        self._link = link.open()
        self.state["simulated"] = self.simulate
        self._apt = _Apt(self._link, self._controller_says)
        info, top = self._identify()
        model, family = info["model"], family_of(info["model"])
        if family is None:
            raise ValueError(f"The controller is a {model or 'model without a name'} (serial number {info['serial_number']}), which this driver does not drive: "
                             f"it drives {SUPPORTED}")
        self._keep_alive = KEEP_ALIVE.get(family)
        self.state.update(model=model, serial_number=info["serial_number"], firmware=info["firmware"])
        self._apt.send(encode(HW_NO_FLASH_PROGRAMMING, dest=top))  # the document: a client sends it when it starts
        self._apt.send(encode(HW_STOP_UPDATEMSGS, dest=top))  # no status updates by themselves: the driver asks

        if model.startswith("BSC"):
            bays = [b for b in range(max(info["channels"], 1)) if self._apt.query(encode(RACK_REQ_BAYUSED, b, 0, RACK), RACK_GET_BAYUSED, RACK).param2 == 1]
            if not bays:
                raise ValueError(f"The {model} reports no occupied bay")
            places = [(bay_address(b), 1, f"bay {b + 1}") for b in bays]
        elif family == "piezo":
            places = [(USB, 1 << i, f"channel {i + 1}") for i in range(4 if model.startswith("KIM101") else 1)]
        else:
            places = [(top, 1, None)]
        stages = [s.strip() for s in self.stage.split(",") if s.strip()]
        if len(stages) not in (0, 1, len(places)):
            raise ValueError(f"'stage' names {len(stages)} stages for {len(places)} channels: give one for all, or one per channel")
        self._channels = []
        for i, (dest, ident, label) in enumerate(places):
            scale = self._scale(model, family, info, stages[i if len(stages) > 1 else 0] if stages else "") if family in VELOCITY else None
            channel = _Channel(dest, ident, family, scale, label or f"channel {i}")
            channel.lts = model.startswith("LTS")
            self._channels.append(channel)
            if scale:
                self.log.info("Channel %d (%s): %s, %g counts per %s", i, channel.label, scale.name, scale.counts, "mm" if scale.kind == "linear" else "degree")
        self.state["stages"] = [c.scale.name for c in self._channels] if family in VELOCITY else None
        self.state["channels"] = [self._new_channel(c) for c in self._channels]
        self._locks = [threading.Lock() for _ in self._channels]  # one move per channel at a time; channels move at the same time
        self._stops = [threading.Event() for _ in self._channels]
        self._piezo_move = threading.Lock()  # a KIM101 drives one channel at a time
        self._enabled = None
        if family == "piezo":
            self._enabled = struct.unpack_from("<H", self._pz_ask(PZ_CHANENABLE, 0).data, 2)[0]
        for i in range(len(self._channels)):
            self._refresh(i)
            self._read_velocity(i)
        self.log.info("%s, serial number %s, firmware %s, %d channel(s)", model, info["serial_number"], info["firmware"], len(self._channels))

    def _identify(self) -> tuple[dict, int]:
        """HW_REQ_INFO to a single controller (0x50), else to a rack's motherboard (0x11)."""
        problem = None
        for dest, wait in ((USB, min(self.timeout_s, 0.5)), (RACK, self.timeout_s)):
            try:
                return parse_info(self._apt.query(encode(HW_REQ_INFO, dest=dest), HW_GET_INFO, dest, wait).data), dest
            except TransportTimeout as e:
                problem = e
        raise TransportTimeout(f"The controller does not say who it is (HW_REQ_INFO to 0x50 and 0x11): is it switched on, and is this its port? ({problem})")

    def _scale(self, model: str, family: str, info: dict, name: str) -> Scale:
        if self.counts_per_unit:
            if not self.stage_type:
                raise ValueError("With counts_per_unit, set 'stage_type' to \"linear\" (counts per mm) or \"rotation\" (counts per degree)")
            return Scale(name or "custom", float(self.counts_per_unit), self.stage_type, None)
        if not name:
            name = "K10CR1" if model.startswith("K10CR") else model if model.startswith("LTS") else STAGE_CODES.get(info["stage_code"], "") if family == "dc" else ""
            if name:
                self.log.info("The stage is %s (%s)", name, "reported by the controller" if family == "dc" else "the controller's own")
        if not name:
            raise ValueError(f"Set the option 'stage' to what the {model} drives ({stage_names(family)}), or give counts_per_unit and stage_type")
        return stage_scale(family, name)

    def _new_channel(self, c: _Channel) -> dict:
        if c.family == "flipper":
            return {"type": "discrete", "unit": "slot", "target_position": None, "actual_position": None, "is_moving": False, "status": "ok"}
        if c.family == "piezo":
            return {"type": self.stage_type or "linear", "unit": "steps", "mode": "step", "modes": ["step"], "target_position": None, "actual_position": None,
                    "is_moving": False, "velocity": None, "status": "ok"}
        unit = "um" if c.scale.kind == "linear" else "deg"
        entry = {"type": c.scale.kind, "unit": unit, "target_position": None, "actual_position": None, "is_moving": False, "is_referenced": False,
                 "velocity": None, "limit_switch": None, "status": "ok"}
        if c.label.startswith("bay"):
            entry["bay"] = int(c.label.split()[1])
        return entry

    def close(self):
        link = getattr(self, "_link", None)
        if link:
            link.close()

    def _controller_says(self, source: int, text: str) -> None:
        self.log.warning("The controller (address 0x%02X) reports %s", source, text)

    # --- reading ---------------------------------------------------------------------------------------------------------------
    def _pz_ask(self, sub: int, ident: int):
        return self._apt.query(encode(PZMOT_REQ_PARAMS, sub, ident), PZMOT_GET_PARAMS, USB, match=lambda m: m.data and struct.unpack_from("<H", m.data)[0] == sub)

    def _read(self, i: int) -> tuple[int, int | None]:
        """(status bits, position in counts; None for a flipper) of a channel."""
        c, apt = self._channels[i], self._apt
        apt.keep_alive(encode(self._keep_alive, dest=c.dest) if self._keep_alive else None)
        if c.family == "piezo":
            data = apt.query(encode(PZMOT_REQ_STATUSUPDATE), PZMOT_GET_STATUSUPDATE, USB).data
            k = c.ident.bit_length() - 1
            position, _, bits = struct.unpack_from("<iiI", data, 14 * k + 2)
            return bits, position
        if c.lts:
            data = apt.query(encode(MOT_REQ_STATUSUPDATE, c.ident, 0, c.dest), MOT_GET_STATUSUPDATE, c.dest).data
            position, _, bits = struct.unpack_from("<iiI", data, 2)
            return bits, position
        bits = struct.unpack_from("<I", apt.query(encode(MOT_REQ_STATUSBITS, c.ident, 0, c.dest), MOT_GET_STATUSBITS, c.dest).data, 2)[0]
        if c.family == "flipper":
            return bits, None
        return bits, struct.unpack_from("<i", apt.query(encode(MOT_REQ_POSCOUNTER, c.ident, 0, c.dest), MOT_GET_POSCOUNTER, c.dest).data, 2)[0]

    def _refresh(self, i: int) -> tuple[int, int | None]:
        """Reads a channel and puts it into the state; returns (status bits, position in counts)."""
        bits, counts = self._read(i)
        c, state = self._channels[i], self.state["channels"][i]
        if c.family == "flipper":
            slot = 1 if bits & FORWARD_LIMIT else 2 if bits & REVERSE_LIMIT else None  # the two positions are the two limit switches (pylablib)
            state["actual_position"] = None if slot is None else float(slot)
            if state["target_position"] is None and slot is not None:
                state["target_position"] = float(slot)
        else:
            state["actual_position"] = c.from_counts(counts)
            if state["target_position"] is None:
                state["target_position"] = state["actual_position"]
            if c.family != "piezo":
                state["is_referenced"] = bool(bits & HOMED)
                state["limit_switch"] = {FORWARD_LIMIT: "forward", REVERSE_LIMIT: "reverse", 3: "both"}.get(bits & 3)
        if not self._locks[i].locked():
            state["is_moving"] = bool(bits & MOVING)
        faults = [text for bit, text in FAULTS["piezo" if c.family == "piezo" else "motor"].items() if bits & bit] or (["the controller reports an error"] if bits & ERROR else [])
        state["status"] = f"error: {', '.join(faults)}" if faults else "ok"
        return bits, counts

    def _read_velocity(self, i: int) -> None:
        c, state = self._channels[i], self.state["channels"][i]
        if c.family == "piezo":
            state["velocity"] = float(struct.unpack_from("<i", self._pz_ask(PZ_DRIVE, c.ident).data, 6)[0])
        elif c.family in VELOCITY:
            top = struct.unpack_from("<i", self._apt.query(encode(MOT_REQ_VELPARAMS, c.ident, 0, c.dest), MOT_GET_VELPARAMS, c.dest).data, 10)[0]
            state["velocity"] = c.from_counts(top / VELOCITY[c.family])

    def _channel(self, channel: int) -> tuple[dict, _Channel]:
        if not isinstance(channel, int) or isinstance(channel, bool) or not 0 <= channel < len(self._channels):
            raise ValueError(f"There is no channel {channel!r} (0 to {len(self._channels) - 1})")
        return self.state["channels"][channel], self._channels[channel]

    # --- moving ----------------------------------------------------------------------------------------------------------------
    def _travel(self, i: int, send, target: int | None, what: str) -> None:
        """Sends a move with `send()` and returns when the channel is at rest again. `target` (counts, or the slot) decides that a move
        that never showed motion has arrived; None: homing."""
        state, c = self._channel(i)
        stop = self._stops[i]
        with self._locks[i], (self._piezo_move if c.family == "piezo" else _NoLock()):
            stop.clear()
            state["is_moving"] = True
            mark, start, seen, resent = self._apt.ended[(c.dest, c.ident)], time.monotonic(), False, False
            try:
                send()
                while True:
                    bits, counts = self._refresh(i)
                    moving = bool(bits & MOVING)
                    seen |= moving
                    elapsed = time.monotonic() - start
                    if stop.is_set() and moving and not resent:
                        self._send_stop(c, counts)  # the stop came before the controller had started
                        resent = True
                    there = target is not None and (bits & (FORWARD_LIMIT if target == 1 else REVERSE_LIMIT) if c.family == "flipper"
                                                    else abs(counts - target) <= c.tolerance())
                    if not moving and (seen or there or elapsed > 0.5 or (self._apt.ended[(c.dest, c.ident)] != mark and elapsed > 0.1)):
                        break
                    if elapsed > self.move_timeout_s:
                        self._send_stop(c, counts)
                        raise TimeoutError(f"Channel {i}: the {what} did not end within {self.move_timeout_s:g} s; stopped")
                    if not self.running:
                        raise RuntimeError("The device is shutting down")
                    time.sleep(0.05)
                if stop.is_set():
                    raise InterruptedError(f"Channel {i}: the {what} was stopped")
                if state["status"] != "ok":
                    raise RuntimeError(f"Channel {i}: {state['status'][7:]}")
                if target is None:
                    if not bits & HOMED:
                        raise RuntimeError(f"Channel {i}: homing ended without the stage being homed")
                elif not there:
                    side = state.get("limit_switch")
                    where = f"{state['actual_position']:g} {state['unit']}" if state["actual_position"] is not None else "between its slots"
                    raise RuntimeError(f"Channel {i} stopped at {where}, not at its target" + (f" (the {side} limit switch)" if side else ""))
            except InterruptedError:
                state["target_position"] = state["actual_position"]
                raise
            except (ConnectionLost, ValueError):
                raise
            except Exception as e:
                if state["status"] == "ok":
                    state["status"] = f"error: {e}"
                raise
            finally:
                state["is_moving"] = False

    def _send_stop(self, c: _Channel, counts: int | None) -> None:
        if c.family == "piezo":  # a KIM stops by a move to where it is (pylablib; the document lists MOT_MOVE_STOP for it, untried)
            self._apt.send(encode_data(PZMOT_MOVE_ABSOLUTE, struct.pack("<Hi", c.ident, counts)))
        elif c.family != "flipper":
            self._apt.send(encode(MOT_MOVE_STOP, c.ident, 2, c.dest))  # 2: profiled (with deceleration)

    def _go(self, i: int, value: float) -> None:
        state, c = self._channel(i)
        if c.family == "flipper":
            if value not in (1, 2):
                raise ValueError(f"Channel {i} is a flipper: its slots are 1 and 2, not {value:g}")
            state["target_position"] = float(value)
            return self._travel(i, lambda: self._apt.send(encode(MOT_MOVE_JOG, c.ident, int(value), c.dest)), int(value), "flip")
        if c.family == "piezo" and value != int(value):
            raise ValueError(f"Channel {i} moves in whole steps, not {value:g}")
        travel = c.scale.travel if c.scale else None
        if travel is not None and not 0 <= value <= travel * 1000:
            raise ValueError(f"Channel {i} ({c.scale.name}) travels 0 to {travel * 1000:g} um, not {value:g}")
        counts = c.to_counts(value)
        if not -2**31 <= counts < 2**31:
            raise ValueError(f"Channel {i}: {value:g} {state['unit']} is beyond the controller's position counter")
        state["target_position"] = float(value)
        if c.family == "piezo":
            def send():
                if self._enabled != c.ident.bit_length():  # a KIM moves only the channel that is enabled
                    self._apt.send(encode_data(PZMOT_SET_PARAMS, struct.pack("<HH", PZ_CHANENABLE, c.ident.bit_length())))
                    self._enabled = c.ident.bit_length()
                self._apt.send(encode_data(PZMOT_MOVE_ABSOLUTE, struct.pack("<Hi", c.ident, counts)))
        else:
            def send():
                self._apt.send(encode_data(MOT_MOVE_ABSOLUTE, struct.pack("<Hi", c.ident, counts), c.dest))
        self._travel(i, send, counts, "move")

    @action
    def set_position(self, channel: int, position: float):
        """Moves a channel to a position (um, degrees, steps or slot) and returns when it is there."""
        self._go(channel, position)

    @action
    def move_by(self, channel: int, distance: float):
        """Moves a channel by a distance from its target (negative: backwards) and returns when it is there; a flipper goes that many
        slots on."""
        state, _ = self._channel(channel)
        base = state["target_position"] if state["target_position"] is not None else state["actual_position"]
        if base is None:
            raise ValueError(f"Channel {channel}: where it is is not known yet")
        self._go(channel, base + distance)

    @action
    def home(self, channel: int):
        """Moves a channel to its reference (home) position and returns when it is there; `is_referenced` is then true."""
        state, c = self._channel(channel)
        if c.family not in VELOCITY:
            raise ValueError(f"Channel {channel} ({'a piezo inertia motor: set_zero sets its count to 0' if c.family == 'piezo' else 'a flipper'}) has no home")
        self._travel(channel, lambda: self._apt.send(encode(MOT_MOVE_HOME, c.ident, 0, c.dest)), None, "homing")
        state["target_position"] = state["actual_position"]

    @action
    def stop(self, channel: int | None = None):
        """Stops a move (one channel, or all) with the controller's deceleration and returns when it has ended; the interrupted move fails
        with InterruptedError and the channel's target is where it stopped. A flipper cannot be stopped: it finishes its transit."""
        indexes = list(range(len(self._channels))) if channel is None else [channel]
        for i in indexes:
            self._channel(i)
        for i in indexes:
            c = self._channels[i]
            self._stops[i].set()
            if c.family in VELOCITY:
                self._send_stop(c, None)
            elif c.family == "piezo" and self._locks[i].locked():
                self._send_stop(c, self._read(i)[1])  # to where it is now
        for i in indexes:
            if self._locks[i].acquire(timeout=self.move_timeout_s):  # the move has ended and the state says where it is
                self._locks[i].release()
        flipping = [i for i in indexes if self._channels[i].family == "flipper" and self.state["channels"][i]["is_moving"]]
        if channel is not None and self._channels[channel].family == "flipper":
            raise ValueError(f"Channel {channel} is a flipper, which cannot be stopped: it finishes its transit")
        if flipping:
            self.log.info("Channel(s) %s: a flipper finishes its transit", flipping)

    @action
    def set_velocity(self, channel: int, velocity: float):
        """The highest velocity of a channel's moves: um/s or degrees/s for a motor (the acceleration stays), steps per second for a KIM
        (1 to 2000). The controller keeps it until it is switched off."""
        state, c = self._channel(channel)
        if c.family == "flipper":
            raise ValueError(f"Channel {channel} is a flipper: it has a transit time, set on the unit, no velocity")
        if c.family == "piezo":
            if velocity != int(velocity) or not 1 <= velocity <= 2000:
                raise ValueError(f"A KIM's step rate is a whole number of steps per second, 1 to 2000, not {velocity:g}")
            with self._locks[channel]:
                _, _, volts, _, accn = struct.unpack_from("<HHHii", self._pz_ask(PZ_DRIVE, c.ident).data)
                self._apt.send(encode_data(PZMOT_SET_PARAMS, struct.pack("<HHHii", PZ_DRIVE, c.ident, volts, int(velocity), accn)))
                self._read_velocity(channel)
            return
        if not velocity > 0:
            raise ValueError(f"The velocity is above 0, not {velocity:g}")
        top = round(c.counts_of(velocity) * VELOCITY[c.family])
        if top >= 2**31:
            raise ValueError(f"{velocity:g} {state['unit']}/s is beyond what the controller can be told")
        with self._locks[channel]:
            _, low, accel, _ = struct.unpack_from("<Hiii", self._apt.query(encode(MOT_REQ_VELPARAMS, c.ident, 0, c.dest), MOT_GET_VELPARAMS, c.dest).data)
            self._apt.send(encode_data(MOT_SET_VELPARAMS, struct.pack("<Hiii", c.ident, low, accel, top), c.dest))
            self._read_velocity(channel)

    @action
    def set_zero(self, channel: int):
        """KIM only: from now on the count of this channel is 0 where the motor is (nothing moves)."""
        state, c = self._channel(channel)
        if c.family != "piezo":
            raise ValueError(f"Channel {channel} is not a piezo inertia motor: its position comes from the stage (home it)")
        with self._locks[channel]:
            self._apt.send(encode_data(PZMOT_SET_PARAMS, struct.pack("<HHii", PZ_POSCOUNTS, c.ident, 0, 0)))
            state["target_position"] = 0.0
            self._refresh(channel)

    @action
    def update_positions(self):
        """Reads status and position of every channel that is not moving (a move reads its own)."""
        for i, state in enumerate(self.state["channels"]):
            if not self._locks[i].acquire(blocking=False):
                continue
            try:
                self._refresh(i)
            except ConnectionLost:
                raise  # the port is gone: offline, and connect again
            except TransportTimeout as e:
                if not state["status"].startswith("error: no answer"):  # say it once, not at every poll
                    self.log.warning("Channel %d: could not read its status: %s", i, e)
                state["status"] = f"error: no answer ({e})"
            finally:
                self._locks[i].release()

    def run(self):
        while self.running:
            self.update_positions()
            if self.sleep(self.poll_seconds):
                break


class _NoLock:
    def __enter__(self): return self
    def __exit__(self, *exc): return False
