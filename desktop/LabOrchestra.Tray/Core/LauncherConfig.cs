using LabOrchestra.Server;
using LabOrchestra.Server.Network;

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

	/// <summary>The port of this computer's own address (the first of <c>urls</c>).</summary>
	public int LocalPort => Uri.TryCreate(BaseUrl, UriKind.Absolute, out var url) && url.Port is > 0 ? url.Port : 5095;
	/// <summary>The port other computers connect to (HTTPS).</summary>
	public int NetworkPort => int.TryParse(Value("network_port"), out var port) && port is > 0 and < 65536 ? port : NetworkNames.DefaultPort;

	public bool NetworkEnabled => bool.TryParse(Value("network"), out var on) && on;
	public string? NetworkNamesText => Value("network_names");

	/// <summary>Whether to look for new versions once a day: yes, unless switched off.</summary>
	public bool UpdateCheckEnabled => !(bool.TryParse(Value("update_check"), out var on) && !on);
	/// <summary>Which versions to be offered: <c>stable</c> (default) or <c>preview</c> (also test versions).</summary>
	public string UpdateChannel => Value("update_channel") is "preview" ? "preview" : "stable";
	public string UpdateUrl => Value("update_url") ?? Updates.UpdateChecker.AddressOf(UpdateChannel);

	/// <summary>The name of this computer as others would likely use it, for the first-run dialog; empty if it is not usable.</summary>
	public static string SuggestedNetworkName()
	{
		try
		{
			var name = System.Net.Dns.GetHostName();
			if (OperatingSystem.IsMacOS() && !name.Contains('.')) name += ".local"; // how a Mac is found on its network
			return NetworkNames.Parse(name)[0];
		}
		catch (Exception e) when (e is InvalidOperationException or System.Net.Sockets.SocketException) { return ""; }
	}

	/// <summary>The addresses of <c>urls</c> (separated by ;) with the port of the first one replaced: the others stay as they are.</summary>
	private static string WithPort(string urls, int port)
	{
		var all = urls.Split(';', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
		if (all.Length == 0) all = [DefaultUrl];
		all[0] = Uri.TryCreate(all[0].Replace("://*", "://0.0.0.0").Replace("://+", "://0.0.0.0"), UriKind.Absolute, out var first) && first.Port is > 0
			? System.Text.RegularExpressions.Regex.Replace(all[0], @":\d+(?=/|$)", $":{port}")
			: $"http://127.0.0.1:{port}";
		return string.Join(';', all);
	}

	/// <summary>Writes what the dialog asks for, keeping everything else in the file. The recordings folder may be a pattern with placeholders.
	/// The names stay in the file when network access is switched off.</summary>
	public LauncherConfig Save(string workspace, string recordingsDir, bool network = false, string? networkNames = null, bool updateCheck = true, string? updateChannel = null, int? localPort = null, int? networkPort = null)
	{
		// values with their JSON types: "network": true, "network_port": 5443
		var settings = new Dictionary<string, object?> { ["workspace"] = Path.GetFullPath(workspace), ["recordings_dir"] = Path.GetFullPath(recordingsDir) };
		if (network || _values.ContainsKey("network")) settings["network"] = network;
		if (network) settings["network_names"] = string.Join(", ", NetworkNames.Parse(networkNames));
		if (!updateCheck || _values.ContainsKey("update_check")) settings["update_check"] = updateCheck;
		if (updateChannel is not null && (updateChannel != UpdateChannel || _values.ContainsKey("update_channel"))) settings["update_channel"] = updateChannel;
		if (networkPort is { } net && (net != NetworkPort || _values.ContainsKey("network_port"))) settings["network_port"] = net;
		if (localPort is { } local && local != LocalPort) settings["urls"] = WithPort(_values.GetValueOrDefault("urls") ?? DefaultUrl, local);
		ServerConfigFile.Update(File, settings);
		return Load(File);
	}
}
