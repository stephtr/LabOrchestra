using System.Diagnostics;

namespace LabOrchestra.Tray.Core;

/// <summary>Opens the dashboard: in the app mode of Edge or Chrome (a window of its own, without address bar and tabs) if one of them is there,
/// else in the default browser.</summary>
public static class Browser
{
	public static (string Program, string[] Arguments) Command(string url, Func<string, bool>? exists = null)
	{
		exists ??= File.Exists;
		var app = $"--app={url}";
		if (OperatingSystem.IsMacOS())
		{
			foreach (var name in new[] { "Google Chrome", "Microsoft Edge", "Chromium" })
				foreach (var root in new[] { "/Applications", Path.Combine(LauncherConfig.UserHome, "Applications") })
				{
					var program = $"{root}/{name}.app/Contents/MacOS/{name}";
					if (exists(program)) return (program, [app]);
				}
			return ("/usr/bin/open", [url]);
		}
		if (OperatingSystem.IsWindows())
		{
			var roots = new[] { Environment.SpecialFolder.ProgramFiles, Environment.SpecialFolder.ProgramFilesX86, Environment.SpecialFolder.LocalApplicationData }.Select(Environment.GetFolderPath);
			// Edge comes with Windows, so it is there on practically every computer
			foreach (var relative in new[] { @"Microsoft\Edge\Application\msedge.exe", @"Google\Chrome\Application\chrome.exe" })
				foreach (var root in roots)
					if (root.Length > 0 && exists(Path.Combine(root, relative))) return (Path.Combine(root, relative), [app]);
			return (url, []); // the shell opens the default browser
		}
		foreach (var name in new[] { "google-chrome", "chromium", "chromium-browser", "microsoft-edge" })
			foreach (var folder in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(Path.PathSeparator, StringSplitOptions.RemoveEmptyEntries))
				if (exists(Path.Combine(folder, name))) return (Path.Combine(folder, name), [app]);
		return ("xdg-open", [url]);
	}

	public static void Open(string url)
	{
		var (program, arguments) = Command(url);
		if (OperatingSystem.IsWindows() && arguments.Length == 0) { Process.Start(new ProcessStartInfo(program) { UseShellExecute = true })?.Dispose(); return; }
		var info = new ProcessStartInfo(program) { UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardError = true };
		foreach (var a in arguments) info.ArgumentList.Add(a);
		Process.Start(info)?.Dispose();
	}

	public static void OpenFolder(string folder)
	{
		Directory.CreateDirectory(folder);
		var info = new ProcessStartInfo(OperatingSystem.IsWindows() ? "explorer.exe" : OperatingSystem.IsMacOS() ? "/usr/bin/open" : "xdg-open") { UseShellExecute = false };
		info.ArgumentList.Add(Path.GetFullPath(folder));
		Process.Start(info)?.Dispose();
	}
}
