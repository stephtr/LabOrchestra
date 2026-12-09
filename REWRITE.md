# Rewrite plan

How and in which order to build what [CLAUDE.md](CLAUDE.md) describes. CLAUDE.md holds the design and the one current list of open work ("To do"), this file the sequence. Each phase ends in something that runs; do not start the next one before its exit criteria hold.

## Strategy

- **Rebuild the framework, port the domain code.** New: device contract, transport, workers, auth, recording, client shell. Port: oscilloscope pipeline, Picoscope bindings, WebGL chart, device protocol code, UI components.
- **The old version keeps running the lab until phase 6.** It runs from a separate clone on the `legacy` branch, only fix bugs there. The rewrite was built on a `next` branch, which became `main` on 2026-12-04 (the old `main` stays in its history; the old version is on `legacy`). Cut over once; no hybrid.
- **Vertical slice first:** one demo device through every layer, before any layer gets broad.
- **Tests from the start** (there are none today). Simulated devices make everything except the real drivers testable without hardware.

## Target layout

```
server/LabOrchestra.Server      host, hubs, registry, recording, MCP
server/LabOrchestra.Sdk         public C# device API (plugins reference only this)
server/LabOrchestra.Picoscope   oscilloscope plugin
server/LabOrchestra.Tests
python/laborchestra             SDK, client, worker, CLI, profiles
drivers/                        single-file drivers of the lab (one package per driver once they are shared)
client/                         Vite app + widget SDK
templates/  docs/  examples/workspace/
```

## Phase 0: preparation and spikes

- [x] Push branch `legacy` and tag `legacy-v0`
- [ ] **Save the lab PC's local code first:** the running UI shows turbo pump widgets (COM7, COM8) and an "X" voltage control that are in no branch on GitHub. Commit and push them to `legacy`
- [ ] Then switch the lab PC's clone to `legacy` **before** the rewrite reaches `main`
- [x] Replace `server/.env` by `.env.example`; secret scan of the committed files and of the history of `server/.env` (2026-12-04: placeholders only). gitleaks over all branches and the lab-specific values also done 2026-12-04: clean
- [ ] License files, plugin exception, CLA text + bot, name policy (after ownership is settled)
- [ ] ffts redistribution check
- [x] .NET 11 with `global.json` (.NET 9 reached end of support in November 2026)
- [ ] Capture reference data from legacy: a recording, a snapshot, FFT output for a known input, a screenshot of each UI part
- [x] Author's Python `MessagePackHubProtocol` (`server/SignalRMessagePackHubProtocol.py`, reference for the own client)
- [x] CI on Windows, macOS and Linux (spikes; the code was removed 2026-12-04, it is in the git history before that date)

Spikes (throwaway code, 1-2 days each):

| Spike | Passes if | Otherwise |
|---|---|---|
| ✅ Python SignalR client (passed on Windows, Linux, macOS with own client) | server calls a Python method and gets result or error back (client results), binary stays `bin`, reconnect works | extend own client; correlation IDs over plain messages |
| ✅ Worker supervision (passed; macOS needs startup cleanup for GIL-holding orphans) | spawn via uv, stop cleanly, no orphan when the server is killed, on Windows too (Job Object) | heartbeat-based self-exit in the worker |
| ✅ Runtime widget (passed on all three) | esbuild-compiled `.tsx` loads through the import map, shares React and the SDK components with the host, styled by the server-compiled Tailwind CSS | compile CSS in the browser (313 KB compiler) |
| ✅ FFT library (pffft, see CLAUDE.md) | one cross-platform library, permissive license, at 200 MB/s (legacy uses ffts on Windows only, Accord elsewhere) | (rejected alternative: keep ffts on Windows, Accord elsewhere; speeds are similar) |

**Exit:** all four answered; results written into CLAUDE.md.

## Phase 1: walking skeleton

- [x] Device contract v0: state, `@action`, schema export from type hints, naming validation
- [x] `laborchestra` package: `Device`, worker, `connect()`
- [x] Server: registry, `ControlHub`, `DeviceHub`, worker token, passphrase login
- [x] Vite client: connection with resync, one auto-generated widget
- [x] End-to-end test: start server, demo pressure sensor, change state, read it from browser and script

**Exit:** killing the worker shows an error and recovers by itself; a script and the browser see the same state. *(Met locally on macOS, see `python/tests/test_integration.py` and `client/e2e/e2e.mjs`; CI on all three systems in `.github/workflows/ci.yml`.)*

Known gaps of the skeleton, all belonging to phase 2: whole-state updates instead of patches; `persist` is declared in the schema but not yet stored; worker logs go to the server console only (not to the UI or to scripts); no uv environments (a configured interpreter is used); no leftover-worker cleanup at start and no Job Object on Windows; no TLS; the first-start passphrase file is only created, not yet shown to scripts; the generic widget shows the state as a tree only.

