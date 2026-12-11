namespace LabOrchestra.Server.Supervision;

/// <summary>The folders of a workspace, so that whoever opens it sees where things go, and a <c>.gitignore</c> for what the server or the tools make on each
/// computer (the workspace is meant to be a git repository). Folders are created when missing; the <c>.gitignore</c> only when the workspace has none, so the
/// lab's own is never changed.</summary>
public static class WorkspaceSkeleton
{
	public static readonly string[] Folders = ["devices", "services", "procedures", "widgets", "views", "plugins", "vendor"];

	public const string GitIgnore = """
		# Written by LabOrchestra when the workspace had no .gitignore. It is yours now: LabOrchestra does not change it again.

		# Made on each computer from the running devices and this version of LabOrchestra (rewritten by the server)
		typings/laborchestra_lab.pyi
		widgets/laborchestra-devices.d.ts
		widgets/laborchestra-widget.d.ts
		.vscode/launch.json
		.claude/settings.local.json
		# The guides for AI assistants come with each version. A skill you edit by hand is kept by the server: take its line out here to keep it in git.
		.claude/skills/laborchestra*/

		# Python, widgets with npm packages, C# plugin projects
		__pycache__/
		*.pyc
		.venv/
		node_modules/
		bin/
		obj/

		# Systems
		.DS_Store
		._*
		Thumbs.db

		""";

	/// <summary>Creates what is missing; returns what it created (paths relative to the workspace).</summary>
	public static List<string> Ensure(string workspace)
	{
		var made = new List<string>();
		foreach (var folder in Folders)
		{
			var full = Path.Combine(workspace, folder);
			if (Directory.Exists(full)) continue;
			Directory.CreateDirectory(full);
			made.Add(folder + "/");
		}
		var ignore = Path.Combine(workspace, ".gitignore");
		if (!File.Exists(ignore))
		{
			using (var file = new FileStream(ignore, FileMode.CreateNew)) // never over a file that appeared meanwhile
			using (var writer = new StreamWriter(file)) writer.Write(GitIgnore.ReplaceLineEndings("\n"));
			made.Add(".gitignore");
		}
		return made;
	}
}
