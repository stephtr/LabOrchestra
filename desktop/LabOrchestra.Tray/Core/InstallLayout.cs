using System.Text.Json;
using System.Text.RegularExpressions;

namespace LabOrchestra.Tray.Core;

/// <summary>How an installed LabOrchestra lies on disk. Shared by the tray app and the launcher; <b>installed copies depend on it, so a change
/// needs a new <see cref="Version"/></b>. A version is everything of a release: server, tray app, client, plugins and tools.
/// <code>
/// Windows, Linux:   LabOrchestra(.exe)        the launcher: the fixed place that autostart and shortcuts use
///                   current.json              {"version": "0.1.0"}
///                   versions/0.1.0/           the release: release.json, LabOrchestra.Server, LabOrchestra (the tray app), ...
/// macOS:            LabOrchestra.app/Contents/MacOS/LabOrchestra       the tray app; the bundle is the fixed place, an update replaces it
///                   LabOrchestra.app/Contents/Resources/server/        the release without the tray app
/// </code></summary>
public static partial class InstallLayout
{
	/// <summary>The version of this layout, and of the way one version hands over to the next.</summary>
	public const int Version = 1;

	public const string CurrentFile = "current.json";
	public const string VersionsFolder = "versions";

	public static string ProgramName => OperatingSystem.IsWindows() ? "LabOrchestra.exe" : "LabOrchestra";

	[GeneratedRegex(@"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*)?\z")]
	private static partial Regex VersionName();

	/// <summary>Whether a text is a version such as 1.2.3 or 1.2.3-rc.1 (and with that also safe as the name of a folder).</summary>
	public static bool IsVersion(string? text) => text is not null && VersionName().IsMatch(text);

	/// <summary>The folder of the version to start: the one current.json names. Without a usable current.json the only version there is; with
	/// several, none (a guess could start a half-installed or rolled-back one). Throws with a message for the user.</summary>
	public static string CurrentVersionFolder(string root)
	{
		var versions = Path.Combine(root, VersionsFolder);
		var file = Path.Combine(root, CurrentFile);
		string problem;
		try
		{
			using var document = JsonDocument.Parse(File.ReadAllText(file));
			var name = document.RootElement.ValueKind == JsonValueKind.Object && document.RootElement.TryGetProperty("version", out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;
			if (!IsVersion(name)) problem = $"{file} does not name a version";
			else if (!File.Exists(Path.Combine(versions, name!, ProgramName))) problem = $"{file} names version {name}, which is not in {versions}";
			else return Path.Combine(versions, name!);
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException or JsonException) { problem = $"{file} cannot be read: {e.Message}"; }

		var found = Directory.Exists(versions) ? Directory.GetDirectories(versions).Where(d => IsVersion(Path.GetFileName(d)) && File.Exists(Path.Combine(d, ProgramName))).ToArray() : [];
		if (found.Length == 1) return found[0];
		throw new InvalidOperationException($"{problem}. Write {{\"version\": \"…\"}} with a version from {versions} into it, or install LabOrchestra again.");
	}

	/// <summary>What starts LabOrchestra from outside (autostart, shortcuts): the launcher if the program is part of an installed version,
	/// else the program itself (on macOS, and in a source checkout).</summary>
	public static string StartPath(string program)
	{
		var version = Path.GetDirectoryName(Path.GetFullPath(program));
		var versions = Path.GetDirectoryName(version);
		if (versions is null || Path.GetFileName(versions) != VersionsFolder || !IsVersion(Path.GetFileName(version))) return program;
		var launcher = Path.Combine(Path.GetDirectoryName(versions)!, ProgramName);
		return File.Exists(launcher) ? launcher : program;
	}
}
