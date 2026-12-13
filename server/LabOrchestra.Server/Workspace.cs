using System.Text.Json;
using System.Text.Json.Serialization;
using System.Text.RegularExpressions;

namespace LabOrchestra.Server;

/// <summary>One entry of devices.json. What runs the device is exactly one of: <c>File</c> (a Python file, relative to the workspace folder),
/// <c>Driver</c> (a C# driver, a class with [Driver] in the server or a plugin, or a Python driver that ships with LabOrchestra: one name for both,
/// so that a driver can move between the languages without labs editing their entry), <c>Package</c> (an installed Python package, entry point group
/// <c>laborchestra.devices</c>: a pip requirement such as "laborchestra-elliptec==1.2", or a folder or wheel; <c>Entry</c> names its device) or
/// <c>Remote</c> (a worker on another machine). With <c>auto_restart</c> a Python device starts again by itself when its file changes (off by default:
/// a restart may touch hardware). The order of the properties is the order in the file: what runs it, then how.</summary>
public sealed record DeviceConfig(
	[property: JsonPropertyOrder(0)] string? File = null,
	[property: JsonPropertyOrder(5)] string? Python = null,
	[property: JsonPropertyOrder(8)] Dictionary<string, JsonElement>? Config = null,
	[property: JsonPropertyOrder(6)] string? Description = null,
	[property: JsonPropertyOrder(1)] string? Driver = null,
	[property: JsonPropertyName("auto_restart"), JsonPropertyOrder(7)] bool? AutoRestart = null,
	[property: JsonPropertyOrder(3)] bool? Remote = null,
	[property: JsonPropertyOrder(2)] string? Package = null,
	[property: JsonPropertyOrder(4)] string? Entry = null);

/// <summary>devices.json. <c>Version</c> is the format: a file without one is version 1; a file of a newer version than this server knows is
/// refused (an older server must not rewrite what it does not understand). There is no other version yet, so nothing is migrated.</summary>
public sealed record DevicesFile(int? Version, Dictionary<string, DeviceConfig>? Devices)
{
	public const int Current = 1;
}

/// <summary>The folder with devices.json and the user's own devices, procedures and views. devices.json is watched:
/// when it changes and is valid, <see cref="Changed"/> fires; a broken file is reported (<see cref="Problem"/>), the old setup stays, and the
/// file is never overwritten until it loads again.</summary>
public sealed partial class Workspace : IDisposable
{
	private static readonly JsonSerializerOptions WriteOptions = new()
	{
		WriteIndented = true,
		IndentCharacter = '\t',
		IndentSize = 1,
		PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
		DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
		Encoder = StrictJson.Encoder,
	};

	/// <summary>The keys of devices.json and of one of its entries; anything else is refused (names are case-sensitive): a key the server does not
	/// know would be dropped by the next save from the dashboard.</summary>
	public static readonly string[] FileKeys = ["version", "devices"];
	public static readonly string[] EntryKeys = ["file", "driver", "package", "remote", "entry", "python", "description", "auto_restart", "config"];

	private const string CommentHint = "write a note into the \"description\" of the device instead";

	private readonly object _editGate = new();
	private FileSystemWatcher? _watcher;
	private Timer? _debounce;
	private ILogger? _log;

	public string Path { get; }

	/// <summary>Why devices.json could not be loaded (null while it is fine). The devices of the last good file stay, or none at the start.</summary>
	public string? Problem { get; private set; }
	/// <summary>Fires when <see cref="Problem"/> changes.</summary>
	public event Action? ProblemChanged;

	/// <summary>The prefix of a "file" that was a Python driver shipped with LabOrchestra (<c>shipped:elliptec</c>) before 2026-12-13: such a driver is
	/// named by "driver" now. The old form is read as "driver" (and written so by the next save); hub methods that take a file still take it.</summary>
	public const string ShippedPrefix = "shipped:";

