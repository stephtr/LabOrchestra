using System.Diagnostics;
using System.Net;
using System.Text.RegularExpressions;

namespace LabOrchestra.Tray.Core;

/// <summary>The dashboard installed as an app by a browser (Edge or Chrome "Install this site as an app", Safari "Add to Dock"): it has its own Dock
/// icon and entry in Stage Manager, which a browser window in app mode cannot have. macOS only: such an app is a bundle that says which address it
/// shows. Only one for <b>this</b> server counts (a lab may have a "LabOrchestra" app of another server installed).</summary>
public static partial class InstalledApp
{
	[GeneratedRegex(@"<key>([^<]+)</key>\s*<string>([^<]*)</string>")]
	private static partial Regex KeyAndString();

	[GeneratedRegex(@"<string>([^<]*)</string>")]
	private static partial Regex AnyString();

	/// <summary>Where browsers put them (LABORCHESTRA_APPS_DIR: another place, for tests).</summary>
	private static IEnumerable<string> Folders()
	{
		var apps = Environment.GetEnvironmentVariable("LABORCHESTRA_APPS_DIR") ?? Path.Combine(LauncherConfig.UserHome, "Applications");
		return [apps, Path.Combine(apps, "Edge Apps.localized"), Path.Combine(apps, "Chrome Apps.localized"), Path.Combine(apps, "Chromium Apps.localized")];
	}

	/// <summary>The same server: the same port and scheme, the same host (localhost and 127.0.0.1 are one).</summary>
	public static bool Shows(string address, string serverUrl)
	{
		if (!Uri.TryCreate(WebUtility.HtmlDecode(address), UriKind.Absolute, out var a) || !Uri.TryCreate(serverUrl, UriKind.Absolute, out var b)) return false;
		static string Host(Uri u) => u.Host is "localhost" or "[::1]" ? "127.0.0.1" : u.Host.ToLowerInvariant();
		return a.Scheme == b.Scheme && a.Port == b.Port && Host(a) == Host(b) && a.AbsolutePath == "/";
	}

	/// <summary>Whether the text of an Info.plist (as XML) is that of a web app for the server.</summary>
	public static bool PlistShows(string xml, string serverUrl)
	{
		var values = KeyAndString().Matches(xml).ToDictionaryFirst(m => m.Groups[1].Value, m => m.Groups[2].Value);
		if (values.TryGetValue("CrAppModeShortcutURL", out var chromium)) return Shows(chromium, serverUrl); // Edge, Chrome
		return values.GetValueOrDefault("CFBundleIdentifier")?.StartsWith("com.apple.Safari.WebApp", StringComparison.Ordinal) == true
			&& AnyString().Matches(xml).Any(m => Shows(m.Groups[1].Value, serverUrl));
	}

	private static Dictionary<string, string> ToDictionaryFirst(this MatchCollection matches, Func<Match, string> key, Func<Match, string> value)
	{
		var result = new Dictionary<string, string>();
		foreach (Match match in matches) result.TryAdd(key(match), value(match));
		return result;
	}

	/// <summary>The path of the installed app for the server, or null.</summary>
	public static string? Find(string serverUrl)
	{
		if (!OperatingSystem.IsMacOS()) return null;
		foreach (var folder in Folders().Where(Directory.Exists))
			foreach (var app in Directory.GetDirectories(folder, "*.app").Order())
			{
				var plist = Path.Combine(app, "Contents", "Info.plist");
				if (!File.Exists(plist)) continue;
				if (ReadAsXml(plist) is { } xml && PlistShows(xml, serverUrl)) return app;
			}
		return null;
	}

	private static string? ReadAsXml(string plist)
	{
		try
		{
			var info = new ProcessStartInfo("/usr/bin/plutil") { UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardError = true };
			foreach (var a in new[] { "-convert", "xml1", "-o", "-", plist }) info.ArgumentList.Add(a);
			using var process = Process.Start(info)!;
			var text = process.StandardOutput.ReadToEnd();
			process.WaitForExit(5000);
			return process.ExitCode == 0 ? text : null;
		}
		catch (Exception e) when (e is IOException or System.ComponentModel.Win32Exception or InvalidOperationException) { return null; }
	}
}
