using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace LabOrchestra.Server.Devices;

/// <summary>"New device": makes a device file from a template, registers it in devices.json and starts it (simulated, see the templates).
/// Templates are <c>templates/device/&lt;id&gt;.py.tmpl</c> next to the server and in the workspace (the workspace's win by id). One
/// implementation for the UI, scripts and later the CLI and MCP. It never overwrites a file.</summary>
public sealed partial class Scaffolder(Workspace workspace, DeviceCatalog catalog, DeviceRegistry registry, ILogger<Scaffolder> log)
{
	public static readonly string[] Connections = ["none", "serial", "tcp", "visa"];

	private static readonly Dictionary<string, string> ConnectionOptions = new()
	{
		["none"] = "",
		["serial"] = "    port: SerialPort = \"\"  # serial port, e.g. \"COM3\" or \"/dev/ttyUSB0\": the dialog for adding the device offers the computer's ports\n    baudrate: int = 9600\n",
		["tcp"] = "    host: str = \"\"  # address of the instrument\n    tcp_port: int = 5025\n",
		["visa"] = "    resource: str = \"\"  # VISA resource name, e.g. \"TCPIP0::192.168.0.10::INSTR\"\n",
	};

	/// <summary>What a connection puts into a new device (the template's placeholders): the dependencies of its PEP 723 header, the import, the lines
	/// in <c>connect</c> that open it (inside <c>if not self.simulate</c>, replacing the template's "TODO: open the connection"), and a <c>close</c>.
	/// The transports are <c>laborchestra.transport</c>: a lost link raises <c>ConnectionLost</c> / <c>TransportTimeout</c>, which make the device
	/// offline and reconnect it by itself.</summary>
	private sealed record ConnectionCode(string[] Dependencies, string Import, string Connect, string Close);

	private const string CloseTransport = "    def close(self):\n        if getattr(self, \"transport\", None):\n            self.transport.close()\n";

	private static readonly Dictionary<string, ConnectionCode> ConnectionCodes = new()
	{
		["none"] = new([], "", "", ""),
		["serial"] = new(["pyserial"], "from laborchestra.transport import Serial\n",
			"            if not self.port:\n                raise ValueError(\"Set the option 'port' (e.g. COM3 or /dev/ttyUSB0), or 'simulate' to run without hardware\")\n" +
			"            self.transport = Serial(self.port, self.baudrate, termination=\"\\r\").open()  # TODO: the termination and the timeout of your instrument\n" +
			"            # TODO: self.transport.query(\"ID?\") asks and returns the reply line; write() only sends. A cable that is pulled raises ConnectionLost: the\n" +
			"            # device goes offline and connects again by itself.\n", CloseTransport),
		["tcp"] = new([], "from laborchestra.transport import Scpi, Tcp\n",
			"            if not self.host:\n                raise ValueError(\"Set the option 'host' (address of the instrument), or 'simulate' to run without hardware\")\n" +
			"            self.transport = Tcp(self.host, self.tcp_port).open()\n" +
			"            self.scpi = Scpi(self.transport)\n" +
			"            self.state[\"identity\"] = self.scpi.idn()  # TODO: query_float(\"...\"), write(\"...\"), check_errors(); an unreachable instrument makes the device offline\n", CloseTransport),
		["visa"] = new(["pyvisa"], "from laborchestra.transport import Scpi, Visa\n",
			"            if not self.resource:\n                raise ValueError(\"Set the option 'resource' (VISA resource name), or 'simulate' to run without hardware\")\n" +
			"            self.transport = Visa(self.resource).open()\n" +
			"            self.scpi = Scpi(self.transport)\n" +
			"            self.state[\"identity\"] = self.scpi.idn()  # TODO: query_float(\"...\"), write(\"...\"), check_errors(); an unreachable instrument makes the device offline\n", CloseTransport),
	};

	[GeneratedRegex("^[a-z][a-z0-9]*(_[a-z0-9]+)*$")]
	private static partial Regex SnakeCase();

	[GeneratedRegex("^[A-Z][A-Za-z0-9]{0,39}$")]
	private static partial Regex PascalCase();

