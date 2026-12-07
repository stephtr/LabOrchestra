namespace LabOrchestra.Tray.Core.Updates;

/// <summary>A copy of what a version might change: config.json, the workspace's JSON files and the server's data (settings, tokens, secrets,
/// the small histories) but not recordings, logs, Python environments and the event log (events.db is only history and can grow to many gigabytes). Taken while no server runs; restored when a new version does not work.</summary>
public sealed class Backup
{
	private const string Index = "files.txt";
	private const int Kept = 3;
	public string Folder { get; }

	private Backup(string folder) => Folder = folder;

	public static Backup Open(string folder) => File.Exists(Path.Combine(folder, Index)) ? new(Path.GetFullPath(folder)) : throw new InvalidOperationException($"{folder} is not a backup of LabOrchestra");

	private static string Root(string dataDir) => Path.Combine(dataDir, "backups");

	private static IEnumerable<string> Files(LauncherConfig config)
	{
		if (File.Exists(config.File)) yield return config.File;
		foreach (var name in new[] { "devices.json", "presets.json" })
			if (Path.Combine(config.Workspace, name) is var file && File.Exists(file)) yield return file;
		var views = Path.Combine(config.Workspace, "views");
		if (Directory.Exists(views))
			foreach (var file in Directory.GetFiles(views, "*.json")) yield return file;
		if (!Directory.Exists(config.DataDir)) yield break;
		foreach (var file in Directory.GetFiles(config.DataDir))
			if (Path.GetFileName(file) is var name && name != UpdateOutcome.FileName && !name.StartsWith("events.db", StringComparison.Ordinal) && !name.EndsWith(".lock", StringComparison.Ordinal) && Path.GetFullPath(file) != config.File) yield return file;
		foreach (var sub in new[] { "settings", "network", "view-sizes" })
			if (Path.Combine(config.DataDir, sub) is var folder && Directory.Exists(folder))
				foreach (var file in Directory.GetFiles(folder, "*", SearchOption.AllDirectories)) yield return file;
	}

	public static Backup Create(LauncherConfig config, string fromVersion, DateTime now)
	{
		var folder = Path.Combine(Root(config.DataDir), $"{now:yyyyMMdd-HHmmss}-{fromVersion}");
		for (var n = 2; Directory.Exists(folder); n++) folder = Path.Combine(Root(config.DataDir), $"{now:yyyyMMdd-HHmmss}-{n}-{fromVersion}");
		// it holds the passphrase and secrets: for this user only
		if (OperatingSystem.IsWindows()) Directory.CreateDirectory(folder);
		else
		{
			Directory.CreateDirectory(Root(config.DataDir));
			Directory.CreateDirectory(folder, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
		}
		var index = new List<string>();
		foreach (var file in Files(config).Distinct().ToArray())
		{
			var copy = $"{index.Count:0000}-{Path.GetFileName(file)}";
			File.Copy(file, Path.Combine(folder, copy)); // keeps who may read it
			index.Add($"{copy}\t{Path.GetFullPath(file)}");
		}
		File.WriteAllLines(Path.Combine(folder, Index), index);
		foreach (var old in Directory.GetDirectories(Root(config.DataDir)).OrderDescending(StringComparer.Ordinal).Skip(Kept))
		{
			try { Directory.Delete(old, recursive: true); }
			catch (Exception e) when (e is IOException or UnauthorizedAccessException) { }
		}
		return new(folder);
	}

	/// <summary>Puts every file back as it was. Files that were not there before stay.</summary>
	public void Restore()
	{
		var entries = File.ReadAllLines(Path.Combine(Folder, Index)).Select(l => l.Split('\t', 2)).Select(p => (Copy: Path.Combine(Folder, p[0]), Original: p[1])).ToArray();
		// a database goes back together with its journal: one that the newer version wrote must not be left beside the old file
		foreach (var (_, original) in entries.Where(e => e.Original.EndsWith(".db", StringComparison.Ordinal)))
			foreach (var journal in new[] { original + "-wal", original + "-shm", original + "-journal" }) File.Delete(journal);
		foreach (var (copy, original) in entries)
		{
			if (File.Exists(original) && SameContent(copy, original)) continue;
			Directory.CreateDirectory(Path.GetDirectoryName(original)!);
			File.Copy(copy, original, overwrite: true);
		}
	}

	/// <summary>Compares in blocks: a file may be larger than ReadAllBytes takes (2 GB).</summary>
	private static bool SameContent(string a, string b)
	{
		using var x = File.OpenRead(a);
		using var y = File.OpenRead(b);
		if (x.Length != y.Length) return false;
		var bx = new byte[81920];
		var by = new byte[81920];
		int n;
		while ((n = x.ReadAtLeast(bx, bx.Length, throwOnEndOfStream: false)) > 0)
			if (y.ReadAtLeast(by, n, throwOnEndOfStream: false) != n || !bx.AsSpan(0, n).SequenceEqual(by.AsSpan(0, n))) return false;
		return true;
	}
}
