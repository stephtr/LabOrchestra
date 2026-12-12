"""The SCPI function generator driver: a simulated Keysight 33522B on a real socket (the driver's own SCPI code), and the command tables
of the other families fed with the replies their manuals give."""
import importlib.util
import threading

import pytest

from helpers import ROOT, wait_for
from laborchestra.worker import coerce_config


def load():
    spec = importlib.util.spec_from_file_location("scpi_function_generator", ROOT / "drivers" / "scpi_function_generator.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def generator(module, prepare=None, **config):
    """A simulated generator; ``prepare(fake)`` changes the instrument before the device connects (as the front panel would)."""
    module.ScpiFunctionGenerator._fake = module._SimulatedKeysight()
    if prepare:
        prepare(module.ScpiFunctionGenerator._fake)
    device = module.ScpiFunctionGenerator()
    device._setup("fg", coerce_config(module.ScpiFunctionGenerator, {"simulate": True, "timeout_s": 0.5, "poll_s": 0.05, **config}))
    device.connect()
    return device


@pytest.fixture
def module():
    m = load()
    yield m
    if m.ScpiFunctionGenerator._fake:
        m.ScpiFunctionGenerator._fake.server.stop()


def test_connect_reads_everything_sets_vpp_and_switches_no_output(module):
    def front_panel(fake):
        fake.outputs[1]["on"] = True  # left on: connecting must not switch it off
        fake.outputs[2].update(amplitude=2.0, function="SQU", square_duty=30.0)  # shown in Vrms at the front panel

    device = generator(module, front_panel)
    fake = module.ScpiFunctionGenerator._fake
    one, two = device.state["channels"]
    assert device.state["family"] == "keysight_33500" and device.state["model"] == "33522B" and device.state["simulated"] is True
    assert one["is_on"] is True and two["is_on"] is False
    assert two["amplitude"] == pytest.approx(2.0) and two["function"] == "square" and two["duty_cycle"] == pytest.approx(30.0)
    assert one["load"] == 50.0 and one["frequency_max"] == 30e6 and one["amplitude_max"] == 10.0 and one["functions"][0] == "sine"
    sent = fake.server.commands
    assert "SOUR2:VOLT:UNIT VPP" in sent and "UNIT:ANGL DEG" in sent  # the profile's units, set where the instrument has a unit setting
    assert not [c for c in sent if c.startswith("OUTP") and not c.endswith("?")]  # nothing switched, on or off

    fake.outputs[1]["frequency"] = 123.0  # somebody turns the knob
    thread = threading.Thread(target=device.run)
    thread.start()
    try:
        wait_for(lambda: device.state["channels"][0]["frequency"] == 123.0, 5, "the change at the instrument")
    finally:
        device._stop.set()
        thread.join(5)


def test_settings_reach_the_instrument_and_the_state_says_what_it_did(module):
    device = generator(module)
    fake = module.ScpiFunctionGenerator._fake
    device.set_function(1, "pulse")
    device.set_frequency(1, 12345.5)
    device.set_amplitude(1, 2.5)
    device.set_offset(1, -0.5)
    device.set_duty_cycle(1, 20.0)  # of the pulse, since the function is pulse
    device.set_function(0, "square")
    device.set_duty_cycle(0, 40.0)
    device.set_phase(0, -90.0)
    device.set_on(1, True)
    assert {"SOUR2:FUNC PULS", "SOUR2:FREQ 12345.5", "SOUR2:VOLT 2.5", "SOUR2:VOLT:OFFS -0.5", "SOUR2:FUNC:PULS:DCYC 20",
            "SOUR1:FUNC:SQU:DCYC 40", "SOUR1:PHAS -90", "OUTP2 ON"} <= set(fake.server.commands)
    two = device.state["channels"][1]
    assert (two["function"], two["frequency"], two["amplitude"], two["offset"], two["duty_cycle"], two["is_on"]) == ("pulse", 12345.5, 2.5, -0.5, 20.0, True)
    assert device.state["channels"][0]["phase"] == -90.0 and fake.outputs[2]["pulse_duty"] == 20.0 and fake.outputs[1]["square_duty"] == 40.0

    device.set_load(1, None)  # high impedance: the instrument shows twice the amplitude, and the limits double
    assert two["load"] is None and two["amplitude"] == pytest.approx(5.0) and two["amplitude_max"] == 20.0
    assert "OUTP2:LOAD INF" in fake.server.commands


def test_refusals_name_the_value_and_the_limit(module):
    device = generator(module)
    fake = module.ScpiFunctionGenerator._fake
    before = len(fake.server.commands)
    for call, text in ((lambda: device.set_frequency(0, 50e6), "Frequency 50 MHz is outside 1 µHz to 30 MHz"),
                       (lambda: device.set_amplitude(0, 12.0), "Amplitude 12 Vpp is outside 1 mVpp to 10 Vpp \\(into 50 ohm\\)"),
                       (lambda: device.set_function(0, "triangle"), "not one of"),
                       (lambda: device.set_on(2, True), "no channel 2"),
                       (lambda: device.set_load(0, 0.5), "outside 1 to 10000 ohm")):
        with pytest.raises(ValueError, match=text):
            call()
    assert len(fake.server.commands) == before  # refused before anything was sent

    device.set_amplitude(0, 8.0)
    with pytest.raises(ValueError, match=r"refused the offset 3 V on channel 0: -222,\"Data out of range;value clipped to upper limit\" \(it is at 1 V now\)"):
        device.set_offset(0, 3.0)  # 8 Vpp leaves +-1 V of offset into 50 ohm: the instrument clips and says so
    assert device.state["channels"][0]["offset"] == pytest.approx(1.0)


def test_a_lost_connection_is_a_connection_error_so_the_device_goes_offline(module):
    device = generator(module)
    fake = module.ScpiFunctionGenerator._fake
    fake.server.refuse_for(5)
    fake.server.drop()
    with pytest.raises(ConnectionError):
        device._read_all()
    assert device.state["channels"][0]["frequency"] == 1e3  # the last values stay


def test_without_an_address_it_says_what_to_set(module):
    device = module.ScpiFunctionGenerator()
    device._setup("fg", coerce_config(module.ScpiFunctionGenerator, {}))
    with pytest.raises(ValueError, match="'host'.*'resource'.*'port'.*'simulate'"):
        device.connect()


class Recorder:
    """What the driver writes, and the replies of the instrument's manual."""

    def __init__(self, replies):
        self.replies, self.sent = replies, []

    def write(self, command, wait=False):
        self.sent.append(command + (";*OPC?" if wait else ""))

    def query(self, command):
        self.sent.append(command)
        return self.replies[command]


def test_the_family_comes_from_the_identity():
    m = load()
    for idn, key in (("Keysight Technologies,33622A,MY0,1", "keysight_33500"), ("Agilent Technologies,33220A,MY0,2.02", "keysight_33200"),
                     ("Rigol Technologies,DG1062Z,DG1ZA000000001,00.01.03", "rigol_dg1000z"), ("Rigol Technologies,DG832,DG8,00.01", "rigol_dg1000z"),
                     ("RIGOL TECHNOLOGIES,DG1022 ,DG1D1,00.03", "rigol_dg1000"), ("TEKTRONIX,AFG31021,C100101,SCPI:99.0 FV:1.0", "tektronix_afg3000"),
                     ("TEKTRONIX,AFG3022C,C0,SCPI:99.0", "tektronix_afg3000"), ("TEKTRONIX,AFG1062,1331030,SCPI:99.0 FV:2.0.0", "tektronix_afg1000"),
                     ("GW INSTEK, AFG-2225, SN:XXXXXXXX,V1.00", "gw_instek_afg2225"), ("GW INSTEK,AFG-2125,SN:1,V1", "gw_instek_afg2000"),
                     ("Siglent Technologies,SDG2042X,SDG2XCA0,2.01.01.35R3", "siglent_sdg"), ("Acme,FG-1,0,1", None)):
        assert m.family_of(idn) == key, idn
    assert m.FAMILIES["tektronix_afg3000"].limits("AFG31152") == (2, 150e6, None)
    assert m.FAMILIES["keysight_33500"].limits("33511B")[0] == 1 and m.FAMILIES["siglent_sdg"].limits("SDG1062X Plus")[1] == 60e6


def test_siglent_speaks_bswv_and_reads_the_replies_of_its_guide():
    siglent = load().FAMILIES["siglent_sdg"]
    io = Recorder({"C1:BSWV?": "C1:BSWV WVTP,SINE,FRQ,100HZ,PERI,0.01S,AMP,2V,OFST,0V,HLEV,1V,LLEV,-1V,PHSE,0",  # the guide's example
                   "C1:OUTP?": "C1:OUTP ON,LOAD,HZ,PLRT,NOR"})
    assert siglent.read(io, 1) == {"function": "sine", "waveform": "SINE", "frequency": 100.0, "amplitude": 2.0, "offset": 0.0, "phase": 0.0,
                                   "is_on": True, "load": None}
    for what, value, sent in (("function", "square", "C2:BSWV WVTP,SQUARE"), ("frequency", 2000.0, "C2:BSWV FRQ,2000"), ("amplitude", 3.0, "C2:BSWV AMP,3"),
                              ("offset", -0.25, "C2:BSWV OFST,-0.25"), ("duty_cycle", 30.0, "C2:BSWV DUTY,30"), ("phase", 270.0, "C2:BSWV PHSE,270"),
                              ("is_on", False, "C2:OUTP OFF"), ("load", None, "C2:OUTP LOAD,HZ"), ("load", 50.0, "C2:OUTP LOAD,50")):
        io.sent.clear()
        siglent.send(io, 2, what, value, "square")
        assert io.sent == [sent]
    assert siglent.phase_to_range(-90.0) == 270.0  # Siglent takes 0 to 360


def test_rigol_tables_old_and_new_and_tektronix_in_radians():
    m = load()
    z = m.FAMILIES["rigol_dg1000z"]
    io = Recorder({":SOUR2:VOLT:UNIT?": "VPP", ":SOUR2:FUNC?": "SQU", ":SOUR2:FREQ?": "1.000000E+03", ":SOUR2:VOLT?": "2.000000E+00",
                   ":SOUR2:VOLT:OFFS?": "3.000000E+00", ":SOUR2:PHAS?": "1.000000E+01", ":SOUR2:FUNC:SQU:DCYC?": "4.500000E+01", ":OUTP2?": "ON",
                   ":OUTP2:LOAD?": "9.900000E+37"})  # replies as the DG1000Z guide gives them
    assert z.read(io, 2) == {"function": "square", "waveform": "SQU", "frequency": 1e3, "amplitude": 2.0, "offset": 3.0, "phase": 10.0,
                             "duty_cycle": 45.0, "is_on": True, "load": None}
    io.sent.clear()
    z.send(io, 2, "function", "arb", "square")
    z.send(io, 1, "load", None, "sine")
    assert io.sent == [":SOUR2:FUNC USER", ":OUTP1:LOAD INF"]

    old = m.FAMILIES["rigol_dg1000"]  # output 2 is a suffix, its replies start with CH2:
    io = Recorder({"VOLT:UNIT:CH2?": "VPP", "FUNC:CH2?": "CH2:SIN", "FREQ:CH2?": "CH2:1.000000e-06", "VOLT:CH2?": "CH2:4.000000e-03",
                   "VOLT:OFFS:CH2?": "CH2:0.000000e+00", "PHAS:CH2?": "90.000", "FUNC:SQU:DCYC:CH2?": "5.000000e+01", "OUTP:CH2?": "OFF",
                   "OUTP:LOAD:CH2?": "Infinity"})
    values = old.read(io, 2)
    assert (values["function"], values["frequency"], values["amplitude"], values["phase"], values["is_on"], values["load"]) == ("sine", 1e-6, 4e-3, 90.0, False, None)
    io.sent.clear()
    old.send(io, 2, "frequency", 1500.0, "sine")
    assert io.sent == ["FREQ:CH2 1500"]

    tek = m.FAMILIES["tektronix_afg3000"]
    io = Recorder({})
    tek.send(io, 1, "phase", 90.0, "sine")
    tek.send(io, 1, "function", "noise", "sine")
    tek.send(io, 2, "load", 75.0, "sine")
    assert io.sent == ["SOUR1:PHAS 1.570796327", "SOUR1:FUNC PRN", "OUTP2:IMP 75"]
    afg1000 = m.FAMILIES["tektronix_afg1000"]
    io = Recorder({})
    afg1000.send(io, 1, "amplitude", 1.5, "sine")  # no unit setting over the interface: the unit goes with the value
    assert io.sent == ["SOUR1:VOLT 1.5VPP"]
    gw = m.FAMILIES["gw_instek_afg2225"]
    io = Recorder({})
    gw.send(io, 2, "amplitude", 2.0, "sine")
    gw.send(io, 2, "load", 50.0, "sine")
    assert io.sent == ["SOUR2:AMP 2;*OPC?", "OUTP2:LOAD DEF"]
