using System.Text.Json;
using System.Text.RegularExpressions;

namespace LabOrchestra.Server;

/// <summary>One entry of devices.json. <c>File</c> is relative to the workspace folder.</summary>
/// <summary>A device that an installed Python package offers (entry point group <c>laborchestra.devices</c>) names its <c>Package</c> (a pip requirement such as "laborchestra-elliptec==1.2", or a folder or wheel) and its <c>Entry</c> (the name of the entry point; optional when the package offers one device). A Python device names its <c>File</c>; a C# device names its <c>Driver</c> (a class with [Driver] in the server or in a plugin). With <c>auto_restart</c> a Python device starts again by itself when its file changes (off by default: a restart may touch hardware).</summary>
public sealed record DeviceConfig(string? File = null, string? Python = null, Dictionary<string, JsonElement>? Config = null, string? Description = null, string? Driver = null,
	[property: System.Text.Json.Serialization.JsonPropertyName("auto_restart")] bool? AutoRestart = null, bool? Remote = null,
	string? Package = null, string? Entry = null);

/// <summary>devices.json. <c>Version</c> is the format: a file without one is version 1; a file of a newer version than this server knows is
/// refused (an older server must not rewrite what it does not understand). When the format changes, files are migrated here, with a backup.</summary>
public sealed record DevicesFile(int? Version, Dictionary<string, DeviceConfig>? Devices)
{
	public const int Current = 1;
}

/// <summary>The folder with devices.json and the user's own devices, procedures and views. devices.json is watched:
/// when it changes and is valid, <see cref="Changed"/> fires; a broken file is reported and the old setup stays.</summary>
public sealed partial class Workspace : IDisposable
{
	private static readonly JsonSerializerOptions JsonOptions = new(JsonSerializerDefaults.Web) { ReadCommentHandling = JsonCommentHandling.Skip };

	private static readonly JsonSerializerOptions WriteOptions = new(JsonSerializerDefaults.Web)
	{
		WriteIndented = true,
		IndentCharacter = '\t',
		IndentSize = 1,
		DefaultIgnoreCondition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull,
	};

	private readonly object _editGate = new();
	private FileSystemWatcher? _watcher;
	private Timer? _debounce;
	private ILogger? _log;

	public string Path { get; }

	/// <summary>The prefix of a "file" that is a Python driver shipped with LabOrchestra (<c>shipped:elliptec</c>): no file in the workspace, so a LabOrchestra update fixes it.</summary>
	public const string ShippedPrefix = "shipped:";

	/// <summary>False for a file or folder whose name starts with a dot: <c>._name</c> files that macOS writes next to a file on a foreign disk or into a zip (its
	/// extended attributes), <c>.DS_Store</c>, editors' files. They are never plugins, drivers, views, procedures or widgets.</summary>
	public static bool IsVisible(string path) => !System.IO.Path.GetFileName(path.TrimEnd('/', '\\')).StartsWith('.');

	/// <summary>The full path of a device's Python file: relative to the workspace, or a shipped driver in <c>python-drivers/</c> next to the server.</summary>
	public static string ResolveFile(string workspaceFolder, string file) =>
		file.StartsWith(ShippedPrefix, StringComparison.Ordinal)
			? System.IO.Path.Combine(AppContext.BaseDirectory, "python-drivers", System.IO.Path.GetFileName(CurrentName(file)[ShippedPrefix.Length..]) + ".py")
			: System.IO.Path.GetFullPath(file, workspaceFolder);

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

	/// <summary>A "file" or "driver" with its current name: <c>shipped:elliptec</c> is <c>shipped:thorlabs_elliptec</c>, <c>gentl</c> is <c>genicam_camera</c>; anything else as it is.</summary>
	public static string CurrentName(string name) =>
		name.StartsWith(ShippedPrefix, StringComparison.Ordinal) && RenamedShipped.TryGetValue(name[ShippedPrefix.Length..], out var file) ? ShippedPrefix + file
		: RenamedDrivers.GetValueOrDefault(name, name);

