using System.Text.RegularExpressions;

namespace LabOrchestra.Server.Devices;

/// <summary>Where the workspace's code uses a channel by its name (<c>lab.laser.pump</c>, <c>lab.laser.channels["pump"]</c>): shown before a label is
/// changed so that the name in scripts changes too, so that whoever renames a channel knows which files to look at. A plain search of the text,
/// good enough to warn: it may find a mention in a comment and miss a name put together at run time.</summary>
public static class ChannelUses
{
	private static readonly string[] Extensions = [".py", ".ipynb", ".tsx", ".ts"];
	private static readonly HashSet<string> Skipped = ["node_modules", "typings", "__pycache__", "venv"];
	private const int MostFiles = 2000;
	private const long LargestFile = 2_000_000;

	/// <summary>For each name: the files (relative to the workspace, with <c>/</c>) that use it on the device.</summary>
	public static Dictionary<string, List<string>> Find(string workspace, string device, IEnumerable<string> names)
	{
		var wanted = names.Where(n => n.Length > 0).Distinct().ToList();
		var patterns = wanted.ToDictionary(n => n, n => new Regex(
			$@"\b{Regex.Escape(device)}\s*\.\s*(?:{Regex.Escape(n)}\b|\w+\s*\[\s*[""']{Regex.Escape(n)}[""']\s*\])|channelAction\(\s*[""']{Regex.Escape(n)}[""']",
			RegexOptions.CultureInvariant));
		var found = wanted.ToDictionary(n => n, _ => new List<string>());
		if (wanted.Count == 0 || !Directory.Exists(workspace)) return found;
		foreach (var file in Files(workspace).Take(MostFiles))
		{
			string text;
			try
			{
				if (new FileInfo(file).Length > LargestFile) continue;
				text = File.ReadAllText(file);
			}
			catch (IOException) { continue; }
			catch (UnauthorizedAccessException) { continue; }
			if (!text.Contains(device, StringComparison.Ordinal)) continue;
			var relative = Path.GetRelativePath(workspace, file).Replace('\\', '/');
			foreach (var (name, pattern) in patterns)
				if (pattern.IsMatch(text)) found[name].Add(relative);
		}
		return found;
	}

	private static IEnumerable<string> Files(string folder)
	{
		IEnumerable<string> files, folders;
		try
		{
			files = Directory.EnumerateFiles(folder).Where(f => Workspace.IsVisible(f) && Extensions.Contains(Path.GetExtension(f))).ToList();
			folders = Directory.EnumerateDirectories(folder).Where(d => Workspace.IsVisible(d) && !Skipped.Contains(Path.GetFileName(d))).ToList();
		}
		catch (IOException) { yield break; }
		catch (UnauthorizedAccessException) { yield break; }
		foreach (var file in files.Order(StringComparer.Ordinal)) yield return file;
		foreach (var sub in folders.Order(StringComparer.Ordinal))
			foreach (var file in Files(sub)) yield return file;
	}
}