	/// <summary>The Python drivers that ship with LabOrchestra (<c>drivers/</c> of the repository), used in place: a LabOrchestra update fixes them.</summary>
	public static string ShippedFolder => System.IO.Path.Combine(AppContext.BaseDirectory, "python-drivers");

	/// <summary>False for a file or folder whose name starts with a dot: <c>._name</c> files that macOS writes next to a file on a foreign disk or into a zip (its
	/// extended attributes), <c>.DS_Store</c>, editors' files. They are never plugins, drivers, views, procedures or widgets.</summary>
	public static bool IsVisible(string path) => !System.IO.Path.GetFileName(path.TrimEnd('/', '\\')).StartsWith('.');

	/// <summary>The full path of a Python file: relative to the workspace, or a shipped driver (<c>shipped:name</c>).</summary>
	public static string ResolveFile(string workspaceFolder, string file) =>
		file.StartsWith(ShippedPrefix, StringComparison.Ordinal)
			? System.IO.Path.Combine(ShippedFolder, System.IO.Path.GetFileName(CurrentName(file[ShippedPrefix.Length..])) + ".py")
			: System.IO.Path.GetFullPath(file, workspaceFolder);

	/// <summary>The file of the shipped Python driver of this name (an old name too), or null when there is none.</summary>
	public static string? ShippedPythonFile(string name)
	{
		if (string.IsNullOrWhiteSpace(name) || name.IndexOfAny(['/', '\\', '.']) >= 0) return null;
		var file = System.IO.Path.Combine(ShippedFolder, CurrentName(name) + ".py");
		return File.Exists(file) ? file : null;
	}

	/// <summary>The Python file a device runs: its "file", or the shipped Python driver its "driver" names; null for a C# driver, a package or a remote
	/// worker. (Whether a name is also a C# driver, which is an error, is for those who know the C# drivers to check.)</summary>
	public string? PythonFile(DeviceConfig device) =>
		device.File is { } file ? ResolveFile(Path, file) : device.Driver is { } driver ? ShippedPythonFile(driver) : null;

	/// <summary>Whether the device's "driver" is a shipped Python driver (it runs in a worker like a file of the workspace).</summary>
	public static bool IsShippedPython(DeviceConfig device) => device.File is null && device.Driver is { } driver && ShippedPythonFile(driver) is not null;

	/// <summary>Shipped Python drivers by their names before 2026-12-12 (maker and product line in every name since): devices.json may still use them.</summary>
	public static readonly IReadOnlyDictionary<string, string> RenamedShipped = new Dictionary<string, string>
	{
		["elliptec"] = "thorlabs_elliptec",
		["thorlabs_polarimeter"] = "thorlabs_pax",
		["smaract"] = "smaract_mcs2",
		["rs_sma100b"] = "rohde_schwarz_sma100b",
		["pfeiffer_pressure"] = "pfeiffer_tpg",
	};

	/// <summary>C# drivers by their names before 2026-12-12.</summary>
	public static readonly IReadOnlyDictionary<string, string> RenamedDrivers = new Dictionary<string, string> { ["gentl"] = "genicam_camera" };

	/// <summary>Options of shipped drivers by their names before 2026-12-13 (a time is <c>_s</c> since): driver ("*" = every shipped Python driver),
	/// old name, new name, and the factor the value is multiplied by.</summary>
	public static readonly IReadOnlyList<(string Driver, string Old, string New, double Factor)> RenamedOptions =
	[
		("*", "poll_seconds", "poll_s", 1),
		("mad_city_labs_nanodrive", "settle_seconds", "settle_s", 1),
		("ekspla", "timeout_ms", "timeout_s", 0.001),
		("nkt_koheras", "settle_timeout", "settle_timeout_s", 1),
		("demo_counter", "tick_seconds", "tick_s", 1),
	];

	/// <summary>A driver's current name: <c>elliptec</c> is <c>thorlabs_elliptec</c>, <c>gentl</c> is <c>genicam_camera</c>; anything else as it is.</summary>
	public static string CurrentName(string name) => RenamedShipped.TryGetValue(name, out var shipped) ? shipped : RenamedDrivers.GetValueOrDefault(name, name);

