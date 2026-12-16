using Microsoft.Win32;

namespace LabOrchestra.Server.Network;

/// <summary>Whether the tray app starts when the user logs in. The tray app sets it (<c>Core/Autostart.cs</c> there: the Run key "LabOrchestra" on Windows, the LaunchAgent
/// <c>com.laborchestra.tray.plist</c> on macOS, <c>autostart/laborchestra.desktop</c> on Linux); the server only looks, since the instrument network answers only while it runs.
/// Keep the names alike. <c>LABORCHESTRA_AUTOSTART_DIR</c> is the tests' place for the file.</summary>
public static class AutostartCheck
{
	public static bool IsEnabled()
	{
		try
		{
			if (OperatingSystem.IsWindows())
			{
				using var key = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Run");
				return key?.GetValue("LabOrchestra") is not null;
			}
			var home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
			var folder = Environment.GetEnvironmentVariable("LABORCHESTRA_AUTOSTART_DIR");
			return OperatingSystem.IsMacOS()
				? File.Exists(Path.Combine(folder ?? Path.Combine(home, "Library", "LaunchAgents"), "com.laborchestra.tray.plist"))
				: File.Exists(Path.Combine(folder ?? Path.Combine(Environment.GetEnvironmentVariable("XDG_CONFIG_HOME") ?? Path.Combine(home, ".config"), "autostart"), "laborchestra.desktop"));
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException or System.Security.SecurityException)
		{
			return false;
		}
	}
}
