---
title: Glossary
description: "Device, driver, service, plugin, package, procedure, profile: what the words mean."
sources:
  - python/src/laborchestra/device.py
  - server/LabOrchestra.Server/Workspace.cs
---

**Device**
: One instrument (or one thing that behaves like one) as the server runs it: it has an id (`vacuum_gauge`), options, a state, actions and a status. Listed in `devices.json`. Scripts reach it as `lab.vacuum_gauge`.

**Option**
: A setting of a device that is fixed while it runs, such as its serial port: set in the device's dialog (**Add device…** or **Change…**) and kept in `devices.json`. A change restarts the device.

**State**
: The live values of a device that everyone sees (dashboards, scripts, recordings), such as a pressure or a position.

**Action**
: Something a device can be asked to do, such as `set_position`: a button in a widget, a method in a script.

**Channel**
: One of several equal parts of a device (the two gauges of a controller), an entry of `channels` in its state. Counted from 0; labelled with the option `channel_names` ("Chamber"), and reached in scripts by the name made from the label (`lab.gauge.chamber`).

**Driver**
: The code that makes a device: a Python file or package, or a C# class. One driver can be used for several devices (two gauges of the same kind). **Add device…** takes a driver and makes a device of it.

**Service**
: A device without hardware: a background task such as an uploader or a Slack bot. It has its own section on the Devices page and stays off the dashboards.

**Plugin**
: A `.dll` built in **C#** that brings one or more drivers and runs *inside* the server (for high data rates). Python drivers are not called plugins.

**Package**
: A Python package (from PyPI, a folder or a wheel) that offers drivers, and possibly widgets, through entry points. See [Device packages](/docs/guides/device-packages/).

**Shipped driver**
: A Python driver that comes with LabOrchestra (`"driver": "thorlabs_elliptec"` in devices.json). It is updated with LabOrchestra; you can make your own copy to change it.

**Profile**
: The common shape of devices of one kind (pressure gauge, positioner, generator, ...): the state fields, units and actions. A driver that follows a profile gets the matching widgets for free. See [Profiles](/docs/reference/profiles/).

**Procedure**
: A Python function that runs a measurement (a scan, a timed recording), with progress, pause and abort. See [Procedures](/docs/guides/procedures/).

**Widget**
: A piece of the dashboard that shows or controls a device. Built-in ones come with LabOrchestra; you can write your own in TypeScript.

**View**
: One layout of the dashboard, a tab; a file in `views/` of the workspace.

**Preset**
: Saved parameters of a procedure, started with one click (the timed recordings are presets).

**Tag**
: A name and a value attached to a recording (`detuning = 200 kHz`), to find and filter it later.

**Workspace**
: The folder of your lab's setup: `devices.json`, views, procedures, widgets, your own drivers. Meant to live in git.

**Worker**
: The process in which a Python device runs. Usually started by the server; a **remote worker** is one you start yourself on another computer.

**Recording**
: Data saved from start to stop (the state of every device, every change in between, and streamed data such as oscilloscope channels). A **snapshot** is the state at one moment.
