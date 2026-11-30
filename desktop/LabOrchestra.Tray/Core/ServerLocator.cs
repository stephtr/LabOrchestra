namespace LabOrchestra.Tray.Core;

public static class ServerLocator
{
	private static string Name => OperatingSystem.IsWindows() ? "LabOrchestra.Server.exe" : "LabOrchestra.Server";

	/// <summary>The server this app belongs to: the named one, else the one of the release that the app lies in (it is in its <c>tray</c> folder).</summary>
	public static string Find(string? named)
	{
		named ??= Environment.GetEnvironmentVariable("LABORCHESTRA_SERVER_PROGRAM");
		if (!string.IsNullOrWhiteSpace(named)) return Path.GetFullPath(named);
		for (var dir = new DirectoryInfo(AppContext.BaseDirectory); dir is not null; dir = dir.Parent)
			if (File.Exists(Path.Combine(dir.FullName, "release.json"))) return Path.Combine(dir.FullName, Name);
		return Path.Combine(AppContext.BaseDirectory, Name);
	}
}
