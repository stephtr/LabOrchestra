namespace LabOrchestra.Tray.Core;

public static class ServerLocator
{
	private static string Name => OperatingSystem.IsWindows() ? "LabOrchestra.Server.exe" : "LabOrchestra.Server";

	/// <summary>The server this app belongs to: the named one, else the one of the release that the app belongs to (see <see cref="InstallLayout"/>:
	/// next to the app, on macOS in the Resources of its bundle).</summary>
	public static string Find(string? named)
	{
		named ??= Environment.GetEnvironmentVariable("LABORCHESTRA_SERVER_PROGRAM");
		if (!string.IsNullOrWhiteSpace(named)) return Path.GetFullPath(named);
		foreach (var folder in new[] { AppContext.BaseDirectory, Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, "..", "Resources", "server")) })
			if (File.Exists(Path.Combine(folder, "release.json"))) return Path.Combine(folder, Name);
		return Path.Combine(AppContext.BaseDirectory, Name);
	}
}