## Phase 2: core

Done (CI green on all three systems; see `python/tests/test_integration.py`):

- [x] Workspace and `devices.json`, watched: devices are added, changed and removed at runtime without restarting the server; a broken file is reported and changes nothing
- [x] Secrets: `{"secret": "name"}` in a device's options, values in the data directory, never in the workspace, state or logs; setting a secret restarts the devices that use it
- [x] Restart a device on demand (`lab.pressure.restart()`)
- [x] Structured logging end to end: workers (also what they log before registering), server and supervisor, ring buffer per source plus daily files, live log view in the client, `lab.pressure.logs()` for scripts; action errors carry type, message and traceback
- [x] State patches (`{"set": {"channels.1.pressure": 3e-7}}`) with a revision per device; server, Python client and browser client apply them and resync on a gap (randomized test of 12 x 25 changes)
- [x] Persisted settings (`persist = [...]`): saved by the server, restored when a worker starts
- [x] Recording service: recordings and snapshots with tags, every change of every device as an event with time and cause (`device`, `ui`, `script`, `device:<id>`, `supervisor`), header with the states at start and end, crash-safe (a recording the server did not finish is repaired at the next start), `lab.recording(...)`, `load_recording` with `series`, `state_at`, `changes`
- [x] Authentication basics: no localhost bypass, token per started worker, `Origin` check (done in phase 1)

Open:

