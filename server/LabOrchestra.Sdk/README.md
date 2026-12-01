# LabOrchestra.Sdk

The C# SDK of [LabOrchestra](https://laborchestra.com): write devices (drivers) that run inside the LabOrchestra server, as plugins.

> **Pre-release.** LabOrchestra is under heavy development. Documentation is still to come.

A plugin is a library with a class that derives from `Device<TOptions, TState>` and is marked `[Driver("name")]`. Its public properties are options and state, its public methods marked `[Action]` are callable from the dashboard, scripts and other devices:

```csharp
using LabOrchestra.Sdk;

public sealed class Options { public bool Simulate { get; set; } = true; }
public sealed class State { public double Value { get; set; } }

[Driver("my_device")]
public sealed class MyDevice : Device<Options, State>
{
    [Action] public void SetValue(double value) => Update(s => s.Value = value);
}
```

Build it and put the result into the `plugins` folder of a LabOrchestra workspace: the server loads it while it runs.

**Versions.** The SDK has a version of its own. A plugin built for SDK 1.x works with later 1.x versions; a new major version may break plugins, and they have to be rebuilt (the server says so before an update is installed).

License: Apache-2.0.
