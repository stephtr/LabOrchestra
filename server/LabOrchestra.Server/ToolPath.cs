namespace LabOrchestra.Server;

/// <summary>An app started from Finder (macOS) or at login gets only the system's folders on its PATH, not the ones a terminal has. Then uv finds no
/// installed Python, and neither <c>code</c> nor <c>claude</c> are found, nor tools a device calls. So the usual places where such programs are
/// installed are added, after what the PATH already has (which keeps its order). Windows needs none of this: its PATH is the same for every
/// program, and uv finds Pythons through the registry.</summary>
public static class ToolPath
{
	/// <summary>The usual places, in the order they are tried; only those that exist are used.</summary>
	public static IEnumerable<string> UsualFolders(string home, bool macOs)
	{
		var folders = new List<string> { Path.Combine(home, ".local", "bin") }; // uv, pipx, claude
		if (macOs) folders.Add("/opt/homebrew/bin"); // Homebrew on Apple silicon
		folders.Add("/usr/local/bin"); // Homebrew on Intel, python.org's links, many installers
		if (macOs)
		{
			// Python from python.org, newest first
			const string frameworks = "/Library/Frameworks/Python.framework/Versions";
			if (Directory.Exists(frameworks))
				folders.AddRange(Directory.GetDirectories(frameworks)
					.Where(d => Version.TryParse(Path.GetFileName(d), out _))
					.OrderByDescending(d => Version.Parse(Path.GetFileName(d)))
					.Select(d => Path.Combine(d, "bin")));
		}
		else folders.Add("/snap/bin");
		return folders;
	}

	/// <summary>The PATH with the folders added that exist and are not on it yet.</summary>
	public static string Extend(string path, IEnumerable<string> folders)
	{
		var parts = path.Split(Path.PathSeparator, StringSplitOptions.RemoveEmptyEntries).ToList();
		parts.AddRange(folders.Where(f => Directory.Exists(f) && !parts.Contains(f)).Distinct());
		return string.Join(Path.PathSeparator, parts);
	}

	/// <summary>Applies it to this process, and so to everything it starts.</summary>
	public static void Apply()
	{
		// LABORCHESTRA_EXTEND_PATH=false: for whoever wants the server to see only the PATH it was given
		if (OperatingSystem.IsWindows() || string.Equals(Environment.GetEnvironmentVariable("LABORCHESTRA_EXTEND_PATH"), "false", StringComparison.OrdinalIgnoreCase)) return;
		var home = Environment.GetEnvironmentVariable("HOME") ?? Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
		Environment.SetEnvironmentVariable("PATH", Extend(Environment.GetEnvironmentVariable("PATH") ?? "/usr/bin:/bin", UsualFolders(home, OperatingSystem.IsMacOS())));
	}
}