	/// <summary>The entry in its current form: a shipped Python driver named by "driver" (not <c>"file": "shipped:x"</c>), current driver names, current
	/// option names of shipped drivers. An old devices.json keeps working, and the next save writes the new form.</summary>
	public static DeviceConfig WithCurrentNames(DeviceConfig device)
	{
		if (device.File is { } file && file.StartsWith(ShippedPrefix, StringComparison.Ordinal)) device = device with { File = null, Driver = file[ShippedPrefix.Length..] };
		if (device.Driver is { } driver) device = device with { Driver = CurrentName(driver) };
		if (device.Driver is not { } name || device.Config is not { } config) return device;
		var shipped = ShippedPythonFile(name) is not null;
		Dictionary<string, JsonElement>? renamed = null;
		foreach (var (owner, old, current, factor) in RenamedOptions)
		{
			var options = renamed ?? config;
			if (!(owner == name || (owner == "*" && shipped)) || !options.TryGetValue(old, out var value) || options.ContainsKey(current)) continue;
			renamed ??= new Dictionary<string, JsonElement>(config);
			renamed.Remove(old);
			renamed[current] = factor != 1 && value.ValueKind == JsonValueKind.Number ? JsonSerializer.SerializeToElement(value.GetDouble() * factor) : value;
		}
		return renamed is null ? device : device with { Config = renamed };
	}

	public IReadOnlyDictionary<string, DeviceConfig> Devices { get; private set; }
	public event Action? Changed;
	/// <summary>The device list was changed through <see cref="Update"/> (the UI, a script), not by editing the file: nothing needs reloading, but those who care (the widgets of packages) can look again.</summary>
	public event Action? Edited;
	public bool HasDevicesFile => File.Exists(System.IO.Path.Combine(Path, "devices.json"));

	private Workspace(string path, Dictionary<string, DeviceConfig> devices, string? problem)
	{
		Path = path;
		Devices = devices;
		Problem = problem;
	}

	[GeneratedRegex("^[a-z][a-z0-9]*(_[a-z0-9]+)*$")]
	private static partial Regex SnakeCase();

	/// <summary>The workspace with the devices of its devices.json. A file that does not load leaves the workspace without devices and says why in
	/// <see cref="Problem"/>: the server starts anyway, so that the dashboard can say what is wrong (the file is left untouched).</summary>
	public static Workspace Load(string path)
	{
		try { return new(path, Parse(path), null); }
		catch (Exception e) when (e is InvalidOperationException or IOException or UnauthorizedAccessException) { return new(path, [], e.Message); }
	}

	private static Dictionary<string, DeviceConfig> Parse(string path)
	{
		var file = System.IO.Path.Combine(path, "devices.json");
		return File.Exists(file) ? Parse(File.ReadAllText(file), "devices.json") : [];
	}

