# Development

Design, decisions and the list of open work: [CLAUDE.md](CLAUDE.md).

## Layout

| Folder | |
|---|---|
| `server/LabOrchestra.Server` | .NET 11 host: hubs, device registry, token authentication, worker supervisor |
| `python/` | the `laborchestra` package: `Device`, `@action`, worker runner, `connect()` for scripts |
| `client/` | Vite + React + Tailwind 4 web client |
| `workspace/` | example workspace with simulators only: two oscilloscopes, waveplates, an RF generator, pressure gauge and turbo pumps, and `views/dashboard.json` (two oscilloscope panes with a strip of compact widgets). Its copies of drivers are checked against `drivers/` by a test |
| `desktop/` | the tray app and the launcher of an installed LabOrchestra |
| `packaging/` | makes and tests release packages; `sign/` signs a release |

## Run it

You need .NET 11, Node with pnpm, Python 3.11 or newer, and [uv](https://docs.astral.sh/uv/) (`brew install uv` or `pip install uv`). uv gives every device its own Python environment with the dependencies named in the header of its file; the `laborchestra` package is installed into each of them from `python/`.

```bash
(cd client && pnpm install && pnpm build)
dotnet run --project server/LabOrchestra.Server
```

The server prints a login link with the access token and serves `client/dist`. Without settings it uses the example workspace `workspace/` of the checkout (in an installation: `Documents/LabOrchestra`); name another one with `--workspace <folder>`. The page tells you which workspace it uses when it shows no devices.

If `uv` is not on the PATH, give its location: `LABORCHESTRA_UV=/path/to/uv`. Without uv you can name an interpreter that has the package installed (`pip install -e python`): `LABORCHESTRA_PYTHON=/path/to/python`, used by all devices as it is. For client development run `pnpm dev` in `client/` (it proxies `/hub` to the server).

The **Devices** page (`/devices`): **New device…** makes `devices/<name>.py` from a template (blank, pressure gauge, RF generator, stage; your own in `<workspace>/templates/device/*.py.tmpl`), registers it and starts it on simulated values; **Add existing** adds, changes, restarts and removes devices and manages secrets: choose a Python file of the workspace or a C# driver from one list (kinds: Device, Package, Remote), and the form for its options is generated from the file itself (the server loads it in its environment without starting it). For a Python device the Python (a version or an interpreter path, an override of what the file's `requires-python` says) is under "Advanced". The server writes `devices.json` and applies the change at once; files edited by hand are picked up as well. The same operations are available from scripts: `lab.add_device("vacuum_pressure", "devices/pfeiffer.py", config={"port": "COM4"})`, `lab.describe_device_file(...)`, `lab.update_device(...)`, `lab.remove_device(...)`.

A device file may start with a header (PEP 723) that names what it needs; devices with the same needs share an environment:

```python
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyserial"]
# ///
```

Environments are made once, in the data directory, and never changed afterwards: other dependencies make another environment. An app started from Finder or at login has a short PATH, so the server adds the usual install folders (`~/.local/bin`, Homebrew, `/usr/local/bin`, python.org's frameworks, `/snap/bin`; existing ones, after what is there; not on Windows) before it looks for uv, Python, an editor or `claude` (`ToolPath.cs`; `LABORCHESTRA_EXTEND_PATH=false` switches that off); devices inherit it. A Python from pyenv or conda that is only set up in a shell profile is not found this way: name it as the device's `python`. Without a version wish an environment takes any Python 3.11 or newer. A Python that is not installed is not downloaded by itself: if there is none that fits, the device says so, and "Download Python" (Devices page, Python environments; hub `install_python`) fetches one with uv. `uv_python_downloads=automatic` downloads without asking, `never` switches the button off too.

From a script (same machine):

```python
import laborchestra
lab = laborchestra.connect(token="...")      # or LABORCHESTRA_URL / LABORCHESTRA_TOKEN
lab.pressure.state["channels"][0]
lab.pressure.chamber.set_pressure(1e-3)
```

`devices.json` is watched: added devices start, removed ones stop, changed ones restart; a broken file is reported in the server log and changes nothing. An option can refer to a stored secret: `"api_key": {"secret": "openai"}` (set with `lab.set_secret("openai", "...")`; the value never appears in the workspace, the logs or the state).

## Writing a device

See `drivers/` for real ones and `templates/demo/devices/demo_pressure.py` for the smallest. What to rely on:

- Class attributes are options (annotated without default: required). `state` is a dict; every change, also nested, is published. `persist = ["key"]` saves state keys.
- `connect()` opens hardware (raise to say why not), `run()` is the long loop (`while self.running:` and `self.sleep(s)` instead of `time.sleep`), `close()` releases hardware.
- `@action` methods run in parallel threads: protect hardware access with `with self.lock:`. **When an action returns, its effects are already in the state** the caller sees.
- `self.lab["other"].state`, `self.lab["other"].some_action(...)` (blocks until done), `.wait_ready()`, `.wait_for(lambda state: ...)` talk to other devices; the same works in scripts.
- Offer `simulate = False` so that the device can run without its instrument; say so in the state (`simulated`).

### Debugging a Python device in an editor

`laborchestra dev devices/gauge.py` runs the device **in your own process**, attached to the running server (on the server's own computer): a debugger can stop in it, and its prints and tracebacks appear in that terminal. This is also what a coding agent runs to see an error at once. The server's own worker of that device stops meanwhile (a port cannot be opened twice), nothing restarts it, the dashboard marks it "in editor" (with "stop editing"), and when the process ends, also when it is killed, the server starts its worker again. The options (secrets resolved) and saved settings are the device's; the device runs in the Python environment the server made for it (`dev` starts that one if it was started with another).

```sh
laborchestra dev devices/gauge.py          # --id <device> if several devices use the file, or no file with --id
```

The server keeps a "LabOrchestra: debug <id>" configuration per Python device in `<workspace>/.vscode/launch.json` (`WorkspaceFiles`, after a start and every change of devices.json). In VS Code: Run and Debug, pick the configuration, F5. The configurations name the device's interpreter (an absolute path: do not commit `.vscode/` to a shared repository). A `launch.json` with comments is not rewritten (the log says which entries to add). The server finds its address and passphrase from the settings file of the tray app (`LABORCHESTRA_CONFIG_FILE`, or `--url` and `--token`, for another place). While the debugger is stopped, the server may drop the connection (its pings are not answered): the device shows "reconnecting" and registers again when you go on. Code: `python/src/laborchestra/dev.py`, server `Supervision/EditorSessions.cs` and `VsCodeSetup.cs`. A C# device runs inside the server: attach the debugger to the server.

## C# devices, streams and the oscilloscope

**Writing a plugin.** `laborchestra new plugin Camera` makes a project in `<workspace>/plugin_src/Camera/` (a simulated driver, the SDK of this server in `sdk/`, a README, a VS Code attach configuration); `dotnet build` there puts `Camera.dll` into `<workspace>/plugins/`, which the server watches: the driver is there at once, without a restart. A plugin is compiled code, never source. More folders: `plugin_dirs` in config.json (`;`-separated). With `"plugin_reload": true` a plugin that is built again is replaced while the server runs (its devices stop and start again; the old code is unloaded; not while a recording goes on); without it a changed plugin needs a restart. Debugging: attach the debugger to the server (the project's configuration "Attach to LabOrchestra server"; build in Debug so that the `.pdb` is there). Native libraries cannot be unloaded: restart the server after changing a driver that uses one. What is loaded, and what failed: the hub method `list_plugins`. Tests: `python/tests/test_plugin_reload.py`. Code: `Drivers/DriverCatalog.cs`, `PluginReloader.cs`, `PluginFile.cs`.

**The SDK package.** `dotnet pack server/LabOrchestra.Sdk -c Release -o out` makes `LabOrchestra.Sdk.<version>.nupkg` (the SDK's own version, see its project file; Apache-2.0). The author publishes it from their own terminal (an API key from nuget.org, never in a chat or a repository): `dotnet nuget push out/LabOrchestra.Sdk.1.0.0.nupkg --api-key <key> --source https://api.nuget.org/v3/index.json`; a version cannot be uploaded twice. Until then, the template copies the SDK DLL next to the project.

**The SDK's version** (`server/LabOrchestra.Sdk/LabOrchestra.Sdk.csproj`) is its own and is what a built plugin depends on. Changing the SDK means choosing: an addition that leaves built plugins working (new members that have a default; **not** a changed signature, an added optional parameter or a new abstract member) raises the **minor**; anything else raises the **major**, and every plugin has to be rebuilt, which users are told before they update (say it in the release notes too). Leave the version alone if the SDK did not change. Nothing checks this choice yet. Before 1.0 the minor is that line: a 0.1.x plugin does not load on a 0.2 server (`PluginFile.WhyNot`).

A device that cannot afford a process boundary is written in C# against `server/LabOrchestra.Sdk` (see `server/Plugins/Demo/DemoCounter.cs`): options and state are classes with public properties, actions are methods marked `[Action]`, and the class is marked `[Driver("name")]`. Build it into the `plugins/` folder (the two plugins of this repository are built there by the server build) and use it with `{"driver": "name", "config": {...}}` in `devices.json`, or on the Devices page's API (`lab.add_device("osc", driver="simulated_oscilloscope")`). `lab.list_drivers()` and `lab.describe_driver(name)` say what is installed.

Streams (traces, spectra, images) come over their own connection and are never faster than the receiver. They are for display: the dashboard subscribes with `useStream`. A script takes data from the device's actions instead:

```python
f, v = lab.osc.get_fft(0, 90e3, 110e3)   # the averaged spectrum of channel 0 (numpy: frequencies, dBV)
image = lab.camera.get_image(0, 0, 640, 480)   # the newest frame (numpy, uint16)
```

A client tells the server `received` when a frame arrives (this sizes how many frames may be on their way: a client far away keeps its frame rate) and `ack` when it is done with it (at most two frames wait at a busy client). The dashboard's `useStream` does both, and so does the private `lab._stream` that the flow-control tests use.

**Settings across restarts:** a C# device overrides `SaveSettings()` (an object to keep; the server saves it to `<data>/settings/<id>.json` whenever it changes) and `LoadSettings(json)` (after `ConnectAsync`, before `RunAsync`; apply through the same checks as the actions; a Python device lists state keys in `persist`). The oscilloscope keeps its channels (on/off, range, coupling), FFT frequency, length, window and averaging, the display mode, and the generator's frequency and power. **Not** whether it runs (the option `auto_start`) and not whether the generator's output is on: no restart switches an output on. A value that cannot be applied is logged and the others are restored.

`simulated_oscilloscope` needs no hardware: channel n shows a tone at (n+1) x the frequency of its signal generator (`generator.channels.0.frequency`, on by default, `set_frequency`, `set_power`, `set_on`), in real time. Recording it (`with lab.recording(...)`) writes `osc_C0.npy`, ... (counted from 0, like `channels`) into the recording.

## Recordings

```python
with lab.recording("scan 1", tags={"detuning": 1.5}):   # also: lab.start_recording / stop_recording
    lab.cavity_detuning.set_frequency(1500)
lab.take_snapshot("before the scan")

rec = laborchestra.load_recording("<recordings folder>/scan 1")     # pip install laborchestra[analysis]
t, p = rec.series("pressure.channels.1.pressure")   # or "pressure.chamber.pressure", or lambda s: s.pressure.chamber.pressure
rec.state_at(12.5)["pressure"]
list(rec.changes(by="script"))
```

Files: `name.yaml` (header with tags, the state of all devices at the start and the end), `name/events.jsonl` (format 2: one JSON line per changed field, action and status change, with its time and its cause: `device`, `ui`, `script`, `device:<id>`, `supervisor`; the server tracks each device's state as the file has it and writes only the fields that differ, `Recording/EventLines.cs`; described for users in `docs/.../reference/recording-files.md`, which is written by hand: change it with the format), data streams of devices as `.npy`. A recording that the server did not get to finish (crash, power loss) is repaired when the server starts again and marked `interrupted: true`. Where changes are caused by an action, the caller of the action is named; if an action and the device's own loop change something within 50 ms, both are named.

Server settings, in `config.json`, as `LABORCHESTRA_*` environment variables or as command-line options (each wins over the one before). `config.json` is a flat object with these names (and `version: 1`; relative folders count from the file's folder); a release reads it from the app data folder (`LabOrchestra/config.json`, outside the version folders), a checkout only when `config_file` names one. `recordings_dir` may be a pattern and can be changed in the browser while the server runs (recording widget, or Devices page; see CLAUDE.md "Recording folder"); on the command line or as an environment variable it is fixed. Without `recordings_dir` a release records to `LabOrchestra-Recordings` in the home folder (with a `data_dir` of its own, and in a checkout, to `recordings` in the data directory). The settings: `urls`, `workspace`, `python`, `uv`, `uv_python_downloads`, `laborchestra_package`, `passphrase`, `data_dir`, `recordings_dir` (default: `recordings` in the data directory), `allowed_origins`, `client_dir`.

## Documentation
The user documentation is a [Starlight](https://starlight.astro.build) site in `docs/` (Astro; Node only at build time), served at `laborchestra.com/docs`. Pages are Markdown/MDX in `docs/src/content/docs/`: `getting-started/` (a path from installing to a first script, on simulated instruments), `concepts/` (the device contract) and `reference/`. The look is the website's (`src/styles/theme.css`: Instrument Sans, the green and gold, light and dark).
```sh
cd docs && pnpm install && pnpm dev       # http://localhost:4321/docs/
pnpm build                                 # docs/dist
python docs/gen/generate.py                # rewrite the generated reference pages (python/.venv has the package)
node docs/gen/check-sources.mjs            # which pages describe the code you changed?
pnpm publish-site   # copy dist into the website's repository, cloned into website/ of this checkout (git-ignored locally through .git/info/exclude, not in .gitignore, so it does not appear on GitHub; another place: pass the folder). Nothing is committed (the website repository ignores `site/docs/`; `wrangler deploy` there uploads it with the rest of `site/`)
node client/e2e/docs-screenshots.mjs [name,...]          # take the pictures again
```
- **Reference pages are generated, never edited:** `reference/python.md` (docstrings of `laborchestra`), `profiles.md` (the profile classes: fields, units, actions), `cli.md` (the argparse parsers: `cli.build_parser`, `dev.build_parser`), `server-settings.md` (what each setting means is in `docs/gen/server-settings.json`; the generator fails when the server or the tray app reads a setting that is not described there), `mcp-tools.md` (the tool table in `McpServer.cs`), `widget-sdk.mdx` (`templates/widget/laborchestra-widget.d.ts` in the sections of `SDK_SECTIONS` in the generator, which fails when an export of the type file is in none; a live example per component, colour swatches from `client/src/tokens.css`). `devices-json.md` is written by hand. A new public method needs a docstring: the page says "(no description yet)" otherwise. `python/tests/test_docs.py` and the CI job `docs` fail when a generated page is out of date.
- **Live examples of the widget SDK's components** (`widget-sdk.mdx`): each component is shown by a function `<Name>Example` in `docs/src/components/sdk/examples.tsx`, written like a widget (imports from `@laborchestra/widget`), rendered as a React island (`Example.tsx`) and its source printed below it. In the docs `@laborchestra/widget` is `src/components/sdk/widget.ts`, which the generator writes from `client/src/widget-sdk.tsx`: the same components from the client's own files (`ui.tsx`, `FloatingPanel.tsx`, `format.ts`), so they cannot drift; `widget-sdk.tsx` itself is not imported, it pulls in the store and the connection. The colours are `client/src/tokens.css`; `src/styles/sdk.css` adds Tailwind's utilities and a reset that applies only inside an example (`.lo-demo`) and to what components put on the body (`.lo-ui`), so the rest of the site keeps Starlight's look. The generator fails when a component of the SDK has no example, and when a colour of `tokens.css` is missing from `ColoursExample`. The Reference chapter is grouped in `docs/astro.config.mjs` (Code, Configuration, Tools): a new reference page has to be added there.
- **Every page names the code it describes** in its front matter (`sources:`, paths or folders from the repository root). `check-sources.mjs [base]` prints the pages whose sources changed since `base` (default `origin/main`) and whether the page changed too (`--fail`: exit 1 for pages that did not). This is on purpose a list in the page and not a comment in the code: the code does not know the docs, and a comment is read only by whoever happens to read that file.
- **Screenshots are never edited:** `<Shot name="devices" alt="..."/>` shows `src/assets/screenshots/devices-light.webp` or `-dark.webp` by the reader's scheme. `client/e2e/docs-screenshots.mjs` makes them from the real app on simulated instruments (a fresh empty workspace for the first steps, the example workspace for the rest; the first device is really created, so the Python environment is built once) and the tray app's windows through its own `--ui-check` (`LABORCHESTRA_UI_THEME`, `LABORCHESTRA_UI_EXAMPLE_HOME` for example folders). Paths of this computer are replaced by `/Users/anna/...` before the picture is taken (`tidy`). A scene finds things by `data-testid`; the script is the second user of them after the browser test. `shots-lib.mjs` is shared with `screenshots.mjs` (the website's pictures).
- **When you change the interface, behaviour or an API,** run `check-sources.mjs`, update the pages it names, regenerate the reference, and take the pictures of the pages you touched again. Texts on the pages use the labels of the interface exactly (a test of the browser test's kind for that does not exist yet).

## Tests

```bash
(cd python && python -m pytest -n 4 --dist loadfile)   # unit and integration tests in 4 processes (about 2 min instead of 11 on an M-series Mac)
(cd python && python -m pytest)                         # the same one after the other
(cd client && pnpm e2e)                # browser test; needs `pnpm build`, a server build and Chrome/Chromium
```

The tests build the server once per run (`build_server()` in `tests/helpers.py` remembers it in the environment variable `LABORCHESTRA_TEST_SERVER_BUILT`; with `-n`, `conftest.py` builds before the workers start, so they never build at the same time). `--dist loadfile` keeps the tests of a file in one process, so a file's server fixture is started once. Every server gets a free port and its own folders, so tests do not see each other; a test that fails only in parallel is a bug of the test (usually a timeout that is too tight for a busy computer). `--durations=25` lists the slowest.

## Protocol

SignalR with MessagePack, snake_case names, methods verb first (`list_` for all of a kind, `get_` for one). Three hubs:

- `/hub/devices` (workers, role `device`, token per started process): worker -> server `register(schema, state)`, `patch_state(patch, by)`, `replace_state(state)` (whole state, after a rejected patch), `save_settings(values)`, `set_offline(reason)`, `set_online()`, `log(records)`; server -> worker `call(action, args, caller)` (returns the result).
- `/hub/control` (browsers, scripts, procedure runs, devices talking to devices): `list_devices()`, `get_device(id)`, `action(device, action, args)`, `channel_action(device, channel, action, args)`, `get_logs(source, level, since, limit)`, `subscribe_logs(source)`, `restart_device(id)`, `start_recording(name, tags)`, `stop_recording()`, `discard_recording()`, `take_snapshot(name, tags)`, procedures, presets, and (role `client`) the management of devices, views, secrets and tokens; server -> client `device(id, info)` (status, schema, state, revision), `device_patch(id, revision, patch, version)`, `device_removed(id)`, `log(entry)`, `recording(status)`, `run(run)`, `update_available(notice)`, ... Clients say who they are with `?client=ui` / `?client=script` in the hub address. A device worker or a run may stop or discard only a recording it started, and a run may restart only the devices it declared.
- `/hub/streaming` (role `client`): `subscribe`, `update_subscription`, `received`, `ack`, `unsubscribe`; server -> client `frame(id, sequence, meta, data)`.

**Protocol version.** Every client puts `?protocol=N` on the hub address (`PROTOCOL` in `_hub.py` and `client/src/store.ts`, `Protocol.Current` on the server). The server speaks one version and answers any other with 426 and a message that says which side is older and what to install, so an old package (a worker pinned to it, a notebook) fails at once and says why. Raise the number in all three places with every change an older client would not understand: a renamed or removed method or event, or a different number of arguments (SignalR refuses a call whose argument count differs). `python/tests/test_protocol.py` keeps the surface (hub methods with their argument counts, events) in `python/tests/protocol_surface.json` and fails when it changes while the number stays; after raising the number it rewrites the file (`LABORCHESTRA_UPDATE_PROTOCOL=1`).

State patches: `{"set": {"channels.1.pressure": 3e-7}, "del": ["name"]}`; paths are dot separated, numeric parts index lists, a list that changes length is replaced as a whole. Every change of a device's state increases its `revision`; a client that sees a gap fetches the device again with `get_device`.

Errors cross the wire as JSON text `{type, message, traceback}`; the types the server uses are listed in the docstring of `laborchestra.errors.RemoteError` (and so in the Python reference). SignalR needs every answer to a server-initiated call to carry a result (null is fine); a void completion is rejected.

## Picoscope

`picoscope` (C# driver in `server/Plugins/Picoscope`; it tries the series 5000a, 4000a, 3000a, 2000a and 6000a in turn, and the signal generator is offered when the unit has one, else the generator has no channels) need the PicoSDK or PicoScope 7 installed (https://www.picotech.com/downloads); LabOrchestra does not ship it. Add one in the Devices page (Device, then the driver) or `devices.json`: `{"driver": "picoscope", "config": {"auto_start": true}}`. The number of channels comes from the model number of the unit (2, 4 or 8; four when the model says nothing: there is no option for it; the simulated oscilloscope has `channel_count`). `picoscope_test_unit` runs the real driver code on a fake unit without the PicoSDK (the model is the serial number, `MODEL-3204A`), which is what the tests use. The 6000E and 3000E (ps6000a; 8 bit, no generator) are written from Pico's C# examples and **not tried on a unit**: its streaming registers buffers with actions and re-registers them when the driver answers "waiting for data buffers". Without the library or without a unit the device shows an error saying what is missing. The pipeline, widget and recording are the same as for `simulated_oscilloscope`.

## Native FFT

The oscilloscope plugin uses pffft (`native/pffft`, built by `native/build.sh` as part of `dotnet build` and put next to the plugin; needs `bash` and `clang`/`cc`). Without a compiler the build goes on and the plugin falls back to the managed FFT (about 30 times slower); the device state `fft_engine` shows which one runs. `LABORCHESTRA_MANAGED_FFT=1` forces the fallback.

## Events, history and notes

`events.db` (SQLite, in the data folder) keeps what happened, also when no recording ran: `lab.get_events("pressure", "action", since=...)` (actions with the caller, status changes), `lab.get_history("pressure.channels.1.pressure", since=...)` (a field as a script writes it, or a lambda) (every numeric state field, one value per 10 s, 30 days; `history_interval_s` changes the interval, `history_days` the time, also in the dashboard under Settings, Data); the file is limited by `event_log_max_mb` (default 1024: over it the oldest rows are deleted, checked every 10 minutes), and notes (`lab.add_note("text", ["pressure"])`, `lab.get_notes("pressure")`). Recordings have an `id` in their header. Events are written by one background thread, so a slow disk never delays a device.

## Network access (other computers)

Off by default. Settings (the tray app's dialog writes them to config.json): `network` (true/false), `network_names` ("lab-pc, lab-pc.local, 10.0.0.5": every name or IP address under which others reach the computer; the first one is shown to them) and `network_port` (default 5443); the tray's Network tab has both ports under "Advanced: ports" (the port of this computer's own address is the first of `urls`, default 5095; changing it restarts the server, the network port applies live; the two must differ). The server adds an **HTTPS** listener on that port, **also while it runs** (`POST /api/network/reload`, this computer only, reads the settings again; the tray does this on Save): the web server's addresses are its configuration (`Network/Listeners.cs`), and only the changed one is opened or closed, so devices, recordings and local connections stay. Switching off or moving the port drops the connections from the network after about 5 s; the local `http://127.0.0.1:5095` stays as it is (browser, workers on the same computer). If it cannot be set up (bad name, taken port, passphrase shorter than 12 characters, an https address in `urls`), the server runs for this computer only and says why (log, tray, dashboard).

- **Certificate** (`Network/ServerCertificate.cs`): made by the server, self-signed, **not a CA** (`CA:FALSE`), server use only, for exactly the configured names, ECDSA P-256, 820 days. Kept in `<data>/network/` (`certificate.pfx` with the key, readable by this user only; `certificate.pem`). A new one is made when a name is added, when it has run out, or on request (tray, Settings, Network, "Renew…"; `POST /api/certificate/renew`, this computer only; served from the next connection on). Removing a name keeps it. Every new one has to be trusted again everywhere; tray and dashboard warn 60 days before the end.
- **Trusting it on another computer:** `laborchestra trust --url https://lab-pc:5443 --fingerprint AB:CD:...` (the fingerprint as the lab computer shows it: tray Settings, Network; console; dashboard: Settings, Access). It fetches the certificate, installs nothing unless the fingerprint matches and the certificate is valid for that address, saves it for Python (per host and port in the user's settings folder; scripts, remote workers and `mcp serve` find it there) and adds it to the user's system trust for browsers (macOS keychain, for TLS only; Windows user "Root" store; Linux Chrome's NSS database if `certutil` is there). `--python-only` leaves the system alone, `--remove` undoes it. Without Python: download it (`/api/certificate`, or tray "Save certificate…"), compare the fingerprint, import it. Node programs: `NODE_EXTRA_CA_CERTS=<the saved file>`.
- **Checked:** Python 3.11, 3.13, 3.14, 3.15, curl and Node 26 accept it when given the file (macOS; CI runs the Python tests on all three systems). Apple's old system Python 3.9 does not (unsupported anyway). **Not checked yet, needs a person:** that browsers accept it after `laborchestra trust` on macOS (`security verify-cert` asks for certificate transparency for a certificate passed on its command line, which should not apply to one in the user's trust settings), on Windows, and in Firefox.

## Workers on another machine

A device that runs elsewhere is configured with `"remote": true` in `devices.json` (no file, no driver); the server shows it as `waiting`. `lab.create_worker_token("remote_pressure", "lab PC 2")` returns a token (shown once, stored hashed, valid for that one device); on the other machine:

```
uvx --from laborchestra laborchestra worker pressure.py --id remote_pressure --url https://lab-server:5095 --token lo_...
```

Switch network access on, and run `laborchestra trust` once on that machine. `lab.revoke_token(id)` stops a token from connecting again. A certificate of the lab's own (e.g. from the university IT) works instead of network access: give Kestrel the certificate, e.g. `Kestrel__Certificates__Default__Path` and `...__KeyPath` (PEM files) with an `https://` URL in `--urls`; a client that must trust the lab's own certificate or authority sets `LABORCHESTRA_CA_FILE`. Without that it says that the certificate is not trusted instead of waiting.

## Widgets of your own

A widget is a React component in `<workspace>/widgets/<name>.tsx` (or `<name>/index.tsx` with more files). Create one with **New widget…** in the dashboard's edit mode (**Edit**), or write the file yourself:

```tsx
import { Tile, useDevice } from '@laborchestra/widget';
export const meta = { title: 'Big pressure', size: 'S', profile: 'pressure_sensor' };
export default function BigPressure({ device }: { device: string }) {
  const d = useDevice(device);
  return <Tile label={device} testId="big"><span className="text-3xl font-bold text-fuchsia-600">{d?.state.channels?.[0]?.pressure}</span></Tile>;
}
```

Save the file: the server builds it (esbuild), the page loads the new version without a reload, a mistake is shown in place of the widget. It then appears under **Add widget**, next to every device its `profile` fits. Tailwind classes work (the server builds the stylesheet from your widgets and the client). `react` and `@laborchestra/widget` come from the page; other npm packages are bundled in, so install them next to the widget (`npm install` in `widgets/`). `widgets/laborchestra-widget.d.ts` gives your editor the types of the SDK. Building needs `esbuild`: in a checkout it is found in `client/node_modules` (`pnpm install` in `client/`).

`pnpm build` and `pnpm dev` in `client/` first run `gen-shims.mjs` (the modules that let widgets share the page's React, and the Tailwind compiler the server uses): they are generated into `client/public/_lo/`, not committed.

## Device packages

A device does not have to be a file in the workspace: a Python package can offer devices and widgets through entry points.

```toml
[project.entry-points."laborchestra.devices"]
elliptec = "laborchestra_elliptec:Elliptec"

[project.entry-points."laborchestra.widgets"]
elliptec_stage = "laborchestra_elliptec.widgets"   # the folder of this module holds elliptec_stage.js, a built ES module
```

Add it on the **Devices** page: **Add existing**, kind **Python package**, type a requirement (`laborchestra-elliptec==1.2`) or the folder of a package, **Look inside** shows what it offers and its options. In `devices.json`: `"elliptec": {"package": "laborchestra-elliptec==1.2", "entry": "elliptec", "config": {...}}`. The widgets of a package show up in **Add widget** like those of the workspace. `python/tests/packages/lab_test_pkg` is a complete small example.

## Browser test

`client/e2e/e2e.mjs` (`pnpm run e2e` in `client/`) runs with reduced motion, as a person who asked their system for less motion would see the page: panels and controls are there or gone at once, and no step depends on how long an animation takes. The steps that test animations switch motion on with `page.emulateMedia({ reducedMotion: 'no-preference' })` and back. `E2E_SHOTS=<folder>` saves pictures of the page at some points (the panel for adding widgets, mid-animation).

## Demo in the browser

The dashboard on simulated instruments, without a server (see CLAUDE.md "Demo in the browser"). Try it with the dev server: `pnpm dev` and open `/?demo`. Build for hosting: `cd client && pnpm build:demo` (output `client/dist-demo`, plain static files: its pages are in the address' fragment (`/#/devices`), so any static host works, at any address, without a fallback to `index.html`). Publish it on the website with `pnpm build:demo && pnpm publish-demo` (copies it to `website/site/demo`, served at laborchestra.com/demo/; then `wrangler deploy` in the website repository). After the answer of a hub list method changed (new widget type, device, procedure), record the fixtures again: `pnpm fixtures` (starts a server on the demo workspace, writes `client/src/demo/fixtures.json`; check that no path of your computer is in it). The demo's views are not recorded: edit `client/src/demo/views.json`. For a new or changed driver: `node e2e/demo-drivers.mjs` (adds every driver simulated to a server in turn and records its schema and first state into `client/src/demo/drivers.json`; takes minutes).

## CI

GitHub Actions (`.github/workflows/ci.yml`: Windows, Linux, macOS; server, client, Python tests, browser test) runs on pull requests and on demand, **not on every push**. Start it for the working branch with `gh workflow run ci --ref next` (or the Actions tab), and look at it with `gh run list --workflow ci`. A newer run of the same branch cancels an older one that is still going.

## Procedures

A procedure is an `async def` marked with `@procedure` in `<workspace>/procedures/`:

```python
from laborchestra import procedure

@procedure(devices=["rf"])
async def detuning_scan(lab, offsets_khz: list[float], duration_s: float = 60):
    """Records at several detunings."""
    base = lab.rf.state["channels"][0]["frequency"]
    try:
        for i, offset in enumerate(lab.progress(offsets_khz)):
            await lab.rf.set_frequency(base + offset * 1e3)
            async with lab.recording(f"scan_{i:03d}", tags={"offset_khz": offset}):
                await lab.sleep(duration_s)
    finally:
        await lab.rf.set_frequency(base)   # runs when the procedure is aborted, too
```

The **Procedures** page lists them with a form made from the signature; **Run…** starts one. It shows progress, the log, **Pause** (takes effect at the next `lab.sleep`, `async for` step or device call), **Abort** (the function is cancelled, so `finally` blocks run; killed after `abort_grace_s`, 30 s by default) and the result or the error with its traceback. List the devices a procedure uses: they are reserved against other procedures while it runs, and it may call no others. A recording that a run leaves open is stopped by the server and says so in its header, together with the procedure, its source hash and parameters. From a script: `run = lab.start_procedure("detuning_scan", offsets_khz=[-100, 0, 100], duration_s=5); lab.wait_for_run(run["id"])`.

## Presets and shipped procedures

`server/LabOrchestra.Server/Builtin/` holds what ships: `procedures/*.py` and `presets.json`. A workspace's `procedures/` and `presets.json` come on top and can replace them by name or id. Tests: `python/tests/test_presets.py`. Test servers record with numbering off (`helpers.launch` writes `recordings.json` into the data folder) so that names are exact.

## Tray app

`desktop/LabOrchestra.Tray` (C#, Avalonia; output name `LabOrchestra`). It starts, watches and stops the server; the server does not need it. Code without windows is in `Core/` and is what the tests drive: `LabOrchestra --command start|status|stop|watch|login-url|check-update|update|rollback|backup|restore|autostart-on|autostart-off|autostart-status` (options `--config <config.json>`, `--server <program or .dll>`). Tests: `python/tests/test_tray.py`. The release is **trimmed** (set in the project file, so every build behaves like it: JSON needs source generation, no runtime reflection); because a trimmed app fails only when it runs, `LabOrchestra --ui-check <folder> --config <new file>` opens the tray icon and the dialogs, presses Start in the first-run dialog (writing that file) and saves pictures; the release smoke test runs it where there is a screen (Windows and macOS). Look: `Ui.cs` (the dashboard's colours, cards, Mica on Windows 11 / vibrancy on macOS under a mostly opaque tint, solid elsewhere). Run it from a checkout with `dotnet run --project desktop/LabOrchestra.Tray -- --server server/LabOrchestra.Server/bin/Release/net11.0/LabOrchestra.Server.dll --config <a config.json of your own>` (without `--config` it uses and creates the real one in the app data folder).

- **Log:** `logs/tray.log` in the data folder (the menu's "Open Log Folder"; about 1 MB, the one before is `tray.log.1`): start, shutdown request, errors of menu actions, and every unhandled exception (`Core/TrayLog.cs`). **"Show Log…"** (`LogWindow.cs`, reading in `Core/LogReader.cs`) shows the server's `logs/<day>.jsonl` (from today back until 3000 entries or 3 MB, stopping after a file read only in part, so the list has no gap), `tray.log`, `update.log` and the server's console output (`ServerController.Output`, the last 40 lines; it opens on that one when the server failed to start) with a level filter, a time filter and a search, rereading every second when the files have grown; `--ui-check` clicks through it on files it makes. An exception in a click handler is logged and does not end the tray app. A crash that leaves no line here is a native one (look in the system's own crash reports).
- **First start** (no config.json): asks for the recordings folder (shows free space) and the workspace, warns about folders that look synchronized (by their path: macOS "Documents in iCloud" cannot be told that way), offers start at login, writes config.json.
- **Settings** has two tabs, General and Network. **Network**: "Let other computers connect" with the names (prefilled with this computer's; an IP address gets a warning), and with a running server the addresses, fingerprint and expiry, buttons for the trust command, certificate and passphrase, and renewing. It opens by itself after network access was set up at the first start, and when it does not work. The menu warns when it does not work or the certificate is about to run out. **Save** applies network and recordings folder to the running server (the window stays open to show the result); only another workspace restarts it (asked first while busy).
- **Menu:** state (running, recording, procedure running, failing devices), Open Dashboard (app mode of Edge/Chrome, else the default browser) (on macOS always through `open -na`: a browser started as the app's own child may not read its profile and ends without a window), folders (workspace, recordings, logs), start/restart/stop, Settings, Start at Login, Quit (stops the server). Stop, restart and quit ask first while a recording or a procedure is going on.
- **Windows:** they move by dragging any place that is not a control (`Ui.Dress`; on macOS the content covers the title bar). On macOS the app is menu-bar only, but is a normal app (Dock icon) while a window is open (`MacPresence.cs`): windows of a menu-bar app ignore Stage Manager and spaces. `--ui-check` fails if that does not switch.
- **Quit from outside the menu** (⌘Q, Dock, logout, shutdown): while a measurement runs it is held and the user asked; else the server is stopped in order and the quit goes on.
- **Updates:** the app looks for a newer version (`Core/Updates/`; CLAUDE.md "Updates"), says so in its menu and tells the server for the dashboard. `LabOrchestra --command check-update` checks once and prints the answer. To try it from a checkout, give it a pretend release and throwaway keys: `LABORCHESTRA_UPDATE_RELEASE_JSON` (a file `{"version": "0.0.1", "platform": "osx-arm64"}`), `LABORCHESTRA_UPDATE_KEYS` (an `update-keys.json` made with `keys --keys-file`) and `LABORCHESTRA_UPDATE_URL` (a version file signed with those keys, served over https or from this computer). A released app ignores the first two. Installing needs a real package: `python packaging/update_test.py dist/LabOrchestra-*.tar.gz` (`.zip` on Windows, `.dmg` on macOS) makes "newer versions" of it and runs through update, going back and a broken version. How installing works: CLAUDE.md "Updates"; what happened on a computer: `logs/update.log` in the data folder, and the settings from before in `backups/` (`LabOrchestra --command backup` makes one; `restore --folder <it>` puts it back while no server runs). Also `--command update|rollback [--anyway]` (`update --downgrade` for the older stable version that is offered to somebody who runs a test version and has chosen the stable channel). The channel is the setting `update_channel` (`stable`, `preview`). Tests: `python/tests/test_updates.py`, `packaging/update_test.py`.
- **Supervision:** a server that ends by itself is started again after 2, 4, 8 ... at most 60 s. A server that answers already is taken over (never a second one); another program or passphrase on the address is reported, not touched. If the tray app ends or crashes, the server goes on.
- **Installed web app:** the dashboard has a web app manifest and icons (`client/public/manifest.webmanifest`; the e2e asks Chrome whether it is installable), so Edge/Chrome ("Install this site as an app") or Safari ("Add to Dock") can give it an own Dock/taskbar icon. No browser lets a program do that (only enterprise policy, which the app does not touch); the tray's "Install Dashboard as App…" guides it. On macOS, "Open Dashboard" then opens that app (`InstalledApp.cs`: only a bundle whose address is this server's; `--command installed-app`). An app installed from Edge shares Edge's sign-in; a Safari web app probably keeps its own (the window can copy the passphrase). On Windows "Open Dashboard" still opens the app-mode window.
- **Login:** the browser gets a one-time code (`POST /api/login-code`, then `#login=<code>`, valid 60 s, once, this computer only), so the passphrase is never on a command line. `GET /api/status` and `POST /api/shutdown` (this computer only) need the passphrase.
- **Autostart:** at the user's login (Windows Run key, macOS LaunchAgent, Linux autostart entry), not a system service.

A shutdown of the server (any way) runs in a fixed order: procedures are aborted (their cleanup runs with the devices still there), then an open recording is closed (`end_reason: the server was stopped`), then the devices stop.

## Packaging

```sh
python packaging/package.py                       # dist/LabOrchestra-<version>-<platform>/ and its archive
python packaging/smoke.py dist/LabOrchestra-*.tar.gz   # does it work on its own? (Windows: *.zip, macOS: *.dmg)
python packaging/update_test.py dist/LabOrchestra-*.tar.gz   # does it update itself, and recover when that fails?
python packaging/installer/build.py                       # Windows: the setup (Inno Setup 6: choco install innosetup) -> dist/LabOrchestra-<v>-win-x64-setup.exe
python packaging/installer/test_installer.py dist/*-setup.exe  # installs and uninstalls it silently
python packaging/installer/make_images.py                  # the wizard's pictures from the icon (needs pillow; only when the icon changes)
python packaging/dmg/make_dmg.py                              # macOS: the disk image (pip install dmgbuild) -> dist/LabOrchestra-<v>-osx-arm64.dmg
python packaging/dmg/test_dmg.py dist/*.dmg                # mounts it and checks the app, the Applications link, layout and background
python packaging/dmg/make_background.py                    # the window's picture (needs pillow; only when the look changes)
```

Builds for the platform it runs on only (pffft is native code). Needs the .NET SDK, Node with pnpm, uv and a C compiler; fails without pffft. The package has the layout of an installed LabOrchestra (`desktop/LabOrchestra.Tray/Core/InstallLayout.cs`):

```
Windows, Linux:  LabOrchestra(.exe)   launcher (native AOT; starts the tray app of the current version)
                 current.json         {"version": "0.1.0"}
                 versions/0.1.0/      the release folder, with the tray app LabOrchestra(.exe) next to LabOrchestra.Server
macOS:           LabOrchestra.app/Contents/MacOS/LabOrchestra     the tray app
                 LabOrchestra.app/Contents/Resources/server/      the release folder
```

An update will leave the launcher (macOS: the bundle's place) where it is, so autostart and shortcuts use that. **Installed copies depend on this layout: changing it needs a new layout number.** The launcher is compiled to native code, which needs the platform's C++ toolchain (Windows: the "Desktop development with C++" tools; Linux: clang and zlib headers). A server without the tray app is `versions/<v>/LabOrchestra.Server`.

The release folder is self-contained: the server with the .NET runtime, `client/`, `templates/`, `plugins/` (with pffft), `tools/uv` and `tools/esbuild`, `python/laborchestra-<version>-py3-none-any.whl`, `licenses/THIRD-PARTY-NOTICES.txt` and `release.json` (version, protocol, platform, commit, tool versions). `THIRD-PARTY-NOTICES.txt` is made by `packaging/notices.py` from the lockfiles: the client's npm packages (production dependencies plus the Tailwind compiler and Vite's helpers, which end up in the output), every NuGet package with shipped files of the server, plugins, tray app and launcher (its license file, or the standard text from `packaging/license-texts/` under its copyright line), the .NET runtime pack's notices, and uv, esbuild, pffft and the PicoScope API files; a package whose license has no text there stops the build (add the text). The server serves it at `/api/third-party-notices` (Settings, tab About, "Third-party licenses"); `test_third_party_notices.py` and the smoke test check it. `release.json` marks it as a release: the server then uses only what lies in the folder (`Install.cs`) and never looks for a repository around it; its default workspace is `Documents/LabOrchestra`, which it creates. It never writes into its own folder.

The version is in three places that a test keeps equal: `server/Directory.Build.props` (semantic versioning, `0.1.0-alpha.1`), `python/pyproject.toml` and `laborchestra.__version__` (PEP 440, `0.1.0a1`: the same version spelled the way Python wants it; `package.py` and `test_version.py` check it). After changing it run `uv lock` in `python/`: the lock file records the package's own version (`test_version.py` checks that too), and a stale one is rewritten by every `uv run`. It is shown in the tray menu (and `LabOrchestra --command version`), at the end of the Devices page and in the tooltip of the logo, and by `laborchestra --version`. The bundled uv is pinned in `packaging/versions.json`, esbuild by the client's lockfile.

## Releasing

How updates work: CLAUDE.md, "Updates". A version file, signed with a key that only the person who releases has, tells installed copies what the newest version is. (Checking and installing are built.) This is **not** Apple or Windows code signing.

**Once: make the keys** (in your own terminal; it asks for a passphrase for each key and shows nothing while you type):

```sh
dotnet run --project packaging/sign -- keys
```

The encrypted private keys go to `~/.laborchestra-signing/` (`--folder` for another place, never inside a repository). Back up `release.key.pem` and its passphrase; move `spare.key.pem` offline and delete it from the computer. Commit `desktop/LabOrchestra.Tray/update-keys.json`. Released copies believe only these two keys: without both, they cannot be updated and have to be installed again by hand. If the release key is lost or stolen, sign the next release with the spare, and give that release new keys. Never give a private key or passphrase to CI or to a coding agent.

**Each release:**

1. Set the version (three places, below), commit, then `git tag v0.1.0 && git push origin v0.1.0`. The workflow `release` runs all tests, builds and smoke-tests the three packages and makes a **draft** release. It stops if the tag is not the version or there are no keys.
**In one step:** `python packaging/release.py [tag] --notes ~/notes-<version>.md` lists the draft's assets, downloads the packages into a new folder, runs the signing tool (it asks for the key's passphrase in your terminal), verifies the version files, then asks before it uploads them and before it publishes and replaces `update-preview`'s `preview.json` (`--no-publish` stops after verifying, `-y` answers yes). The steps 2 and 3 below are what it does. The notes are the GitHub release text and the update's notes: write them in the Markdown the updater shows (headings `##`, items `- `, `**bold**`, `` `code` ``; anything else appears as written).

2. Get the packages into a new, empty folder and sign them there:

   ```sh
   gh release download v0.1.0 --dir ~/release-0.1.0
   dotnet run --project packaging/sign -- sign --packages ~/release-0.1.0 --notes ~/notes.md \
       --base-url https://github.com/stephtr/LabOrchestra/releases/download/v0.1.0
   ```

   The tool wants all three platforms from one commit, shows their checksums and compares the commit with your local tag. A version with a suffix (`0.2.0-rc.1`) is signed for the channel `preview` (`preview.json`), which installed copies do not take for a stable one.
3. Upload and publish. A version **without** a suffix makes `stable.json` and `preview.json` (the same version, for those who follow the test versions); one **with** a suffix (`0.2.0-rc.1`) only `preview.json`.

   ```sh
   # stable release:
   gh release upload v0.1.0 ~/release-0.1.0/stable.json ~/release-0.1.0/preview.json
   gh release edit v0.1.0 --draft=false          # (laborchestra.com/updates/v1/stable.json follows "latest")
   # test version (a prerelease, which "latest" never finds):
   gh release upload v0.2.0-rc.1 ~/release-0.2.0-rc.1/preview.json
   gh release edit v0.2.0-rc.1 --draft=false --prerelease
   ```

   `laborchestra.com/updates/v1/preview.json` redirects to the fixed release `update-preview` (create it once: `gh release create update-preview --title "Update channel: preview" --notes "The version file of the preview channel. Replaced at every release."`); after **every** release, stable or test, replace its file: `gh release upload update-preview ~/release-<version>/preview.json --clobber`. The Cloudflare rule for it (`/updates/v1/preview.json` → `https://github.com/stephtr/LabOrchestra/releases/download/update-preview/preview.json`) is to be added next to the one for `stable.json`. Check a published one with `dotnet run --project packaging/sign -- verify stable.json --packages ~/release-0.1.0`.

## Python package on PyPI

`python/` is the package `laborchestra` (Apache-2.0, `python/LICENSE`; README, metadata and URLs are in `python/`). The release folder brings its own wheel, so a lab does not need PyPI; PyPI serves scripts and notebooks on other computers, remote workers, and the `uvx` commands the app shows. It is published from GitHub Actions (`.github/workflows/publish-python.yml`) with **trusted publishing: no token is stored anywhere**; GitHub proves the workflow's identity (OIDC) and PyPI hands out an upload key that lives a few minutes. Once, by the author:

1. pypi.org, the project `laborchestra`, *Manage*, *Publishing*, add a trusted publisher (GitHub): owner and repository of this repo, workflow `publish-python.yml`, environment `pypi`.
2. GitHub, Settings, Environments, new environment `pypi`, with yourself as *Required reviewer*: the upload waits for your click, because a version can never be uploaded twice.
3. Then delete the API tokens of the project on PyPI (none is needed any more).

**Each release:** set `version` in `python/pyproject.toml` (and `laborchestra.__version__`; a test keeps them equal to the server's), run `uv lock` in `python/` (the lock file records the package's own version; `test_version.py` fails without it), commit, tag `py-v<version>` (PEP 440 spelling, e.g. `py-v0.1.0`, `py-v0.2.0a1`) and push the tag. The workflow refuses a tag that does not match `pyproject.toml`, builds, runs `twine check`, and waits for your approval in the environment before it uploads. Without a tag: Actions, *publish-python*, Run workflow (upload off) builds and checks only. Afterwards check it from the index: `uvx --from laborchestra==0.1.0 laborchestra --version` (pip needs `--pre` for a pre-release).

A version can never be uploaded twice (a mistake means the next number; "yank" hides a version). Publish a version that has the number of a release tag. Pre-releases (`a1`, `b1`, `rc1`) are not installed unless asked for (`pip install --pre`).

By hand (if the workflow is unavailable), from your own terminal, and a token must never go to a chat or a repository: `cd python && rm -rf dist && uv build && uvx twine check dist/* && uv publish --token pypi-…`.

**What the signature does not prove:** that the packages were built from the sources. They come from GitHub's machines, and the commit in a package is only what the package says. Someone who controls the GitHub account could change a draft before you sign it. So protect that account (two-factor sign-in), and sign only a draft made by a run for a tag that you pushed.

**Still needs the network** on the first start of a Python device: the dependencies of `laborchestra` (and of the device) come from PyPI, and a Python may have to be downloaded. Offline installation is not supported yet. **macOS bundle:** `package.py` signs every program and the bundle (`sign_macos`): ad hoc by default, which makes the seal consistent (without it a Safari download is reported as "damaged"), or with `LABORCHESTRA_SIGN_IDENTITY="Developer ID Application: ..."` (hardened runtime); notarizing is not automated yet, so an ad-hoc build still needs "Open Anyway" in System Settings, Privacy & Security (or `xattr -cr LabOrchestra.app`). **No other code signing yet.** CI builds and smoke-tests the three packages (job `package`) and keeps them as artifacts for 14 days.


## Publishing the SDK (NuGet, trusted publishing)

`LabOrchestra.Sdk` goes to nuget.org from GitHub Actions (`.github/workflows/publish-sdk.yml`), with **no API key stored**: GitHub proves the workflow's identity (OIDC), `NuGet/login` exchanges it for a key that lasts one hour. Once, by the author:

1. nuget.org, your name, *Trusted Publishing*, add a policy: owner = you (or the organization), repository owner and repository of this repo, workflow file `publish-sdk.yml` (the file name only), environment empty. Scope: new packages and new versions, glob `LabOrchestra.*`. (For a private repository the policy is active for 7 days until a first successful login makes it permanent; start the workflow in time, or re-activate it.)
2. GitHub, Settings, Secrets and variables, Actions: the secret `NUGET_USER` = the nuget.org profile name (not the e-mail address).
3. GitHub, Settings, Environments, new environment `nuget`, with yourself as *Required reviewer*: the push waits for your click. (The policy on nuget.org may keep the environment empty, or name `nuget`.)
4. Test without pushing: Actions, *publish-sdk*, Run workflow (push off). It packs and checks only.
5. Publish: set `PackageVersion` in `server/LabOrchestra.Sdk/LabOrchestra.Sdk.csproj`, commit, tag `sdk-v<PackageVersion>` (e.g. `sdk-v0.1.0-alpha.1`) and push the tag. The workflow refuses a tag that does not match the package.

Whether a policy may publish a package id that does not exist yet is not stated outright in NuGet's documentation (the scope "publish new packages" with a matching glob should cover it): if the first push is refused, push that one version by hand with a key limited to `LabOrchestra.*` and use the workflow from then on. Afterwards ask for the id prefix `LabOrchestra.` (mail to account@nuget.org).
