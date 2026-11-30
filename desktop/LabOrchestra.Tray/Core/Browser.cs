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
					var bundle = $"{root}/{name}.app";
					// through macOS, never the program inside the bundle: started as our child, macOS counts the browser as a part of this app and
					// keeps it out of its own profile ("Operation not permitted"), and it ends at once without a window. -n hands --app to a
					// browser that runs already.
					if (exists($"{bundle}/Contents/MacOS/{name}")) return ("/usr/bin/open", ["-na", bundle, "--args", app]);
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

	/// <summary>Opens the dashboard; throws with what to do when that fails.</summary>
	public static void Open(string url)
	{
		var (program, arguments) = Command(url);
		if (OperatingSystem.IsWindows() && arguments.Length == 0) { Process.Start(new ProcessStartInfo(program) { UseShellExecute = true })?.Dispose(); return; }
		// the browser's output is left alone: a pipe that this app stops reading would end a browser that writes to it
		var viaMac = OperatingSystem.IsMacOS(); // "open" ends at once and says whether it worked
		var info = new ProcessStartInfo(program) { UseShellExecute = false, RedirectStandardError = viaMac };
		foreach (var a in arguments) info.ArgumentList.Add(a);
		using var process = Process.Start(info) ?? throw new InvalidOperationException($"Could not start {program}");
		if (!viaMac) return;
		var errors = process.StandardError.ReadToEndAsync();
		if (process.WaitForExit(15000) && process.ExitCode != 0)
			throw new InvalidOperationException($"The browser could not be opened: {errors.Result.Trim()}\n\nThe dashboard is at {url.Split('#')[0]}");
	}

	public static void OpenFolder(string folder)
	{
		Directory.CreateDirectory(folder);
		var info = new ProcessStartInfo(OperatingSystem.IsWindows() ? "explorer.exe" : OperatingSystem.IsMacOS() ? "/usr/bin/open" : "xdg-open") { UseShellExecute = false };
		info.ArgumentList.Add(Path.GetFullPath(folder));
		Process.Start(info)?.Dispose();
	}
}