	/// <summary>The devices of the text of a devices.json; throws with a message for the user when it is not valid.</summary>
	public static Dictionary<string, DeviceConfig> Parse(string text, string file)
	{
		using var document = StrictJson.ParseDocument(text, file, CommentHint);
		var root = document.RootElement;
		if (root.ValueKind != JsonValueKind.Object) throw new InvalidOperationException($"{file} is not valid: it is a JSON object with \"version\" and \"devices\"");
		UnknownKeys(root, FileKeys, file);
		var version = 1;
		if (root.TryGetProperty("version", out var v) && !(v.ValueKind == JsonValueKind.Number && v.TryGetInt32(out version)))
			throw new InvalidOperationException($"{file}: \"version\" is a whole number (1), not {v.GetRawText()}");
		if (version > DevicesFile.Current)
			throw new InvalidOperationException($"{file} has the format version {version}, but this LabOrchestra understands up to {DevicesFile.Current}: update LabOrchestra (the file is left untouched)");
		var devices = new Dictionary<string, DeviceConfig>();
		if (!root.TryGetProperty("devices", out var list) || list.ValueKind == JsonValueKind.Null) return devices;
		if (list.ValueKind != JsonValueKind.Object) throw new InvalidOperationException($"{file}: \"devices\" is an object with an entry per device id");
		foreach (var property in list.EnumerateObject())
		{
			var id = property.Name;
			if (!SnakeCase().IsMatch(id))
				throw new InvalidOperationException($"{file}: device id '{id}' must be snake_case (lowercase letters, digits, underscores)");
			var device = WithCurrentNames(Entry(property.Value, $"{file}: device '{id}'"));
			var kinds = (string.IsNullOrWhiteSpace(device.File) ? 0 : 1) + (string.IsNullOrWhiteSpace(device.Driver) ? 0 : 1) + (device.Remote == true ? 1 : 0) + (string.IsNullOrWhiteSpace(device.Package) ? 0 : 1);
			if (kinds != 1)
				throw new InvalidOperationException($"{file}: device '{id}' needs exactly one of \"file\" (a Python file of the workspace), \"driver\" (a C# driver or a Python driver that ships with LabOrchestra), \"package\" (an installed Python package) or \"remote\": true (a worker on another machine)");
			devices[id] = device;
		}
		return devices;
	}

	/// <summary>Refuses keys that are not among <paramref name="allowed"/>, naming the one that is close (another case) and all allowed ones.</summary>
	private static void UnknownKeys(JsonElement element, string[] allowed, string where)
	{
		foreach (var property in element.EnumerateObject())
		{
			if (allowed.Contains(property.Name, StringComparer.Ordinal)) continue;
			var close = allowed.FirstOrDefault(a => a.Replace("_", "").Equals(property.Name.Replace("_", "").Replace("-", ""), StringComparison.OrdinalIgnoreCase));
			throw new InvalidOperationException($"{where} has the key \"{property.Name}\", which devices.json does not know{(close is null ? "" : $" (did you mean \"{close}\"? Names are case-sensitive)")}: the keys are {string.Join(", ", allowed)}");
		}
	}

	/// <summary>One entry of devices.json, checked key by key.</summary>
	private static DeviceConfig Entry(JsonElement entry, string where)
	{
		if (entry.ValueKind != JsonValueKind.Object) throw new InvalidOperationException($"{where} is not an object such as {{\"driver\": \"...\", \"config\": {{...}}}}");
		UnknownKeys(entry, EntryKeys, where);
		string? Text(string key, bool numberToo = false)
		{
			if (!entry.TryGetProperty(key, out var value) || value.ValueKind == JsonValueKind.Null) return null;
			if (value.ValueKind == JsonValueKind.String) return value.GetString();
			if (numberToo && value.ValueKind == JsonValueKind.Number) return value.GetRawText(); // "python": 3.12 means "3.12" (the text as written: 3.10 stays 3.10)
			throw new InvalidOperationException($"{where}: \"{key}\" is text (in quotes), not {value.GetRawText()}");
		}
		bool? Flag(string key)
		{
			if (!entry.TryGetProperty(key, out var value) || value.ValueKind == JsonValueKind.Null) return null;
			return value.ValueKind switch
			{
				JsonValueKind.True => true,
				JsonValueKind.False => false,
				_ => throw new InvalidOperationException($"{where}: \"{key}\" is true or false, not {value.GetRawText()}"),
			};
		}
		Dictionary<string, JsonElement>? config = null;
		if (entry.TryGetProperty("config", out var options) && options.ValueKind != JsonValueKind.Null)
		{
			if (options.ValueKind != JsonValueKind.Object) throw new InvalidOperationException($"{where}: \"config\" is an object of options, not {options.GetRawText()}");
			config = options.EnumerateObject().ToDictionary(o => o.Name, o => o.Value.Clone());
		}
		return new DeviceConfig(File: Text("file"), Python: Text("python", numberToo: true), Config: config, Description: Text("description"), Driver: Text("driver"),
			AutoRestart: Flag("auto_restart"), Remote: Flag("remote"), Package: Text("package"), Entry: Text("entry"));
	}

