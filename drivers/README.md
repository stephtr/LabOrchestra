# Drivers

Single-file devices for the lab's instruments. Copy one into the `devices/` folder of your workspace (or point `file` in
`devices.json` at it), then add it on the Devices page. Each file names what it needs in its header (PEP 723), so every
device gets an environment with exactly that.

Names say maker and product line (`<maker>_<product>.py`, the class is the same in PascalCase); a driver for any make says its protocol
(`scpi_frequency_generator.py`). The `# title:`, `# maker:` and `# category:` lines and the first line of the docstring (models and connection) are what **Add device** and the docs page "Instruments that work out of the box" show; a new driver also needs a line in `docs/src/data/driver-needs.json` (what it needs: port, vendor library), or `docs/gen/generate.py` fails.

| File | Device |
|---|---|
| `thorlabs_elliptec.py` | Thorlabs Elliptec rotation / linear / slider stages and the iris, on one serial bus (ELLx protocol) |
| `thorlabs_pax.py` | Thorlabs PAX polarimeter |
| `rohde_schwarz_sma100b.py` | Rohde & Schwarz SMA100B RF generator (frequency, power, output) over HiSLIP |
| `scpi_frequency_generator.py` | Any RF generator with SCPI over a TCP socket (`FREQ`, `POW`, `OUTP`); offline and reconnecting when the link drops; simulates over a real socket |
| `scpi_function_generator.py` | Function generators (Keysight 33500/33200, Rigol DG, Tektronix AFG, GW Instek AFG, Siglent SDG; profile FunctionGenerator); family from `*IDN?`; simulates a 33522B |
| `scpi_power_supply.py` | DC power supplies (Rigol DP800/DP1116A, Keysight E3631A/E36300/E36100, R&S HMC804x/NGE100, Siglent SPD3303X, Aim-TTi; profile PowerSupply); simulates a DP832 with a load |
| `elektro_automatik_ps2000b.py` | Elektro-Automatik PS 2000 B (EA's binary telegram protocol) |
| `smaract_mcs2.py` | SmarAct MCS2 positioners (modes closed loop, voltage, step per channel; `move_by`, `home`, `calibrate`); `stop` ends a move in progress |
| `newport_picomotor.py` | Newport (New Focus) Picomotor controller 8742 over USB (raw USB through libusb) or Ethernet (four axes, counted steps; `set_position`, `move_by`, `stop`, `set_zero`, `check_motors`); simulates over a real socket |
| `thorlabs_kinesis.py` | Thorlabs Kinesis / APT controllers (KDC101, TDC001, KBD101, K10CR1, KST, LTS, BSC racks, KIM101, MFF flip mount), APT binary protocol over the virtual COM port |
| `thorlabs_fw102c.py` | Thorlabs FW102C / FW212C filter wheels (a discrete channel, slots from 1) |
| `attocube_anc300.py` | Attocube ANC300 (step and offset-voltage modes per module) over serial/USB or telnet |
| `attocube_anc350.py` | Attocube ANC350 (closed loop and steps) over raw USB |
| `physik_instrumente_gcs.py` | PI controllers that speak GCS 2.0 (and the E-516), serial or TCP |
| `physik_instrumente_e515.py` | PI E-515 module (its own SCPI-like commands; no stop) |
| `smaract_scu3d.py` | SmarAct SCU3D / SCU1D through SCU3DControl with ctypes |
| `mad_city_labs_nanodrive.py` | Mad City Labs Nano-Drive (Madlib through ctypes; closed loop, µm; `run_waveform`) |
| `toptica_ibeam_smart.py` | Toptica iBeam smart (serial; Laser, CW) |
| `nkt_koheras.py` | NKT Photonics Koheras BASIK (Interbus protocol over serial, written in the driver; Laser with tuning) |
| `light_conversion_pharos.py` | Light Conversion PHAROS (Supervisor REST API; Laser with pulses and bursts) |
| `ekspla.py` | EKSPLA lasers with a CPU8000 controller (REMOTECONTROL through ctypes; Laser with pulses; OPO tuning where its configuration has a wavelength register) |
| `labjack.py` | LabJack U6, T4, T7, T8 (LJM / LabJackPython; AnalogInput and AnalogOutput) |
| `trinamic_tmcm.py` | Trinamic TMCM modules (TMCL binary protocol) |
| `standa_8smc.py` | Standa 8SMC4 / 8SMC5 (XIMC binary protocol, without libximc) |
| `arcus_performax.py` | Arcus Performax 4EX / 2EX / DMX-J-SA (ASCII over RS-485, or USB through PerformaxCom.dll) |
| `leybold_itr.py` | Leybold (Pfeiffer, INFICON) ITR 90 gauge: its 9-byte frames, degas and display unit |
| `kjlc_300.py` | Kurt J. Lesker KJLC 300 convection gauges, several on one bus |
| `agilent_xgs600.py` | Agilent XGS-600 gauge controller (boards read from the controller; emission and degas of the ion gauges) |
| `pfeiffer_tpg.py` | Pfeiffer gauge controllers TPG 261, 262, 361, 362, 366 (continuous mode) and the MaxiGauge TPG 256 A (polled); readings converted to mbar, gauge type, `set_gauge_on`, relays, the controller's error list; invalid readings are `None` with a status |
| `pfeiffer_dpg.py` | Pfeiffer DigiLine gauges (CPT/PPT/RPT/HPT/MPT) on RS-485 or through a DPG 202 (Pfeiffer Vacuum protocol) |
| `pfeiffer_turbo_pump.py` | Pfeiffer turbo pumps with a TM 700 or TC 110 drive unit, on RS-485 (Pfeiffer Vacuum protocol; several pumps may share one bus) |

Lab-specific control loops (a polarization lock, a position lock) are not drivers and do not belong here: they live in the
workspace of the lab that uses them. `python/tests/devices/polarization_lock.py` is one, kept as the test of how devices
control each other.

Every driver has the option `simulate`: without hardware it runs on made-up values (and says so in its state:
`simulated`), so a new setup can be tried out and the dashboard built before an instrument is connected.
