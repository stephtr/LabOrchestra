# Drivers

Single-file devices for the lab's instruments. Copy one into the `devices/` folder of your workspace (or point `file` in
`devices.json` at it), then add it on the Devices page. Each file names what it needs in its header (PEP 723), so every
device gets an environment with exactly that.

| File | Device |
|---|---|
| `elliptec.py` | Thorlabs Elliptec rotation / linear / slider stages |
| `thorlabs_polarimeter.py` | Thorlabs PAX polarimeter |
| `rs_sma100b.py` | Rohde & Schwarz SMA100B RF generator (frequency, power, output) over HiSLIP |
| `scpi_frequency_generator.py` | Any RF generator with SCPI over a TCP socket (`FREQ`, `POW`, `OUTP`); offline and reconnecting when the link drops; simulates over a real socket |
| `smaract.py` | SmarAct MCS2 positioners (modes closed loop, voltage, step per channel; `move_by`, `home`, `calibrate`); `stop` ends a move in progress |
| `newport_picomotor.py` | Newport / New Focus Picomotor controller 8742 over USB (raw USB through libusb) or Ethernet (four axes, counted steps; `set_position`, `move_by`, `stop`, `set_zero`, `check_motors`); simulates over a real socket |
| `pfeiffer_pressure.py` | Pfeiffer vacuum gauge controller (TPG 36x), continuous mode; invalid readings are `None` with a status |

Lab-specific control loops (a polarization lock, a position lock) are not drivers and do not belong here: they live in the
workspace of the lab that uses them. `python/tests/devices/polarization_lock.py` is one, kept as the test of how devices
control each other.

Every driver has the option `simulate`: without hardware it runs on made-up values (and says so in its state:
`simulated`), so a new setup can be tried out and the dashboard built before an instrument is connected.
