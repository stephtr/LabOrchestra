namespace LabOrchestra.Tray.Core.Updates;

/// <summary>Where the tray app gets what an update check needs: which release is installed, and the keys that are built into the app.</summary>
public static class UpdateSource
{
	/// <summary>For development and tests only: another release.json and other keys than the built-in ones. <b>A released app ignores both</b>,
	/// so that nothing in its environment can make it believe other keys.</summary>
	public const string ReleaseOverride = "LABORCHESTRA_UPDATE_RELEASE_JSON";
	public const string KeysOverride = "LABORCHESTRA_UPDATE_KEYS";

	/// <summary>Null when there is nothing to update (a source checkout).</summary>
	public static UpdateChecker? Create(string serverProgram, string address, string channel = "stable")
	{
		var released = ServerLocator.OwnReleaseFolder() is not null;
		string? Override(string name) => released ? null : Environment.GetEnvironmentVariable(name) is { Length: > 0 } set ? set : null;
		var releaseJson = Override(ReleaseOverride) ?? Path.Combine(Path.GetDirectoryName(Path.GetFullPath(serverProgram))!, "release.json");
		if (InstalledRelease.Read(releaseJson) is not { } installed) return null;
		string json;
		if (Override(KeysOverride) is { } file) json = File.ReadAllText(file);
		else
		{
			using var reader = new StreamReader(typeof(UpdateSource).Assembly.GetManifestResourceStream("update-keys.json")!);
			json = reader.ReadToEnd();
		}
		return new UpdateChecker(installed, SignedManifest.ReadKeys(json), address, channel: channel);
	}
}
