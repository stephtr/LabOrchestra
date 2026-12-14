---
title: Offer the serial ports in a list
since: 0.1.3
---
The dialog for adding a device can offer the serial ports of the computer in a drop-down, instead of a text field where the user has to know and type `COM3` or `/dev/ttyUSB0`.

Give the option that holds the port the type `SerialPort` (from `laborchestra`). Keep its name and default (usually `""`):

```python
from laborchestra import Device, SerialPort

class PressureGauge(Device):
    port: SerialPort = ""
    baudrate: int = 9600
```

Nothing else changes: `SerialPort` is a `str`, the value the device gets is the same text as before, and devices that are already configured keep their port. If the instrument is not found through a serial port at all (the option holds a host name, or a VISA resource), the check was wrong: add the comment line `# laborchestra: skip serial-port-choices (why)` to the file instead, for example above the option.

When an instrument is found through its vendor's library instead (a serial number of a Thorlabs stage), name a `@staticmethod` that returns the units, as the device guide describes: `serial: Annotated[str, Choices("find_units")] = ""`.
