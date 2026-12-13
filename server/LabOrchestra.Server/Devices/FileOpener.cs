using System.Diagnostics;

namespace LabOrchestra.Server.Devices;

/// <summary>"Open in editor" and "Show in folder" for files of the workspace. They start programs on the computer that runs the server, so they
/// work only for a client on that computer; anyone else gets the path to open themselves. The editor is the option <c>editor</c>
/// (<c>LABORCHESTRA_EDITOR</c>, e.g. "code" or "subl"), else VS Code when it is installed, else what the system opens the file with.</summary>
public sealed class FileOpener(Workspace workspace, IConfiguration config, ILogger<FileOpener> log)
{
	/// <summary>The full path of an existing file or folder inside the workspace (nothing outside it is ever opened).</summary>
	public string Resolve(string relative)
	{
		var root = Path.GetFullPath(workspace.Path);
		var full = Path.GetFullPath(Path.Combine(root, relative));
		if (!full.StartsWith(root + Path.DirectorySeparatorChar) || !(File.Exists(full) || Directory.Exists(full)))
			throw new ArgumentException($"'{relative}' is not a file in the workspace");
		return full;
	}

	public string Open(string relative, string how, bool isLocal)
	{
		var full = Resolve(relative);
		if (how is not ("editor" or "folder")) throw new ArgumentException("how must be 'editor' or 'folder'");
		if (!isLocal) throw new UnauthorizedAccessException($"Files can be opened only from the computer that runs LabOrchestra. The file is {full}");
		var (program, arguments) = how == "folder" ? Reveal(full) : Edit(full);
		try
		{
			var info = new ProcessStartInfo(program) { UseShellExecute = false, RedirectStandardError = true, RedirectStandardOutput = true, CreateNoWindow = true }.WithArguments(arguments);
			var process = Process.Start(info)!;
			// The pipes stay open while the program runs: closing our end at once made `code.cmd` (a script that starts VS Code) fail silently on
			// Windows when it wrote to its output. A failure within a moment is shown to the person who clicked, with what the program said.
			var errors = process.StandardError.ReadToEndAsync();
			var output = process.StandardOutput.ReadToEndAsync();
			if (how == "editor" && process.WaitForExit(3000))
			{
				var code = process.ExitCode;
				Task.WaitAll([errors, output], 500); // (a program that it started may still hold the pipes: do not wait for their end)
				var said = string.Concat(errors.IsCompletedSuccessfully ? errors.Result : "", output.IsCompletedSuccessfully ? output.Result : "").Trim();
				process.Dispose();
				if (code != 0) throw new InvalidOperationException($"{program} stopped with exit code {code}{(said.Length > 0 ? $": {said}" : "")}. The file is {full}");
			}
			else _ = Task.Run(async () => { await process.WaitForExitAsync(); process.Dispose(); });
		}
		catch (System.ComponentModel.Win32Exception e)
		{
			throw new InvalidOperationException($"{program} could not be started ({e.Message}). The file is {full}");
		}
		log.LogInformation("Opened {File} ({How})", full, how);
		return full;
	}

	private (string Program, string[] Arguments) Reveal(string full)
	{
		if (OperatingSystem.IsMacOS()) return ("open", ["-R", full]);
		if (OperatingSystem.IsWindows()) return ("explorer.exe", [$"/select,{full}"]); // (explorer ends with exit code 1 although it worked: not looked at)
		return ("xdg-open", [Directory.Exists(full) ? full : Path.GetDirectoryName(full)!]);
	}

	private (string Program, string[] Arguments) Edit(string full)
	{
		var editor = config["editor"];
		// VS Code and its relatives open the whole workspace (so that the explorer, the git view and the debug configurations are there) with the file
		// selected: `code <workspace> --goto <file>`. Any other editor gets the file.
		if (!string.IsNullOrWhiteSpace(editor)) return (FindOnPath(editor) ?? editor, IsVsCodeLike(editor) ? [Path.GetFullPath(workspace.Path), "--goto", full] : [full]);
		// the full path, not the name: a script such as code.cmd that is started by its bare name finds its own folder (%~dp0) in the working
		// directory of the server (Windows: "...\versions\0.1.2\..\Code.exe could not be found", exit code 9009)
		if (FindOnPath(OperatingSystem.IsWindows() ? "code.cmd" : "code") is { } code) return (code, [Path.GetFullPath(workspace.Path), "--goto", full]);
		if (OperatingSystem.IsMacOS()) return ("open", [full]);
		if (OperatingSystem.IsWindows()) return ("cmd", ["/c", "start", "", full]);
		return ("xdg-open", [full]);
	}

	private static bool IsVsCodeLike(string editor) =>
		Path.GetFileNameWithoutExtension(editor).ToLowerInvariant() is "code" or "code-insiders" or "codium" or "cursor" or "windsurf";

	/// <summary>The full path of a program on the PATH (on Windows also with the usual extensions), or null; a name with a folder is taken as it is.</summary>
	private static string? FindOnPath(string program)
	{
		if (program.IndexOfAny(['/', '\\']) >= 0) return null;
		var names = Path.HasExtension(program) || !OperatingSystem.IsWindows() ? [program] : new[] { program + ".exe", program + ".cmd", program + ".bat", program };
		foreach (var directory in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(Path.PathSeparator).Where(d => d.Length > 0))
			foreach (var name in names)
				if (Path.Combine(directory.Trim('"'), name) is var candidate && File.Exists(candidate)) return candidate;
		return null;
	}
}

internal static class ProcessStartInfoExtensions
{
	public static ProcessStartInfo WithArguments(this ProcessStartInfo info, IEnumerable<string> arguments)
	{
		foreach (var a in arguments) info.ArgumentList.Add(a);
		return info;
	}
}
