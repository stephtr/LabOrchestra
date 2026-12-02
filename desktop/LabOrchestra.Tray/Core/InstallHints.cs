using System.Text.Json;

namespace LabOrchestra.Tray.Core;

/// <summary>What the Windows installer asked and the first-run dialog should start with: <c>install.json</c> next to the launcher
/// (<c>{"update_channel": "preview"}</c>). Only a hint for the first run: afterwards the settings (config.json) are the truth, so a file
/// left from an old installation changes nothing.</summary>
public static class InstallHints
{
	public const string FileName = "install.json";

	/// <summary>The update channel the installer was told to choose, or null.</summary>
	public static string? Channel(string program)
	{
		try
		{
			var file = Path.Combine(Path.GetDirectoryName(InstallLayout.StartPath(program))!, FileName);
			if (!File.Exists(file)) return null;
			using var document = JsonDocument.Parse(File.ReadAllText(file));
			return document.RootElement.TryGetProperty("update_channel", out var channel) && channel.GetString() is "preview" ? "preview" : null;
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException) { return null; }
	}
}
