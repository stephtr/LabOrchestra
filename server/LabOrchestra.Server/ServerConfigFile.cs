using System.Text.Json;
using System.Text.Json.Nodes;

namespace LabOrchestra.Server;

/// <summary>The server's saved settings: <c>config.json</c>, a flat JSON object with the same names as the command-line options
/// (<c>workspace</c>, <c>recordings_dir</c>, <c>data_dir</c>, <c>urls</c>, ...). It lies outside the versions of LabOrchestra, so that updates and
/// autostart keep the settings. Environment variables (LABORCHESTRA_*) and command-line options win over it. A release reads it from its fixed
/// place; a source checkout only when it is named (<c>config_file</c>), so that development and tests never pick up a user's settings.</summary>
public static class ServerConfigFile
{
	public const int CurrentVersion = 1;
	private static readonly string[] Paths = ["workspace", "recordings_dir", "data_dir"];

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

	/// <summary>Changes settings in the file, keeping everything else in it (comments are lost: the file is JSON that programs write).</summary>
	public static void Update(string file, IReadOnlyDictionary<string, string> settings)
	{
		var json = File.Exists(file) ? JsonNode.Parse(File.ReadAllText(file), documentOptions: new JsonDocumentOptions { CommentHandling = JsonCommentHandling.Skip, AllowTrailingCommas = true })!.AsObject() : new JsonObject();
		json["version"] = CurrentVersion;
		foreach (var (name, value) in settings) json[name] = JsonValue.Create(value);
		using var stream = new MemoryStream();
		using (var writer = new Utf8JsonWriter(stream, new JsonWriterOptions { Indented = true })) json.WriteTo(writer);
		Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(file))!);
		var temporary = file + ".tmp";
		File.WriteAllText(temporary, System.Text.Encoding.UTF8.GetString(stream.ToArray()) + "\n");
		if (!OperatingSystem.IsWindows()) File.SetUnixFileMode(temporary, UnixFileMode.UserRead | UnixFileMode.UserWrite); // it may hold a passphrase
		File.Move(temporary, file, overwrite: true);
	}

	/// <summary>The settings in a file (empty if there is none). Relative folders in it are relative to the file's folder, not to wherever the
	/// server was started. Throws with a message for the user when the file cannot be used.</summary>
	public static Dictionary<string, string?> Read(string file)
	{
		var settings = new Dictionary<string, string?>();
		if (!File.Exists(file)) return settings;
		JsonElement root;
		try { root = JsonDocument.Parse(File.ReadAllText(file), new JsonDocumentOptions { CommentHandling = JsonCommentHandling.Skip, AllowTrailingCommas = true }).RootElement; }
		catch (JsonException e) { throw new InvalidOperationException($"{file} is not valid: {e.Message}"); }
		if (root.ValueKind != JsonValueKind.Object) throw new InvalidOperationException($"{file} is not valid: it must be an object of settings");
		foreach (var property in root.EnumerateObject())
		{
			if (property.Name == "version")
			{
				if (!property.Value.TryGetInt32(out var version) || version > CurrentVersion)
					throw new InvalidOperationException($"{file} has the format version {property.Value}, but this LabOrchestra understands up to {CurrentVersion}: update LabOrchestra (the file is left untouched)");
				continue;
			}
			if (property.Value.ValueKind is JsonValueKind.Object or JsonValueKind.Array) throw new InvalidOperationException($"{file} is not valid: '{property.Name}' must be a single value");
			var value = property.Value.ValueKind == JsonValueKind.Null ? null : property.Value.ToString();
			if (value is not null && Paths.Contains(property.Name)) value = Path.GetFullPath(value, Path.GetDirectoryName(Path.GetFullPath(file))!);
			if (value is not null) settings[property.Name] = value;
		}
		return settings;
	}
}
