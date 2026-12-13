using System.Text.Json;
using System.Text.Json.Nodes;

namespace LabOrchestra.Server;

/// <summary>The server's saved settings: <c>config.json</c>, a flat JSON object with the same names as the command-line options
/// (<c>workspace</c>, <c>recordings_dir</c>, <c>data_dir</c>, <c>urls</c>, ...). It lies outside the versions of LabOrchestra, so that updates and
/// autostart keep the settings. Environment variables (LABORCHESTRA_*) and command-line options win over it. A release reads it from its fixed
/// place; a source checkout only when it is named (<c>config_file</c>), so that development and tests never pick up a user's settings.
/// Programs rewrite the file (the tray app, the dashboard), so it is plain JSON: no comments, which would be lost. Values keep their JSON types
/// (<c>"network": true</c>); text such as <c>"true"</c> is read as well.</summary>
public static class ServerConfigFile
{
	public const int CurrentVersion = 1;
	private static readonly string[] Paths = ["workspace", "recordings_dir", "data_dir"];

	/// <summary>Every setting the server and the tray app read (docs/gen/generate.py checks this list against the code and against
	/// docs/gen/server-settings.json). Another name in config.json is reported once, as a warning: likely a typing mistake. No setting is named
	/// <c>url</c>, <c>token</c> or <c>config</c>: <c>LABORCHESTRA_URL</c>, <c>_TOKEN</c> and <c>_CONFIG</c> belong to clients and workers, whose
	/// environment the server's own variables would otherwise meet.</summary>
	public static readonly string[] Known =
	[
		"version", "workspace", "recordings_dir", "recording_numbering", "data_dir", "urls", "network", "network_names", "network_port", "passphrase",
		"allowed_origins", "python", "uv", "uv_python_downloads", "update_check", "update_channel", "update_url", "abort_grace_s", "history_interval_s",
		"event_log_max_mb", "history_days", "recording_float_interval_s", "plugin_dirs", "plugin_reload", "esbuild", "editor", "workspace_files",
		"claude_check_hook", "client_dir", "laborchestra_package",
	];

	/// <summary>The kebab-case spelling of every setting on the command line (<c>--recordings-dir</c> next to <c>--recordings_dir</c>), and of
	/// <c>--config-file</c>.</summary>
	public static readonly IDictionary<string, string> SwitchMappings = Known.Append("config_file").Where(n => n.Contains('_'))
		.ToDictionary(n => "--" + n.Replace('_', '-'), n => n);

	/// <summary>Where the file is: next to the default data folder, also when data_dir moves the data elsewhere.</summary>
	public static string DefaultPath => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "LabOrchestra", "config.json");

	/// <summary>The part of a folder pattern before its first placeholder: the folder that exists whatever the placeholders stand for.</summary>
	public static string FixedPart(string pattern)
	{
		var at = pattern.IndexOf('{');
		if (at < 0) return pattern;
		var cut = pattern.LastIndexOfAny(['/', '\\'], at);
		return cut <= 0 ? pattern[..(cut + 1)] : pattern[..cut] is var head && head.EndsWith(':') ? pattern[..(cut + 1)] : pattern[..cut];
	}

	/// <summary>Changes settings in the file, keeping everything else in it. A value is written with its JSON type: a bool as true/false, a number as a
	/// number, text as text; null removes the setting. A file that cannot be read is not overwritten: this throws with its problem.</summary>
	public static void Update(string file, IReadOnlyDictionary<string, object?> settings)
	{
		var json = File.Exists(file)
			? StrictJson.Parse(File.ReadAllText(file), file) as JsonObject ?? throw new InvalidOperationException($"{file} is not valid: it must be an object of settings")
			: new JsonObject();
		json["version"] = CurrentVersion;
		foreach (var (name, value) in settings)
			if (value is null) json.Remove(name);
			else json[name] = value switch
			{
				bool b => JsonValue.Create(b),
				int i => JsonValue.Create(i),
				long l => JsonValue.Create(l),
				double d => JsonValue.Create(d),
				string s => JsonValue.Create(s),
				_ => throw new ArgumentException($"A setting is true/false, a number or text, not {value.GetType().Name}"),
			};
		// written by hand, not through the serializer: the tray app is trimmed
		using var stream = new MemoryStream();
		using (var writer = new Utf8JsonWriter(stream, new JsonWriterOptions { Indented = true, IndentCharacter = '\t', IndentSize = 1, Encoder = StrictJson.Encoder })) json.WriteTo(writer);
		Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(file))!);
		var temporary = file + ".tmp";
		File.WriteAllText(temporary, System.Text.Encoding.UTF8.GetString(stream.ToArray()) + "\n");
		if (!OperatingSystem.IsWindows()) File.SetUnixFileMode(temporary, UnixFileMode.UserRead | UnixFileMode.UserWrite); // it may hold a passphrase
		File.Move(temporary, file, overwrite: true);
	}

	/// <summary>The settings in a file (empty if there is none), as text for the configuration (a JSON true is "true"). Relative folders in it are
	/// relative to the file's folder, not to wherever the server was started. Throws with a message for the user when the file cannot be used.
	/// Names that are no setting are added to <paramref name="unknown"/> (they are passed on all the same).</summary>
	public static Dictionary<string, string?> Read(string file, List<string>? unknown = null)
	{
		var settings = new Dictionary<string, string?>();
		if (!File.Exists(file)) return settings;
		using var document = StrictJson.ParseDocument(File.ReadAllText(file), file, "the settings take no notes (programs rewrite the file)");
		var root = document.RootElement;
		if (root.ValueKind != JsonValueKind.Object) throw new InvalidOperationException($"{file} is not valid: it must be an object of settings");
		foreach (var property in root.EnumerateObject())
		{
			if (property.Name == "version")
			{
				if (!property.Value.TryGetInt32(out var version) || version > CurrentVersion)
					throw new InvalidOperationException($"{file} has the format version {property.Value}, but this LabOrchestra understands up to {CurrentVersion}: update LabOrchestra (the file is left untouched)");
				continue;
			}
			if (!Known.Contains(property.Name, StringComparer.Ordinal)) unknown?.Add(property.Name);
			var value = property.Value.ValueKind switch
			{
				JsonValueKind.Object or JsonValueKind.Array => throw new InvalidOperationException($"{file} is not valid: '{property.Name}' must be a single value"),
				JsonValueKind.Null => null,
				JsonValueKind.String => property.Value.GetString(),
				_ => property.Value.GetRawText(), // true, false, a number as written
			};
			if (value is not null && Paths.Contains(property.Name)) value = Path.GetFullPath(value, Path.GetDirectoryName(Path.GetFullPath(file))!);
			if (value is not null) settings[property.Name] = value;
		}
		return settings;
	}
}
