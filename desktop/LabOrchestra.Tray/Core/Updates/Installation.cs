namespace LabOrchestra.Tray.Core.Updates;

/// <summary>
/// The installed LabOrchestra that the tray app belongs to, and how a version in it is exchanged (see <see cref="InstallLayout"/>). A
/// "version root" is the folder that is a whole version: <c>versions/0.2.0</c>, or on macOS the application bundle.
/// <list type="bullet">
/// <item>Windows, Linux: versions lie next to each other. Nothing that exists is moved; the switch is <c>current.json</c>, written only once
/// the new version works. If the computer goes off in between, the next start is the old version.</item>
/// <item>macOS: the bundle is the fixed place, so the bundles are renamed: the old one to <c>.LabOrchestra-previous/&lt;version&gt;/</c> next
/// to it, the new one into its place; back again if it does not work.</item>
/// </list>
/// Downloads are unpacked in a staging folder on the same drive, so that moving a version into place is a rename.
/// </summary>
public sealed class Installation
{
	public bool IsBundle { get; }
	/// <summary>The folder with the launcher and <c>versions/</c>, or the application bundle.</summary>
	public string Root { get; }

	public Installation(bool isBundle, string root) => (IsBundle, Root) = (isBundle, Path.TrimEndingDirectorySeparator(Path.GetFullPath(root)));

	private string Parent => Path.GetDirectoryName(Root)!;
	public string Staging => IsBundle ? Path.Combine(Parent, ".LabOrchestra-update") : Path.Combine(Root, ".update");
	private string Previous => Path.Combine(Parent, ".LabOrchestra-previous");

	/// <summary>The installation of a tray program, or why there is none that can be updated.</summary>
	public static (Installation? Found, string? Why) Detect(string trayProgram)
	{
		var folder = Path.GetDirectoryName(Path.GetFullPath(trayProgram))!;
		Installation? found = null;
		if (Path.GetFileName(folder) == "MacOS" && Path.GetDirectoryName(folder) is { } contents && Path.GetFileName(contents) == "Contents"
			&& Path.GetDirectoryName(contents) is { } bundle && bundle.EndsWith(".app", StringComparison.OrdinalIgnoreCase)
			&& File.Exists(Path.Combine(contents, "Resources", "server", "release.json")))
			found = new(true, bundle);
		else if (InstallLayout.StartPath(trayProgram) is var launcher && launcher != trayProgram) found = new(false, Path.GetDirectoryName(launcher)!);
		if (found is null) return (null, "This copy of LabOrchestra is not installed in a way that can be updated.");
		try
		{
			foreach (var place in found.IsBundle ? [found.Parent] : new[] { found.Root, Path.Combine(found.Root, InstallLayout.VersionsFolder) })
			{
				var probe = Path.Combine(place, $".laborchestra-{Guid.NewGuid():N}");
				File.WriteAllText(probe, "");
				File.Delete(probe);
			}
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException)
		{
			return (null, $"LabOrchestra may not write where it is installed ({found.Root}). Install it in a folder of your own{(found.IsBundle ? ", or move the app there" : "")}. ({e.Message})");
		}
		return (found, null);
	}

	public static string ReleaseFolder(bool bundle, string versionRoot) => bundle ? Path.Combine(versionRoot, "Contents", "Resources", "server") : versionRoot;
	public string ReleaseFolder(string versionRoot) => ReleaseFolder(IsBundle, versionRoot);
	public string ServerProgram(string versionRoot) => Path.Combine(ReleaseFolder(versionRoot), OperatingSystem.IsWindows() ? "LabOrchestra.Server.exe" : "LabOrchestra.Server");
	public string TrayProgram(string versionRoot) => IsBundle ? Path.Combine(versionRoot, "Contents", "MacOS", "LabOrchestra") : Path.Combine(versionRoot, InstallLayout.ProgramName);
	public InstalledRelease? ReleaseOf(string versionRoot) => InstalledRelease.Read(Path.Combine(ReleaseFolder(versionRoot), "release.json"));