	/// <summary>The entry with the current names of a renamed driver: an old devices.json keeps working, and the next save writes the new name.</summary>
	private static DeviceConfig WithCurrentNames(DeviceConfig device) => device with
	{
		File = device.File is { } file ? CurrentName(file) : null,
		Driver = device.Driver is { } driver ? CurrentName(driver) : null,
	};
	public IReadOnlyDictionary<string, DeviceConfig> Devices { get; private set; }
	public event Action? Changed;
	/// <summary>The device list was changed through <see cref="Update"/> (the UI, a script), not by editing the file: nothing needs reloading, but those who care (the widgets of packages) can look again.</summary>
	public event Action? Edited;
	public bool HasDevicesFile => File.Exists(System.IO.Path.Combine(Path, "devices.json"));

	private Workspace(string path, Dictionary<string, DeviceConfig> devices)
	{
		Path = path;
		Devices = devices;
	}

	[GeneratedRegex("^[a-z][a-z0-9]*(_[a-z0-9]+)*$")]
	private static partial Regex SnakeCase();

	public static Workspace Load(string path) => new(path, Parse(path));

	private static Dictionary<string, DeviceConfig> Parse(string path)
	{
		var file = System.IO.Path.Combine(path, "devices.json");
		var devices = new Dictionary<string, DeviceConfig>();
		if (!File.Exists(file)) return devices;
		DevicesFile? parsed;
		try
		{
			parsed = JsonSerializer.Deserialize<DevicesFile>(File.ReadAllText(file), JsonOptions);
		}
		catch (JsonException e)
		{
			throw new InvalidOperationException($"{file} is not valid: {e.Message}");
		}
		if (parsed?.Version > DevicesFile.Current)
			throw new InvalidOperationException($"{file} has the format version {parsed.Version}, but this LabOrchestra understands up to {DevicesFile.Current}: update LabOrchestra (the file is left untouched)");
		foreach (var (id, device) in parsed?.Devices ?? [])
		{
			if (!SnakeCase().IsMatch(id))
				throw new InvalidOperationException($"{file}: device id '{id}' must be snake_case (lowercase letters, digits, underscores)");
			var kinds = (string.IsNullOrWhiteSpace(device.File) ? 0 : 1) + (string.IsNullOrWhiteSpace(device.Driver) ? 0 : 1) + (device.Remote == true ? 1 : 0) + (string.IsNullOrWhiteSpace(device.Package) ? 0 : 1);
			if (kinds != 1)
				throw new InvalidOperationException($"{file}: device '{id}' needs exactly one of \"file\" (Python), \"package\" (an installed Python package), \"driver\" (C#) or \"remote\": true (a worker on another machine)");
			devices[id] = WithCurrentNames(device);
		}
		return devices;
	}

	/// <summary>Changes the device list and writes devices.json (the change is applied at once, the file watcher then finds nothing new).</summary>
	public void Update(Action<Dictionary<string, DeviceConfig>> change)
	{
		lock (_editGate)
		{
			var next = new Dictionary<string, DeviceConfig>(Devices);
			change(next);
			foreach (var id in next.Keys.ToList()) next[id] = WithCurrentNames(next[id]);
			var file = System.IO.Path.Combine(Path, "devices.json");
			Directory.CreateDirectory(Path);
			var temporary = file + ".tmp";
			File.WriteAllText(temporary, JsonSerializer.Serialize(new DevicesFile(DevicesFile.Current, next), WriteOptions) + "\n");
			File.Move(temporary, file, overwrite: true); // like an editor: write elsewhere, then rename
			Devices = next;
		}
		Edited?.Invoke();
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
			if (JsonSerializer.Serialize(next) == JsonSerializer.Serialize(Devices)) return;
			WarnAboutIds(next.Keys.Except(Devices.Keys));
			Devices = next;
			_log?.LogInformation("devices.json changed: {Count} device(s)", next.Count);
			Changed?.Invoke();
		}
		catch (Exception e) when (e is InvalidOperationException or IOException)
		{
			_log?.LogError("devices.json was not loaded, the running devices stay as they are: {Message}", e.Message);
		}
	}

	public void Dispose()
	{
		_watcher?.Dispose();
		_debounce?.Dispose();
	}
}
