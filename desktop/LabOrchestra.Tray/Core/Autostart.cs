using System.Security;
using Microsoft.Win32;

namespace LabOrchestra.Tray.Core;

/// <summary>Starts the tray app when the user logs in (not a system service: vendor drivers, USB instruments and "open in editor" belong to a
/// user's session). Windows: the Run key; macOS: a LaunchAgent; Linux: an autostart entry.</summary>
public sealed class Autostart(string program, string[] arguments)
{
	/// <summary>Another place than the user's autostart folder (macOS and Linux), for tests.</summary>
	private readonly string? folder = Environment.GetEnvironmentVariable("LABORCHESTRA_AUTOSTART_DIR");
	private const string Name = "LabOrchestra";
	private const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";

	private string FilePath => OperatingSystem.IsMacOS()
		? Path.Combine(folder ?? Path.Combine(LauncherConfig.UserHome, "Library", "LaunchAgents"), "com.laborchestra.tray.plist")
		: Path.Combine(folder ?? Path.Combine(Environment.GetEnvironmentVariable("XDG_CONFIG_HOME") ?? Path.Combine(LauncherConfig.UserHome, ".config"), "autostart"), "laborchestra.desktop");

	public bool IsEnabled
	{
		get
		{
			if (!OperatingSystem.IsWindows()) return File.Exists(FilePath);
			using var key = Registry.CurrentUser.OpenSubKey(RunKey);
			return key?.GetValue(Name) is not null;
		}
	}

	public void Set(bool enabled)
	{
		if (OperatingSystem.IsWindows())
		{
			using var key = Registry.CurrentUser.CreateSubKey(RunKey);
			if (enabled) key.SetValue(Name, string.Join(' ', new[] { program }.Concat(arguments).Select(a => $"\"{a}\"")));
			else key.DeleteValue(Name, throwOnMissingValue: false);
			return;
		}
		if (!enabled) { File.Delete(FilePath); return; }
		Directory.CreateDirectory(Path.GetDirectoryName(FilePath)!);
		File.WriteAllText(FilePath, OperatingSystem.IsMacOS() ? Plist() : DesktopEntry());
	}

	private string Plist() => $"""
		<?xml version="1.0" encoding="UTF-8"?>
		<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
		<plist version="1.0">
		<dict>
			<key>Label</key><string>com.laborchestra.tray</string>
			<key>ProgramArguments</key>
			<array>{string.Concat(new[] { program }.Concat(arguments).Select(a => $"<string>{SecurityElement.Escape(a)}</string>"))}</array>
			<key>RunAtLoad</key><true/>
			<key>ProcessType</key><string>Interactive</string>
		</dict>
		</plist>

		""";

	private string DesktopEntry() => $"""
		[Desktop Entry]
		Type=Application
		Name=LabOrchestra
		Exec={string.Join(' ', new[] { program }.Concat(arguments).Select(a => "\"" + a.Replace("\\", "\\\\").Replace("\"", "\\\"") + "\""))}
		X-GNOME-Autostart-enabled=true

		""";
}