	/// <summary>Where the files of a new plugin project go, and where each comes from (templates/plugin).</summary>
	private static readonly (string Template, string Target)[] PluginFiles =
	[
		("Plugin.csproj.tmpl", "{name}.csproj"), ("Device.cs.tmpl", "{name}Device.cs"), ("README.md.tmpl", "README.md"), ("gitignore.tmpl", ".gitignore"),
		("vscode-launch.json.tmpl", ".vscode/launch.json"), ("vscode-tasks.json.tmpl", ".vscode/tasks.json"),
	];

	/// <summary>A project for a C# plugin in <c>plugin_src/&lt;Name&gt;</c> of the workspace: one driver, simulated until it is filled in, that builds into
	/// the workspace's plugins folder (which the server watches), with a reference to the NuGet package of this server's SDK and what VS Code needs to build and attach.
	/// Never overwrites.</summary>
	public Dictionary<string, object?> CreatePlugin(string name)
	{
		name = name.Trim();
		if (!PascalCase().IsMatch(name)) throw new ArgumentException("A plugin is named like a C# class: letters and digits, starting with a capital (for example Camera, or SmarActMcs2)");
		var driver = SnakeCase().IsMatch(name.ToLowerInvariant()) && name.All(char.IsLetterOrDigit)
			? string.Concat(name.Select((c, i) => char.IsUpper(c) && i > 0 && (char.IsLower(name[i - 1]) || (i + 1 < name.Length && char.IsLower(name[i + 1]) && char.IsUpper(name[i - 1]))) ? "_" + char.ToLowerInvariant(c) : char.ToLowerInvariant(c).ToString())) : name.ToLowerInvariant();
		var folder = Path.Combine(workspace.Path, "plugin_src", name);
		if (Directory.Exists(folder)) throw new ArgumentException($"{folder} exists already: nothing was changed");
		// the number of the NuGet package of the SDK this server has (the assembly's own version has no pre-release mark)
		var sdkVersion = typeof(LabOrchestra.Sdk.Device).Assembly.GetCustomAttributes(typeof(System.Reflection.AssemblyInformationalVersionAttribute), false)
			.Cast<System.Reflection.AssemblyInformationalVersionAttribute>().FirstOrDefault()?.InformationalVersion.Split('+')[0]
			?? throw new InvalidOperationException("The version of the SDK of this server is not known, so there is nothing to build a plugin against");
		var framework = $"net{Environment.Version.Major}.0";
		var values = new Dictionary<string, string> { ["name"] = name, ["driver"] = driver, ["framework"] = framework, ["sdk_version"] = sdkVersion, ["logging_version"] = $"{Environment.Version.Major}.0.*-*" };
		var templates = Path.Combine(AppContext.BaseDirectory, "templates", "plugin");
		var made = new List<string>();
		try
		{
			foreach (var (template, target) in PluginFiles)
			{
				var text = File.ReadAllText(Path.Combine(templates, template));
				foreach (var (key, value) in values) text = text.Replace("{{" + key + "}}", value);
				var path = Path.Combine(folder, target.Replace("{name}", name).Replace('/', Path.DirectorySeparatorChar));
				Directory.CreateDirectory(Path.GetDirectoryName(path)!);
				using (var stream = new FileStream(path, FileMode.CreateNew, FileAccess.Write)) stream.Write(System.Text.Encoding.UTF8.GetBytes(text));
				made.Add(path);
			}
		}
		catch
		{
			try { Directory.Delete(folder, recursive: true); } catch (IOException) { } // nothing is left half made
			throw;
		}
		log.LogInformation("Plugin project {Name} created in {Folder}", name, folder);
		return new() { ["path"] = folder, ["driver"] = driver, ["project"] = Path.Combine(folder, name + ".csproj"), ["output"] = Path.Combine(workspace.Path, "plugins"), ["files"] = made };
	}

	private sealed record Template(string Id, string Title, string Description, string? Profile, string Source, string Path, string? Needs = null);

