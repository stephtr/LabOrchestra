---
title: Offer the serial ports in a list
since: 0.1.3
---
Since LabOrchestra 0.1.3 the dialog for adding a device can offer the serial ports of the computer in a drop-down, instead of a text field where the user has to know and type `COM3` or `/dev/ttyUSB0`.

Add `option_choices` to the class, naming the option that holds the port. Keep the option itself as it is (with its default, usually `""`):

```python
class PressureGauge(Device):
    port: str = ""
    baudrate: int = 9600
    option_choices = {"port": "serial_ports"}
```

`option_choices` is not an option itself, and nothing else changes: the value the device gets is the same text as before, and devices that are already configured keep their port. If the instrument is not found through a serial port at all (the option holds a host name, or a VISA resource), the check was wrong: add the comment line `# laborchestra: skip serial-port-choices (why)` to the file instead, for example above the option.

When an instrument is found through its vendor's library instead (a serial number of a Thorlabs stage), give the name of a `@staticmethod` that returns the units, as the device guide describes (`option_choices = {"serial": "find_units"}`).