	/// <summary>Changes the device list and writes devices.json (the change is applied at once, the file watcher then finds nothing new). The change
	/// is made to the file as it is on disk (a hand edit the watcher has not taken yet is kept); a file that does not load is never overwritten:
	/// this throws with its problem.</summary>
	public void Update(Action<Dictionary<string, DeviceConfig>> change)
	{
		lock (_editGate)
		{
			Dictionary<string, DeviceConfig> current;
			try { current = Parse(Path); }
			catch (Exception e) when (e is InvalidOperationException or IOException)
			{
				throw new InvalidOperationException($"devices.json was not changed, since it does not load: {e.Message}. Fix the file by hand first (it is left untouched)");
			}
			var next = new Dictionary<string, DeviceConfig>(current);
			change(next);
			foreach (var id in next.Keys.ToList()) next[id] = WithCurrentNames(next[id]);
			var file = System.IO.Path.Combine(Path, "devices.json");
			Directory.CreateDirectory(Path);
			var temporary = file + ".tmp";
			File.WriteAllText(temporary, JsonSerializer.Serialize(new DevicesFile(DevicesFile.Current, next), WriteOptions) + "\n");
			File.Move(temporary, file, overwrite: true); // like an editor: write elsewhere, then rename
			Devices = next;
			SetProblem(null);
		}
		Edited?.Invoke();
	}

	private void SetProblem(string? problem)
	{
		if (problem == Problem) return;
		Problem = problem;
		ProblemChanged?.Invoke();
	}

	public void Watch(ILogger log)
	{
		_log = log;
		Directory.CreateDirectory(Path);
		_watcher = new FileSystemWatcher(Path, "devices.json")
		{
			NotifyFilter = NotifyFilters.LastWrite | NotifyFilters.FileName | NotifyFilters.Size | NotifyFilters.CreationTime,
			EnableRaisingEvents = true,
		};
		FileSystemEventHandler onChange = (_, _) => _debounce = new Timer(_ => Reload(), null, 300, Timeout.Infinite);
		_watcher.Changed += onChange;
		_watcher.Created += onChange;
		_watcher.Deleted += onChange;
		_watcher.Renamed += (s, e) => onChange(s, e); // editors save by writing a temporary file and renaming it
		WarnAboutIds(Devices.Keys);
		if (Problem is not null) _log.LogError("devices.json was not loaded, so no device runs until it is fixed (the file is left untouched): {Message}", Problem);
	}

	/// <summary>A device whose id scripts cannot write as <c>lab.x</c> (from before such ids were refused, or written by hand) still runs; the log says to
	/// rename it.</summary>
	private void WarnAboutIds(IEnumerable<string> ids)
	{
		foreach (var id in ids)
			if (Supervision.Stubs.ReservedId(id) is { } why)
				_log?.LogWarning("Device {Device} should be renamed in devices.json: {Why}", id, why);
	}

	private void Reload()
	{
		try
		{
			var next = Parse(Path);
			SetProblem(null);
			if (JsonSerializer.Serialize(next) == JsonSerializer.Serialize(Devices)) return;
			WarnAboutIds(next.Keys.Except(Devices.Keys));
			Devices = next;
			_log?.LogInformation("devices.json changed: {Count} device(s)", next.Count);
			Changed?.Invoke();
		}
		catch (Exception e) when (e is InvalidOperationException or IOException)
		{
			if (e.Message != Problem) _log?.LogError("devices.json was not loaded, the running devices stay as they are (the file is left untouched): {Message}", e.Message);
			SetProblem(e.Message);
		}
	}

	public void Dispose()
	{
		_watcher?.Dispose();
		_debounce?.Dispose();
	}
}