	/// <summary>The templates of a kind: "device", "service", "procedure" (*.py.tmpl) or "widget" (*.tsx.tmpl).</summary>
	private IEnumerable<Template> Templates(string kind = "device")
	{
		var extension = kind == "widget" ? ".tsx.tmpl" : ".py.tmpl";
		var found = new Dictionary<string, Template>();
		foreach (var (folder, source) in new[] { (Path.Combine(AppContext.BaseDirectory, "templates", kind), "built-in"), (Path.Combine(workspace.Path, "templates", kind), "workspace") })
		{
			if (!Directory.Exists(folder)) continue;
			foreach (var file in Directory.EnumerateFiles(folder, "*" + extension).Where(Workspace.IsVisible).Order())
			{
				var id = Path.GetFileName(file)[..^extension.Length];
				if (!SnakeCase().IsMatch(id)) continue;
				var meta = Header(file);
				found[id] = new Template(id, meta.GetValueOrDefault("title") ?? id, meta.GetValueOrDefault("description") ?? "", meta.GetValueOrDefault("profile"), source, file, meta.GetValueOrDefault("needs"));
			}
		}
		return found.Values.OrderBy(t => t.Id == "blank" ? 0 : 1).ThenBy(t => t.Title);
	}

	/// <summary>The first line of a template: <c># template {"title": "...", "description": "...", "profile": "..."}</c> (<c>//</c> in TypeScript).</summary>
	private static Dictionary<string, string> Header(string file)
	{
		var first = File.ReadLines(file).FirstOrDefault() ?? "";
		var start = first.StartsWith("# template ") || first.StartsWith("// template ") ? first.IndexOf('{') : -1;
		if (start < 0) return [];
		try { return JsonSerializer.Deserialize<Dictionary<string, string>>(first[start..]) ?? []; }
		catch (JsonException) { return []; }
	}

	public List<Dictionary<string, object?>> List(string kind = "device") => Templates(kind)
		.Select(t => new Dictionary<string, object?> { ["id"] = t.Id, ["title"] = t.Title, ["description"] = t.Description, ["profile"] = t.Profile, ["source"] = t.Source, ["needs"] = t.Needs })
		.ToList();

	/// <summary>Adds <paramref name="name"/> to the template's <c>from laborchestra import ...</c> line (classes first, as the shipped files write it).</summary>
	private static string ImportFromLaborchestra(string text, string name) =>
		Regex.Replace(text, @"(?m)^from laborchestra import ([^\n#]+)$", m =>
		{
			var names = m.Groups[1].Value.Split(',', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries).Append(name).Distinct()
				.OrderBy(n => char.IsLower(n[0])).ThenBy(n => n, StringComparer.Ordinal);
			return "from laborchestra import " + string.Join(", ", names);
		}, RegexOptions.None, TimeSpan.FromSeconds(1));

