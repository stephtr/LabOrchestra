# Licensing

LabOrchestra uses different licenses for different parts, so that the program stays free while drivers and plugins may use any license.

| Part | License | File |
| --- | --- | --- |
| Server (`server/`, except the SDK), client (`client/`), tray app and updater (`desktop/`), packaging (`packaging/`) | GPL-3.0-or-later | [LICENSE](LICENSE) |
| C# SDK `LabOrchestra.Sdk` (`server/LabOrchestra.Sdk/`) | Apache-2.0 | [server/LabOrchestra.Sdk/LICENSE](server/LabOrchestra.Sdk/LICENSE) |
| Python package `laborchestra` (`python/`) | Apache-2.0 | [python/LICENSE](python/LICENSE) |
| Templates for new devices, services, widgets and plugins (`templates/`) | Apache-2.0 | [templates/LICENSE](templates/LICENSE) |
| PicoSDK API files (`server/Plugins/Picoscope/Vendor/`) | Pico Technology's permissive license | [LICENSE.md](server/Plugins/Picoscope/Vendor/LICENSE.md) |
| `legacy/` (lab PC drivers and widgets not yet ported; the old app is on the `legacy` branch) | as before | |

A file with its own license header follows that header.

## Plugin exception

Drivers, plugins, widgets and procedures that use only the public SDKs (`laborchestra` for Python, `LabOrchestra.Sdk` for C#, `@laborchestra/widget` for widgets) may have **any license**, including a proprietary one. Linking such a plugin with the LabOrchestra server, and with proprietary vendor libraries (for example instrument SDKs), does not make it a derived work of the server.

This is meant as an additional permission under section 7 of the GPL-3.0 for the server and client. The exact wording is to be fixed by the author before the first public release.

Vendor SDKs are not shipped with LabOrchestra; install them yourself.

## Contributions

There is no contributor license agreement: a contribution is licensed under the license of the part it changes (see the table), as is usual for open source projects.

## Name

"LabOrchestra" and its logo are not covered by these licenses; see [TRADEMARK.md](TRADEMARK.md) for what you may do with them (forks need a name of their own).