- [x] uv environments per device: dependencies from the PEP 723 header of the device file, `laborchestra` installed into each (from `python/` in a checkout; a bundled wheel in a release is still to do), shared by devices with the same needs, immutable, a failed build leaves nothing behind; an interpreter named with `python` is used as it is; without uv the error says what to do
- [x] Environments: listed (`lab.list_environments()`, panel on the Devices page), unused ones removed after N days (`cleanup_environments`; an old environment stays for 30 days, so going back to an older device file, e.g. with git, finds it ready: that is the rollback), Pythons offered in the device dialog (`list_pythons`)
- [x] Lifecycle states: `reconnecting` (the worker process lives, its connection dropped), `degraded` (three actions in a row failed for a reason on the device's side, or a state update was rejected; the device stays usable, one success ends it; wrong arguments and a move stopped on purpose do not count)
- [x] Workers do not outlive the server: Job Object (Windows), `PR_SET_PDEATHSIG` from one long-lived spawning thread (Linux), and on every platform the next start kills leftovers by recorded PID + start time before devices open their hardware (`WorkerGuard`; tested with a worker stuck in a GIL-holding call)
- [x] Management UI: Devices page with add / change / restart / remove, the option form generated from the device file (`--describe`), secrets panel; the same operations for scripts (`lab.add_device`, ...); logo (light/dark) and favicon
- [x] Device files are watched: "changed" with a restart button, `auto_restart` per device (opt-in)
- [ ] *Moved to phase 4 / scaffolding:* catalog of installable device packages, "New device" scaffolding, editing `views`, buttons for tokens in the UI
- [x] SQLite event log (`events.db` in the data folder: actions with caller, status changes), history of numeric fields (one value per field per 10 s, 30 days), notes, unique ids for recordings and notes; `lab.events()`, `lab.history()`, `lab.add_note()`, `lab.notes()`
- [x] Authentication: tokens for remote workers (`create_token`/`list_tokens`/`revoke_token`, stored hashed, bound to one `"remote": true` device), TLS (standard Kestrel certificate settings; `LABORCHESTRA_CA_FILE` for a lab certificate; tested with a self-signed one). Still open: the MCP token and its off/read-only/control mode (with the MCP server), buttons for tokens in the UI
- [x] C# SDK and plugin loading: `LabOrchestra.Sdk`, `[Driver]`/`[Action]`, in-process host with schema, patches, actions, logs, restart; plugins in `plugins/` loaded in their own context; management API (`list_drivers`, `describe_driver`, `add_device(driver=...)`)
- [x] Protocol version: clients send `?protocol=N`, the server answers 426 with a clear message when it does not speak it (current and previous major are supported), `GET /api/protocol`
- [x] `devices.json` carries a `version` (a file without one is 1); a newer one is refused with a clear message and left untouched. Migrations (with a backup) are added when the first format change comes
- [x] Environments are immutable and old ones stay (see above), which is the rollback
- [x] Data streams of devices into recordings (`.npy`, with the oscilloscope); *recording controls in the client: phase 4*
- [x] Client errors reported to the server (React error boundary, `window.onerror`, unhandled rejections; source `client` in the log, rate-limited, deduplicated)

Lessons (kept so they are not learned twice): a client that fetches a snapshot while events arrive can be given a snapshot older than an event it already applied (the "device ready" flake of the first integration test, on every OS): snapshots carry a `version` that counts every change of the device and the client keeps the newer;  hosted services stop in reverse order and the web server stops first, so something that the web server waits for (workers connected over WebSockets) must be told to stop when the shutdown begins (`ApplicationStopping`), not in `StopAsync`; SignalR rejects a void completion for a call that expects a result; a worker must not send anything before its first registration (a patch that overtakes `register` is rejected), found only on a slow CI machine and reproduced locally with CPU load; tests that wait for "some" warning or "some" status change are racy, wait for the specific effect.

**Exit (met):** devices can be added, changed and removed at runtime; an interrupted recording (server killed) stays readable. Left for later on purpose: the MCP token (comes with the MCP server), bundled `laborchestra` wheel (packaging, phase 7).

## Phase 3: devices and streaming (two independent tracks)

Track A, Python devices:
- [x] Elliptec, polarimeter and PolarizationLock ported to `drivers/` (simulated in CI, closed-loop test); the API changes they led to are in CLAUDE.md (flush before the result, `lock`, `wait_for`, `simulate`)
- [x] Smaract (SmarAct MCS2; `stop` interrupts a move, found and fixed the one-call-at-a-time SignalR default) and Pfeiffer (streaming device) ported (Smaract CTL calls untested on hardware); RS SMA100B ported and the contract declared v1 (`docs/src/content/docs/concepts/device-contract.md`). The lab's own locks (polarization, Smaract z) are not part of the public drivers
- [x] Pfeiffer, RS SMA100B, Smaract
- [x] Profiles in code (`laborchestra.profiles`): `PressureSensor` (Pfeiffer, demo gauge), `Polarimeter` (Thorlabs, physics test device), `Positioner` (Elliptec, Smaract; Elliptec linear stages now in micrometers), `FrequencyGenerator` (SMA100B); JSON derived from the classes, units shown in the card, conformance tests on every driver and on the running simulated devices. C# drivers declare profiles with `[Profile("oscilloscope", 1)]` and units with `[Unit("Hz")]` on state properties; `check_schema` checks a running C# device against the Python definition (the simulated oscilloscope in CI). Found by that test: integers of C# state reached clients as doubles (a conditional expression in `Plain.FromJson`). Open: a second `FrequencyGenerator` driver

Track B, oscilloscope:
- [x] `OscilloscopeWithStreaming` split: `OscilloscopeBase` (rings, FFT, averaging, display, recording) + a driver that only acquires; simulated oscilloscope; 8 tests (tones where they belong, zoom, decimation, time trace, controls, FFT against a DFT, stop/start, continuous `.npy` channels, crash repair)
- [x] NumSharp and Accord replaced (`NpyWriter`, `ManagedRealFft`); the ring buffers are constants of the oscilloscope base (not options)
- [x] pffft through P/Invoke behind `IRealFft` (built from `native/pffft`, managed fallback, windowing straight from the ring into the FFT input). Throughput at 200 MB/s still to be measured (the load test)
- [x] Picoscope 4000a/5000a plugins (`server/Plugins/Picoscope`, `AcquireAsync`; PicoSDK installed by the user, loaded at runtime). Compiles and reports a missing SDK in CI; **not yet tried on hardware** (needs a unit in the lab: open, ranges, streaming at the FFT frequency, restart after a channel change, 5000a test signal)
- [x] `StreamHub`: per-client subscriptions, newest frame at send time, `received` and `ack` as two signals, window that follows the round trip time (a client 300 ms away keeps 30 fps; tested with delayed confirmations); display rendering holds no lock of the FFT (only a short copy of the spectrum)
- [ ] FFT results match the legacy reference data (needs a recording and a snapshot from the lab PC)
- [x] The oscilloscope widget in the client (spectrum and trace from the `display` stream, zoom asks the server for the range)

**Exit:** real hardware works; 200 MB/s recording for 10 minutes without gaps while a throttled client is connected and memory stays flat.

## Phase 4: client

- [x] Port widgets: oscilloscope, pressure, RF generator, stage, polarimeter, recording controls (locks are lab-internal; pumps and voltage outputs need profiles first)
- [x] Device management: list, schema forms, logs, restart, **New device** from templates, remote workers with revocable tokens, views duplicate/rename/reorder (open: catalog of installable packages)
- [x] Views: split tree with movable gutters + compact strip (S/M), edit mode with drag and drop, picker, several views, server-side files (phone layout dropped: not a priority)
- [x] Runtime widgets of the workspace (`widgets/*.tsx`), widget SDK, error boundary, reload on change, server-built Tailwind stylesheet, New widget ; settings (props) per widget instance; device packages with devices and widgets through entry points (open: catalog of installable packages, comes with publication)

**Exit:** today's hard-coded dashboard is reproduced as a view without code changes. *(Reproduced with simulators as `workspace/views/dashboard.json`; open: the voltage output "X" as a `number` widget, the lock buttons, and checking the real devices on the lab PC.)*

## Phase 5: procedures

- [x] `@procedure`, generated form, progress, logs, pause/abort, reservations (Procedures page, run history, example `detuning_scan`)
- [x] Event bus and triggers: `@procedure(on="recording.finished")` (also `recording.discarded`, `snapshot.saved`, `device.error`), started after the files are closed, never blocks or fails the recording
- [x] Background services (`Service`, own section on the Devices page, hidden from dashboards, restart on file change, header warning, templates)
- [x] Port the detuning scan (generic, without the lab's phase-noise socket)
- [x] Port ParticleName, PressureUploader, TurboUploader, and the Slack remote control of the pumps as service templates (`particle_name`, `uploader`, `slack_pumps`, `slack_notifier`); untested against Slack/OpenAI and the real pumps

**Exit (met):** aborting or killing a scan leaves the recording closed and devices in a defined state (tested: abort runs the cleanup, a killed or crashed run has its recording closed with `interrupted: true`).

## Phase 6: lab cutover

- [ ] Parity checklist from the legacy UI, checked on the lab PC
- [ ] Convert settings; check existing analysis scripts against new recordings
- [ ] Run a week of real measurements; rollback = start legacy
- [ ] Remove pythonnet, SpaYarp, Next.js and legacy code

**Exit:** nobody needed legacy for a week.

## Phase 7: public 0.1

- [x] MCP server at `/mcp` with tokens, modes, audit via the event log, stdio bridge and installers (Devices page and `laborchestra mcp install`); [ ] file tools, plots, `requires_confirmation`, docs
- [ ] Scaffolding, templates, CLI, `check`, generated stubs
- [ ] Docs: quick start, device, procedure, widget, deployment; AI docs from the same source
- [ ] Packaging per platform [x] self-contained release folders with smoke test in CI; [x] tray app (first version: first run, supervision, autostart, one-time login); [x] network access with certificate and `laborchestra trust` (browser acceptance to be checked by a person), [ ] installer, signing, PyPI release (prepared, the author uploads), offline install, third-party notices of the client's npm packages
- [ ] Updates: [x] release layout (launcher + versions; macOS bundle with the server inside), signed version file and signing tool (`packaging/sign`), release workflow to a draft release; [ ] the author makes the keys; [x] update check and notice (tray, dashboard, can be switched off); [x] redirect on laborchestra.com; [x] install with preflight, backup, rollback; CI test of updates between packages made from the same build, also a failing one; [x] plugin SDK with its own version, refused with a reason if it does not fit (also before an update); [ ] before the first public release: review the SDK 1.0 surface; from the first release on, keep the promise within a major in CI (an API comparison with the released SDK, and compiled plugins of released versions run against the new server, not rebuilt); [ ] test an update from the previous *release* in CI (once there is one); [ ] by hand: install, go back and a failed update with the real menu and windows on Windows and macOS; [ ] after an update, the interpreter that Claude Desktop/Code were set up with (an environment of the old version) must be checked
- [ ] Remove lab-specific values; example workspace with simulators only

**Exit:** someone outside the group installs it on a clean PC and writes a device using only the docs.

## Legacy inventory from the lab PC (`legacy/legacy-devices`, `legacy/legacy-widgets`)

- Done: `PfeifferTurboPumps.py` + `TurboPump.tsx` -> `drivers/pfeiffer_turbo_pump.py`, profile `TurboPump`, widget `turbo_pump` (Slack control left out, see phase 5).
- `Verdi.py` + `verdi.tsx` (+ `Verdi/`): Coherent Verdi laser and chiller with a power-on sequence (chiller, cooling water, key switch, laser on; shutter closed), temperature upload. Not ported: needs a laser profile (power, shutter, on/off) and a multi-step action with progress; do with the first procedure work.
- `Innolas.cs` + `innolas.tsx`: C# driver, simple start/stop shooting; port as a C# plugin (Later).
- `Laser status.py`: lab-internal service (Slack message + web page for the lab network, checks which scripts run). Not a driver; stays lab-specific, to be re-done on top of the event bus and the sensor-website idea.

## Later

Innolas driver, lab notebook, sensor website, Claude Desktop bridge, more templates, catalog of community devices.

## Rules

- A contract change after the phase 3 freeze needs a version bump.
- No feature outside the current phase; put ideas under Later.
- When a decision changes, update CLAUDE.md in the same commit.

## Open decisions

| Decision | Needed by | Proposal |
|---|---|---|
| Ownership | phase 0, before publishing | clarify with the university (license, CLA, commercial use); then add license files |
| Grid library | phase 4 | react-grid-layout; check React 19 support |