	/// <summary>Where the version that runs is.</summary>
	public string CurrentRoot(string version) => IsBundle ? Root : Path.Combine(Root, InstallLayout.VersionsFolder, version);

	/// <summary>Where a version that is not the running one is kept.</summary>
	public string KeptRoot(string version) => IsBundle ? Path.Combine(Previous, version, Path.GetFileName(Root)) : Path.Combine(Root, InstallLayout.VersionsFolder, version);

	/// <summary>The versions that are kept besides the running one, the newest first.</summary>
	public IReadOnlyList<string> Kept(string running)
	{
		var folder = IsBundle ? Previous : Path.Combine(Root, InstallLayout.VersionsFolder);
		if (!Directory.Exists(folder)) return [];
		return Directory.GetDirectories(folder).Select(d => Path.GetFileName(d)!)
			.Where(v => InstallLayout.IsVersion(v) && v != running && File.Exists(TrayProgram(KeptRoot(v))))
			.OrderDescending(Comparer<string>.Create(ReleaseVersion.Compare)).ToArray();
	}

	/// <summary>Puts a version (unpacked in the staging folder, or one that is kept) where it runs from, and returns that place. Nothing is
	/// committed: <see cref="PutBack"/> undoes it.</summary>
	public string Put(string source, string from, string to)
	{
		if (IsBundle)
		{
			var aside = KeptRoot(from);
			Remove(aside);
			Directory.CreateDirectory(Path.GetDirectoryName(aside)!);
			Move(Root, aside);
			try { Move(source, Root); }
			catch
			{
				Move(aside, Root);
				throw;
			}
			return Root;
		}
		var place = KeptRoot(to);
		if (Path.GetFullPath(source) != place)
		{
			Remove(place); // left over from an attempt before; never the running one: that is another version
			Move(source, place);
		}
		return place;
	}

	/// <summary>Undoes <see cref="Put"/>: the version goes back to where it came from.</summary>
	public void PutBack(string source, string from, string to)
	{
		if (IsBundle)
		{
			Directory.CreateDirectory(Path.GetDirectoryName(source)!);
			if (Directory.Exists(source)) Remove(Root);
			else Move(Root, source);
			Move(KeptRoot(from), Root);
			return;
		}
		var place = KeptRoot(to);
		if (Path.GetFullPath(source) != place && Directory.Exists(place)) Move(place, source);
	}

	/// <summary>The new version works: from now on it is the one that starts. Keeps the one before it and removes older ones.</summary>
	public void Commit(string from, string to)
	{
		if (!IsBundle)
		{
			var file = Path.Combine(Root, InstallLayout.CurrentFile);
			File.WriteAllText(file + ".tmp", $"{{\"version\": \"{to}\"}}\n");
			File.Move(file + ".tmp", file, overwrite: true); // the moment of the switch, in one step
		}
		foreach (var old in Kept(to).Where(v => v != from))
		{
			try { Remove(IsBundle ? Path.GetDirectoryName(KeptRoot(old))! : KeptRoot(old)); }
			catch (Exception e) when (e is IOException or UnauthorizedAccessException) { } // it stays; no harm
		}
	}

	// Windows lets go of a program's files a moment after the program ended (and virus scanners take their time)
	private static void Retry(Action action)
	{
		for (var attempt = 1; ; attempt++)
		{
			try { action(); return; }
			catch (Exception e) when (e is IOException or UnauthorizedAccessException && attempt < 20) { Thread.Sleep(500); }
		}
	}

	private static void Move(string from, string to)
	{
		if (!Directory.Exists(from)) throw new DirectoryNotFoundException($"{from} is not there");
		Directory.CreateDirectory(Path.GetDirectoryName(to)!);
		Retry(() => Directory.Move(from, to));
	}

	public static void Remove(string folder)
	{
		if (Directory.Exists(folder)) Retry(() => Directory.Delete(folder, recursive: true));
	}
}
