---
title: Say the list of an option on the option
since: 0.3.0
---
Since LabOrchestra 0.3.0 the list an option is picked from is part of the option, so that everything about an option is in one line. The table `option_choices` of older files is still read, but it will go.

Move each entry of `option_choices` onto its option and remove the table:

| In `option_choices` | On the option |
|---|---|
| `"port": "serial_ports"` | `port: SerialPort = ""` |
| `"serial": "find_units"` (a `@staticmethod` of the class) | `serial: Annotated[str, Choices("find_units")] = ""` |

```python
from typing import Annotated

from laborchestra import Choices, Device, SerialPort

class Stage(Device):
    port: SerialPort = ""
    serial: Annotated[str, Choices("find_units")] = ""

    @staticmethod
    def find_units():
        return [(unit.serial, f"{unit.model} ({unit.serial})") for unit in _library.units()]
```

A lookup method that returns the same list every time (no library, nothing found) can be a `Literal` instead: `connection: Literal["usb", "rs232"] = "usb"` is offered as a list as well and refused when it is something else. Its values are shown as they are, without labels.

Keep the names, the defaults and the lookup methods as they are: the device gets the same text as before, and devices that are already configured keep their values. An option that was `Literal[...]` or an `Enum` stays so; only the lists move. Restart the devices that use the file to check it.