	/// <summary>Fills the connection's placeholders. With a real connection the "TODO: open the connection" line that follows <c>{{connection}}</c> is replaced
	/// by the code; without one the template's own line stays. A template of the lab's own that has no placeholder is left as it is.</summary>
	private static string ApplyConnection(string text, ConnectionCode code)
	{
		// always there, also without a library, so that adding one is a word in a list (the server installs what it lists)
		var header = "# /// script\n# requires-python = \">=3.11\"\n"
			+ (code.Dependencies.Length == 0
				? "# dependencies = []  # libraries this file imports, e.g. [\"numpy\", \"requests\"]: LabOrchestra installs them for it\n"
				: $"# dependencies = [{string.Join(", ", code.Dependencies.Select(d => $"\"{d}\""))}]  # libraries this file imports: LabOrchestra installs them for it\n")
			+ "# ///\n";
		text = text.Replace("{{header}}\n", header).Replace("{{imports}}\n", code.Import).Replace("{{close}}\n", code.Close.Length == 0 ? "" : "\n" + code.Close);
		return code.Connect.Length == 0
			? text.Replace("{{connection_hint}}\n", "")
			: Regex.Replace(text, @"\{\{connection_hint\}\}\n[ ]*raise NotImplementedError\(""TODO: open the connection[^\n]*\n", _ => code.Connect);
	}

	/// <summary>"Load the demo setup": the simulated instruments, a dashboard and a procedure of <c>templates/demo</c>, for a workspace that has no devices yet. Files that
	/// exist are never overwritten; the devices use the shipped drivers in place.</summary>
	public async Task<Dictionary<string, object?>> LoadDemoAsync()
	{
		if (workspace.Devices.Count > 0) throw new ArgumentException("This workspace has devices already: the demo is only offered to an empty one");
		var source = Path.Combine(AppContext.BaseDirectory, "templates", "demo");
		if (!Directory.Exists(source)) throw new InvalidOperationException("This installation has no demo setup");
		var copied = new List<string>();
		foreach (var file in Directory.EnumerateFiles(source, "*", SearchOption.AllDirectories))
		{
			var relative = Path.GetRelativePath(source, file).Replace('\\', '/');
			if (relative == "devices.json") continue;
			var target = Path.Combine(workspace.Path, relative);
			if (File.Exists(target)) continue;
			Directory.CreateDirectory(Path.GetDirectoryName(target)!);
			File.Copy(file, target);
			copied.Add(relative);
		}
		var demo = System.Text.Json.JsonSerializer.Deserialize<DevicesFile>(File.ReadAllText(Path.Combine(source, "devices.json")), new System.Text.Json.JsonSerializerOptions(System.Text.Json.JsonSerializerDefaults.Web))
			?? throw new InvalidOperationException("The demo's devices.json is empty");
		foreach (var (id, config) in demo.Devices ?? []) await catalog.AddAsync(id, config);
		log.LogInformation("Demo setup loaded: {Devices} devices, {Files} files", demo.Devices?.Count ?? 0, copied.Count);
		return new() { ["devices"] = (demo.Devices ?? []).Keys.Order().ToList(), ["files"] = copied };
	}

	/// <summary>Creates <c>devices/&lt;id&gt;.py</c> and the entry in devices.json; the device starts at once. Returns what was made.
	/// <paramref name="kind"/> "service" makes a background task (templates/service, file in services/): no connection, and it runs for real from the start.</summary>
	public async Task<Dictionary<string, object?>> CreateAsync(string templateId, string id, string connection, string? python, string kind = "device")
	{
		var service = kind == "service";
		if (!SnakeCase().IsMatch(id)) throw new ArgumentException($"The name '{id}' must be snake_case: lowercase letters, digits and underscores, starting with a letter (e.g. vacuum_pump)");
		if (Supervision.Stubs.ReservedId(id) is { } reserved) throw new ArgumentException(reserved);
		if (service) connection = "none";
		if (!ConnectionOptions.TryGetValue(connection, out var options)) throw new ArgumentException($"Unknown connection '{connection}' (one of {string.Join(", ", Connections)})");
		var template = Templates(kind).FirstOrDefault(t => t.Id == templateId) ?? throw new ArgumentException($"There is no {(service ? "service " : "")}template '{templateId}' (templates: {string.Join(", ", Templates(kind).Select(t => t.Id))})");
		if (workspace.Devices.ContainsKey(id)) throw new ArgumentException($"There is already a device '{id}'");

		var folder = service ? "services" : "devices";
		var relative = $"{folder}/{id}.py";
		var full = Path.Combine(workspace.Path, folder, id + ".py");
		if (File.Exists(full)) throw new ArgumentException($"{relative} exists already; it is never overwritten. Choose another name, or add it as a device on the Devices page");

		var title = char.ToUpper(id[0]) + id[1..].Replace('_', ' ');
		var text = File.ReadAllText(template.Path).Replace("\r\n", "\n"); // a checkout on Windows has CRLF
		text = text[(text.IndexOf('\n') + 1)..]; // the header line is not part of the device
		var code = ConnectionCodes[connection];
		text = ApplyConnection(text, code);
		text = text.Replace("{{options}}", options.TrimEnd('\n')).Replace("{{class_name}}", ClassName(id)).Replace("{{title}}", title).Replace("{{name}}", id);
		if (text.Contains("port: SerialPort")) text = ImportFromLaborchestra(text, "SerialPort"); // after the options, which bring it
		text = Regex.Replace(text, @"\n{3,}(?=    (simulate|poll_s|channel_count))", "\n\n"); // no empty option block: no blank-line gap

		Directory.CreateDirectory(Path.GetDirectoryName(full)!);
		await using (var stream = new FileStream(full, FileMode.CreateNew, FileAccess.Write)) // CreateNew: never overwrites, even in a race
			await stream.WriteAsync(new UTF8Encoding(false).GetBytes(text.Replace("\r\n", "\n")));
		try
		{
			await catalog.AddAsync(id, new DeviceConfig(File: relative, Python: string.IsNullOrWhiteSpace(python) ? null : python, Description: service ? $"New background task ({template.Title.ToLowerInvariant()})" : $"New {template.Title.ToLowerInvariant()}, running on simulated values until its code is written"));
		}
		catch
		{
			File.Delete(full); // nothing half-made is left behind
			throw;
		}
		log.LogInformation("{Kind} {Device} created from the template {Template} ({File})", service ? "Service" : "Device", id, templateId, relative);
		return new() { ["device"] = id, ["file"] = relative, ["path"] = full, ["template"] = templateId, ["kind"] = kind };
	}

	/// <summary>Creates <c>widgets/&lt;name&gt;.tsx</c> from a template (never overwrites), and puts the type file for the SDK next to it so that
	/// editors know what <c>@laborchestra/widget</c> offers. The server builds the widget as soon as it appears.</summary>
	public Task<Dictionary<string, object?>> CreateWidgetAsync(string templateId, string name)
	{
		if (!SnakeCase().IsMatch(name)) throw new ArgumentException($"The name '{name}' must be snake_case: lowercase letters, digits and underscores, starting with a letter (e.g. big_pressure)");
		var template = Templates("widget").FirstOrDefault(t => t.Id == templateId) ?? throw new ArgumentException($"There is no widget template '{templateId}' (templates: {string.Join(", ", Templates("widget").Select(t => t.Id))})");
		var folder = Path.Combine(workspace.Path, "widgets");
		var full = Path.Combine(folder, name + ".tsx");
		if (File.Exists(full) || Directory.Exists(Path.Combine(folder, name))) throw new ArgumentException($"widgets/{name}.tsx exists already; it is never overwritten. Choose another name");

		var text = File.ReadAllText(template.Path).Replace("\r\n", "\n"); // a checkout on Windows has CRLF
		text = text[(text.IndexOf('\n') + 1)..];
		var title = char.ToUpper(name[0]) + name[1..].Replace('_', ' ');
		text = text.Replace("{{class_name}}", ClassName(name)).Replace("{{title}}", title).Replace("{{name}}", name).Replace("\r\n", "\n");
		Directory.CreateDirectory(folder);
		using (var stream = new FileStream(full, FileMode.CreateNew, FileAccess.Write))
			stream.Write(new UTF8Encoding(false).GetBytes(text));
		var types = Path.Combine(AppContext.BaseDirectory, "templates", "widget", "laborchestra-widget.d.ts");
		var typesTarget = Path.Combine(folder, "laborchestra-widget.d.ts");
		if (File.Exists(types) && !File.Exists(typesTarget)) File.Copy(types, typesTarget);
		log.LogInformation("Widget {Widget} created from the template {Template}", name, templateId);
		return Task.FromResult<Dictionary<string, object?>>(new() { ["widget"] = $"ws:{name}", ["name"] = name, ["file"] = $"widgets/{name}.tsx", ["path"] = full, ["template"] = templateId });
	}

	/// <summary>Creates <c>procedures/&lt;name&gt;.py</c> from a template (never overwrites); the server lists it at once. A template that says
	/// <c>"needs": "action"</c> (the parameter scan) is filled in for one action of a device: the number parameter it steps (the last int or float),
	/// the other parameters as parameters of the procedure, and where the state keeps the value, so that it is put back at the end.</summary>
	public Dictionary<string, object?> CreateProcedure(string templateId, string name, string? device = null, string? action = null)
	{
		if (!SnakeCase().IsMatch(name)) throw new ArgumentException($"The name '{name}' must be snake_case: lowercase letters, digits and underscores, starting with a letter (e.g. detuning_scan)");
		var template = Templates("procedure").FirstOrDefault(t => t.Id == templateId) ?? throw new ArgumentException($"There is no procedure template '{templateId}' (templates: {string.Join(", ", Templates("procedure").Select(t => t.Id))})");
		var relative = $"procedures/{name}.py";
		var full = Path.Combine(workspace.Path, "procedures", name + ".py");
		if (File.Exists(full)) throw new ArgumentException($"{relative} exists already; it is never overwritten. Choose another name");

		var text = File.ReadAllText(template.Path).Replace("\r\n", "\n");
		text = text[(text.IndexOf('\n') + 1)..];
		var title = char.ToUpper(name[0]) + name[1..].Replace('_', ' ');
		if (template.Needs == "action")
			foreach (var (key, value) in ScanValues(device, action, name)) text = text.Replace("{{" + key + "}}", value);
		text = text.Replace("{{name}}", name).Replace("{{title}}", title);
		Directory.CreateDirectory(Path.GetDirectoryName(full)!);
		using (var stream = new FileStream(full, FileMode.CreateNew, FileAccess.Write))
			stream.Write(new UTF8Encoding(false).GetBytes(text));
		log.LogInformation("Procedure {Procedure} created from the template {Template}", name, templateId);
		return new() { ["procedure"] = name, ["file"] = relative, ["path"] = full, ["template"] = templateId };
	}

	private static readonly HashSet<string> ScanOwn = ["lab", "values", "dwell_s", "record", "value", "before", "i", "event"];

	/// <summary>The placeholders of the parameter scan for one action of a running device.</summary>
	private Dictionary<string, string> ScanValues(string? device, string? action, string name)
	{
		if (string.IsNullOrWhiteSpace(device) || string.IsNullOrWhiteSpace(action)) throw new ArgumentException("A parameter scan needs a device and the action it steps (for example rf and set_frequency)");
		var entry = registry.Get(device) ?? throw new ArgumentException($"There is no device '{device}'");
		if (entry.Schema is not Dictionary<string, object?> schema) throw new ArgumentException($"The device '{device}' has not started yet, so its actions are not known: start it first");
		var actions = (schema.GetValueOrDefault("actions") as List<object?> ?? []).OfType<Dictionary<string, object?>>().ToList();
		var found = actions.FirstOrDefault(a => a.GetValueOrDefault("name") as string == action)
			?? throw new ArgumentException($"The device '{device}' has no action '{action}' (actions: {string.Join(", ", actions.Select(a => a.GetValueOrDefault("name")))})");
		var parameters = (found.GetValueOrDefault("params") as List<object?> ?? []).OfType<Dictionary<string, object?>>().ToList();
		var scanned = parameters.LastOrDefault(p => p.GetValueOrDefault("type") is "float" or "int")
			?? throw new ArgumentException($"The action {device}.{action} has no number parameter to step through");
		var scannedName = (string)scanned["name"]!;
		var others = parameters.Where(p => p != scanned).ToList();
		var clash = others.Select(p => (string)p["name"]!).FirstOrDefault(ScanOwn.Contains);
		if (clash is not null) throw new ArgumentException($"The action {device}.{action} has a parameter '{clash}', a name the scan uses itself: write this procedure from the blank template");

		var extraParams = new StringBuilder();
		var extraDocs = new StringBuilder();
		// an action of one channel is called on the channel (lab.rf.channels[channel].set_frequency(value), lab.osc.generator[channel] for a
		// mounted profile's list): the channel is a parameter of the procedure, by its name (the first channel of the list the action
		// addresses) where the device has names
		var byChannel = ChannelAddress.OfChannel(found) && parameters[0] != scanned;
		// an action of a part (generator.set_frequency) belongs to its mount: it addresses generator.channels and is called there
		var dot = action!.IndexOf('.');
		var mount = dot < 0 ? null : action[..dot];
		var own = dot < 0 ? action : action[(dot + 1)..];
		var accessor = mount ?? "channels";
		if (byChannel)
		{
			var lists = entry.State is null ? [] : ChannelAddress.Lists(entry.State);
			var listOf = ChannelAddress.ListOf(action);
			var first = lists.GetValueOrDefault(listOf) is [var firstName, ..] && firstName.Length > 0 ? firstName : null;
			extraParams.Append(first is null ? ", channel: int = 0" : $", channel: str = {PythonLiteral(first)}");
			extraDocs.Append($"\n        channel: the channel of {device} to step (its name)");
			others = others.Skip(1).ToList();
		}
		foreach (var p in others)
		{
			var pName = (string)p["name"]!;
			var (annotation, fallback) = (p.GetValueOrDefault("type") as string) switch
			{
				"bool" => ("bool", "False"), "int" => ("int", "0"), "float" => ("float", "0.0"), "str" => ("str", "\"\""), _ => ("dict | list | None", "None"),
			};
			var given = p.GetValueOrDefault("default");
			extraParams.Append($", {pName}: {annotation} = {(given is null ? fallback : PythonLiteral(given))}");
			extraDocs.Append($"\n        {pName}: the {pName} of {action}");
		}
		var passed = byChannel ? parameters.Skip(1).ToList() : parameters;
		var callArgs = string.Join(", ", passed.Select(p => p == scanned ? "value" : (string)p["name"]!));
		var target = byChannel ? $"lab.{device}.{accessor}[channel]" : mount is null ? $"lab.{device}" : $"lab.{device}.{mount}";
		var (read, unit) = ReadBack(entry.State, schema, own, scannedName, byChannel, mount);
		var readFrom = byChannel ? target : $"lab.{device}";
		return new()
		{
			["device"] = device!, ["action"] = own, ["value_type"] = (string)scanned["type"]!, ["value_name"] = scannedName,
			["value_unit"] = unit is null ? "" : $" in {unit}", ["extra_params"] = extraParams.ToString(), ["extra_docs"] = extraDocs.ToString(),
			["call_args"] = callArgs, ["restore_args"] = string.Join(", ", passed.Select(p => p == scanned ? "before" : (string)p["name"]!)), ["target"] = target,
			["read_before"] = read is null
				? $"None  # TODO: read the current value from {readFrom}.state, so that it is put back at the end"
				: $"{readFrom}.state{read}",
		};
	}

	/// <summary>Where the state keeps what <c>set_x</c> sets (x, else target_x; at the top, under a mounted profile, or in the channel's entry when the action
	/// takes a channel), as a Python index expression, and its unit.</summary>
	private static (string? Read, string? Unit) ReadBack(Dictionary<string, object?>? state, Dictionary<string, object?> schema, string action, string parameter, bool byChannel, string? mount)
	{
		if (state is null) return (null, null);
		var field = action.StartsWith("set_", StringComparison.Ordinal) ? action[4..] : parameter;
		var units = (schema.GetValueOrDefault("units") as Dictionary<string, object?>) ?? [];
		var places = new List<(string Python, string UnitPath, Dictionary<string, object?> Map)>();
		if (mount is not null) { if (state.GetValueOrDefault(mount) is Dictionary<string, object?> part) places.Add(($"[\"{mount}\"]", mount + ".", part)); } // an action of a part: only its state
		else
		{
			places.Add(("", "", state));
			places.AddRange(state.Where(kv => kv.Value is Dictionary<string, object?>).Select(kv => ($"[\"{kv.Key}\"]", kv.Key + ".", (Dictionary<string, object?>)kv.Value!)));
		}
		foreach (var name in new[] { field, "target_" + field, parameter })
			foreach (var (python, unitPath, map) in places)
			{
				if (byChannel && map.GetValueOrDefault("channels") is List<object?> { Count: > 0 } channels && channels[0] is Dictionary<string, object?> first && first.ContainsKey(name))
					return ($"[\"{name}\"]", units.GetValueOrDefault($"{unitPath}channels.*.{name}") as string); // of the channel's own state
				if (!byChannel && map.ContainsKey(name) && map[name] is not (Dictionary<string, object?> or List<object?>))
					return ($"{python}[\"{name}\"]", units.GetValueOrDefault(unitPath + name) as string);
			}
		return (null, null);
	}

	private static string PythonLiteral(object value) => value switch
	{
		bool b => b ? "True" : "False",
		string text => JsonSerializer.Serialize(text),
		double d => d.ToString("R", System.Globalization.CultureInfo.InvariantCulture) is var r && !r.Contains('.') && !r.Contains('E') ? r + ".0" : d.ToString("R", System.Globalization.CultureInfo.InvariantCulture),
		float f => ((double)f).ToString("R", System.Globalization.CultureInfo.InvariantCulture),
		IFormattable n => n.ToString(null, System.Globalization.CultureInfo.InvariantCulture),
		_ => JsonSerializer.Serialize(value).Replace("null", "None").Replace("true", "True").Replace("false", "False"),
	};

	private static string ClassName(string id) => string.Concat(id.Split('_').Select(w => char.ToUpper(w[0]) + w[1..]));
}
