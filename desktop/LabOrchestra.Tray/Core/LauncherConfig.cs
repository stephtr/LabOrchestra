using System.Text.Json;
using System.Text.Json.Nodes;
using LabOrchestra.Server;

namespace LabOrchestra.Tray.Core;

/// <summary>What the first-run dialog asks for, and what the tray app needs to know to reach the server: read from and written to the server's
/// config.json. Settings the app does not ask about stay in the file as they are.</summary>
public sealed class LauncherConfig
{
	public const string DefaultUrl = "http://127.0.0.1:5095";

	public string File { get; }
	private readonly Dictionary<string, string?> _values;

	private LauncherConfig(string file, Dictionary<string, string?> values) => (File, _values) = (file, values);

	/// <summary>Throws with a message for the user when the file cannot be used.</summary>
	public static LauncherConfig Load(string? file = null)
	{
		var path = Path.GetFullPath(file ?? ServerConfigFile.DefaultPath);
		return new(path, ServerConfigFile.Read(path));
	}

	public bool Exists => System.IO.File.Exists(File);

	private string? Value(string name) => Environment.GetEnvironmentVariable("LABORCHESTRA_" + name.ToUpperInvariant()) is { Length: > 0 } set ? set : _values.GetValueOrDefault(name);

	public static string UserHome => Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
	public static string DefaultWorkspace => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "LabOrchestra");
	public static string DefaultRecordings => Path.Combine(UserHome, "LabOrchestra-Recordings");

	public string Workspace => Value("workspace") ?? DefaultWorkspace;
	public string RecordingsDir => Value("recordings_dir") ?? (Value("data_dir") is { } own ? Path.Combine(own, "recordings") : DefaultRecordings);
	public string DataDir => Value("data_dir") ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "LabOrchestra");

	/// <summary>The address under which this computer reaches the server (the first of <c>urls</c>; "any address" means this computer).</summary>
	public string BaseUrl
	{
		get
		{
			var first = (Value("urls") ?? DefaultUrl).Split(';', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)[0];
			return System.Text.RegularExpressions.Regex.Replace(first, @"://(\*|\+|0\.0\.0\.0|\[::\])", "://127.0.0.1").TrimEnd('/');
		}
	}

	/// <summary>The server's passphrase: set, or the one it made in its data folder at its first start (readable by this user).</summary>
	public string? Passphrase
	{
		get
		{
			if (Value("passphrase") is { } set) return set.Trim();
			var file = Path.Combine(DataDir, "passphrase");
			try { return System.IO.File.Exists(file) ? System.IO.File.ReadAllText(file).Trim() : null; }
			catch (Exception e) when (e is IOException or UnauthorizedAccessException) { return null; }
		}
	}

	/// <summary>Writes the folders, keeping everything else in the file (comments are lost: the file is JSON that programs write).</summary>
	public LauncherConfig Save(string workspace, string recordingsDir)
	{
		var json = Exists ? JsonNode.Parse(System.IO.File.ReadAllText(File), documentOptions: new JsonDocumentOptions { CommentHandling = JsonCommentHandling.Skip, AllowTrailingCommas = true })!.AsObject() : new JsonObject();
		json["version"] = ServerConfigFile.CurrentVersion;
		json["workspace"] = Path.GetFullPath(workspace);
		json["recordings_dir"] = Path.GetFullPath(recordingsDir);
		Directory.CreateDirectory(Path.GetDirectoryName(File)!);
		var temporary = File + ".tmp";
		using (var stream = new MemoryStream())
		{
			using (var writer = new Utf8JsonWriter(stream, new JsonWriterOptions { Indented = true })) json.WriteTo(writer);
			System.IO.File.WriteAllText(temporary, System.Text.Encoding.UTF8.GetString(stream.ToArray()) + "\n");
		}
		if (!OperatingSystem.IsWindows()) System.IO.File.SetUnixFileMode(temporary, UnixFileMode.UserRead | UnixFileMode.UserWrite); // it may hold a passphrase
		System.IO.File.Move(temporary, File, overwrite: true);
		return Load(File);
	}
}
