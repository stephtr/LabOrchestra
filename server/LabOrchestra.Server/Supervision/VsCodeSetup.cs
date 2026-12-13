using System.Text.Json;
using System.Text.Json.Nodes;
using LabOrchestra.Server.Devices;

namespace LabOrchestra.Server.Supervision;

/// <summary>Writes the debug configurations of the workspace's Python devices into <c>.vscode/launch.json</c>: one "LabOrchestra: debug &lt;id&gt;" for
/// each, which runs <c>laborchestra dev</c> in the Python environment that the device runs in (that is what makes its imports the same). Only the
/// entries with that prefix are touched; the rest of the file stays. A file that is not plain JSON (VS Code allows comments in it) is
/// <b>not changed</b>: the entries are returned to be added by hand.</summary>
public sealed class VsCodeSetup(Workspace workspace, EditorSessions editor, EnvironmentManager environments, IConfiguration config, ILogger<VsCodeSetup> log)
{
	private const string Prefix = "LabOrchestra: debug ";
	private static readonly JsonSerializerOptions Indented = new() { WriteIndented = true, IndentCharacter = '\t', IndentSize = 1, Encoder = StrictJson.Encoder };

	public async Task<Dictionary<string, object?>> WriteAsync(CancellationToken cancel)
	{
		var entries = new JsonArray();
		var skipped = new List<object?>();
		foreach (var (id, device) in workspace.Devices.OrderBy(d => d.Key, StringComparer.Ordinal))
		{
			if ((device.Driver is not null && !Workspace.IsShippedPython(device)) || device.Remote == true) continue; // nothing to start in an editor
			try
			{
				var prepared = await editor.PrepareAsync(null, id, cancel);
				var target = device.Package is not null ? (string)prepared["target"]! : "${workspaceFolder}/" + Path.GetRelativePath(workspace.Path, (string)prepared["target"]!).Replace('\\', '/');
				entries.Add(new JsonObject
				{
					["name"] = Prefix + id, ["type"] = "debugpy", ["request"] = "launch", ["module"] = "laborchestra.dev",
					["args"] = new JsonArray(target, "--id", id), ["python"] = (string)prepared["python"]!,
					["console"] = "integratedTerminal", ["cwd"] = "${workspaceFolder}",
				});
			}
			catch (Exception e) when (e is InvalidOperationException or ArgumentException)
			{
				skipped.Add(new Dictionary<string, object?> { ["id"] = id, ["reason"] = e.Message });
			}
		}
		var file = Path.Combine(workspace.Path, ".vscode", "launch.json");
		JsonObject root;
		if (File.Exists(file))
		{
			try { root = JsonNode.Parse(File.ReadAllText(file))?.AsObject() ?? throw new JsonException("it is not an object"); }
			catch (Exception e) when (e is JsonException or InvalidOperationException)
			{
				// comments are allowed in this file by VS Code, and would be lost: it is left alone
				throw new InvalidOperationException($"{file} is not plain JSON ({e.Message}; comments are not kept when it is rewritten), so it was not changed. Add these to its \"configurations\":\n{entries.ToJsonString(Indented)}");
			}
		}
		else root = new JsonObject { ["version"] = "0.2.0" };
		var configurations = root["configurations"] as JsonArray ?? [];
		for (var i = configurations.Count - 1; i >= 0; i--)
			if (configurations[i]?["name"]?.GetValue<string>() is { } name && name.StartsWith(Prefix, StringComparison.Ordinal)) configurations.RemoveAt(i);
		foreach (var entry in entries) configurations.Add(entry!.DeepClone());
		root["configurations"] = configurations;
		var text = root.ToJsonString(Indented) + "\n";
		var names = entries.Select(e => e!["name"]!.GetValue<string>()).ToList();
		if (File.Exists(file) && File.ReadAllText(file) == text) return new() { ["file"] = file, ["configurations"] = names, ["skipped"] = skipped, ["changed"] = false };
		if (entries.Count == 0 && !File.Exists(file)) return new() { ["file"] = file, ["configurations"] = names, ["skipped"] = skipped, ["changed"] = false }; // no devices: no file
		Directory.CreateDirectory(Path.GetDirectoryName(file)!);
		File.WriteAllText(file + ".tmp", text);
		File.Move(file + ".tmp", file, overwrite: true);
		log.LogInformation("{Count} debug configuration(s) written to {File}", entries.Count, file);
		return new() { ["file"] = file, ["configurations"] = names, ["skipped"] = skipped, ["changed"] = true };
	}

	/// <summary>Points VS Code at a Python that has the laborchestra package (<c>python.defaultInterpreterPath</c> in <c>.vscode/settings.json</c>), so that the editor does not
	/// complain that <c>laborchestra</c> cannot be imported. A choice of the user is never replaced (only a path of our own environments is updated, when a new version
	/// makes a new environment), and a settings.json with comments is left alone. Returns whether the file was written.</summary>
	public async Task<bool> WriteSettingsAsync(CancellationToken cancel)
	{
		if (workspace.Devices.Count == 0) return false; // nothing to edit yet
		var python = await environments.GetEditingPythonAsync(cancel);
		if (!File.Exists(python)) return false; // no uv and no setting: no environment to point at
		var file = Path.Combine(workspace.Path, ".vscode", "settings.json");
		JsonObject root;
		if (File.Exists(file))
		{
			try { root = JsonNode.Parse(File.ReadAllText(file))?.AsObject() ?? throw new JsonException("it is not an object"); }
			catch (Exception e) when (e is JsonException or InvalidOperationException)
			{
				log.LogInformation("{File} has comments or is not plain JSON ({Reason}), so the Python interpreter was not set in it. Set python.defaultInterpreterPath to {Python} to make the editor find laborchestra", file, e.Message, python);
				return false;
			}
		}
		else root = new JsonObject();
		var envs = Path.GetDirectoryName(Path.GetDirectoryName(Path.GetDirectoryName(python)));
		var current = root["python.defaultInterpreterPath"]?.GetValue<string>();
		if (current is not null && current != python && !(envs is not null && current.StartsWith(envs, StringComparison.Ordinal))) return false; // the user's own choice
		if (current == python) return false;
		root["python.defaultInterpreterPath"] = python;
		Directory.CreateDirectory(Path.GetDirectoryName(file)!);
		File.WriteAllText(file + ".tmp", root.ToJsonString(Indented) + "\n");
		File.Move(file + ".tmp", file, overwrite: true);
		log.LogInformation("python.defaultInterpreterPath of the workspace set to {Python}", python);
		return true;
	}

	/// <summary>The tools of this server for <c>laborchestra check</c> run by hand in the workspace: <c>.laborchestra/tools.json</c> (<c>uv</c>, <c>esbuild</c>),
	/// in the folder of this computer that git leaves out.</summary>
	private (string? Uv, string? Esbuild) Tools() =>
		(environments.UvPath is { } u ? (Path.IsPathRooted(u) ? u : FindOnPath(u) ?? u) : null, LabOrchestra.Server.Widgets.WidgetService.FindEsbuild(config["esbuild"]));

	public void WriteTools()
	{
		var (uv, esbuild) = Tools();
		var folder = Path.Combine(workspace.Path, ".laborchestra");
		var file = Path.Combine(folder, "tools.json");
		var text = new JsonObject { ["uv"] = uv, ["esbuild"] = esbuild }.ToJsonString(Indented) + "\n";
		if (File.Exists(file) && File.ReadAllText(file) == text) return;
		Directory.CreateDirectory(folder);
		var ignore = Path.Combine(folder, ".gitignore");
		if (!File.Exists(ignore)) File.WriteAllText(ignore, "# made by LabOrchestra from what runs; not part of the lab's history\n*\n");
		File.WriteAllText(file, text);
	}

	/// <summary>The command of the Claude Code hook that checks a file after the assistant wrote it (see <c>laborchestra check --hook</c>).</summary>
	public const string HookMarker = "laborchestra.cli check --hook";

	/// <summary>Registers <c>laborchestra check</c> as a Claude Code hook in <c>.claude/settings.local.json</c> of the workspace (the file of this computer, which
	/// Claude Code keeps out of git: the command names this computer's Python): after every Write or Edit of a device, service, procedure or widget the assistant
	/// gets the mistakes the check finds. Only our own entry is added or updated; everything else in the file stays, and a file that is not plain JSON is left alone.
	/// <c>"claude_check_hook": false</c> in config.json switches it off. Returns whether the file was written.</summary>
	public async Task<bool> WriteCheckHookAsync(CancellationToken cancel)
	{
		if (workspace.Devices.Count == 0 && !Directory.Exists(Path.Combine(workspace.Path, "procedures"))) return false;
		var python = await environments.GetEditingPythonAsync(cancel);
		if (!File.Exists(python)) return false;
		var (uv, esbuild) = Tools();
		var command = $"\"{python}\" -m {HookMarker}" + (uv is not null ? $" --uv \"{uv}\"" : "") + (esbuild is not null ? $" --esbuild \"{esbuild}\"" : "");
		var file = Path.Combine(workspace.Path, ".claude", "settings.local.json");
		JsonObject root;
		if (File.Exists(file))
		{
			try { root = JsonNode.Parse(File.ReadAllText(file))?.AsObject() ?? throw new JsonException("it is not an object"); }
			catch (Exception e) when (e is JsonException or InvalidOperationException)
			{
				log.LogInformation("{File} is not plain JSON ({Reason}), so the check after each edit was not set up for Claude Code", file, e.Message);
				return false;
			}
		}
		else root = new JsonObject();
		var hooks = root["hooks"] as JsonObject ?? new JsonObject();
		var post = hooks["PostToolUse"] as JsonArray ?? new JsonArray();
		JsonObject? ours = null;
		foreach (var entry in post.OfType<JsonObject>())
			foreach (var hook in (entry["hooks"] as JsonArray ?? []).OfType<JsonObject>())
				if (hook["command"]?.GetValueKind() == System.Text.Json.JsonValueKind.String && hook["command"]!.GetValue<string>().Contains(HookMarker, StringComparison.Ordinal)) ours = hook;
		if (ours is not null)
		{
			if (ours["command"]!.GetValue<string>() == command) return false;
			ours["command"] = command;
		}
		else post.Add(new JsonObject { ["matcher"] = "Write|Edit|MultiEdit", ["hooks"] = new JsonArray(new JsonObject { ["type"] = "command", ["command"] = command }) });
		hooks["PostToolUse"] = post;
		root["hooks"] = hooks;
		Directory.CreateDirectory(Path.GetDirectoryName(file)!);
		File.WriteAllText(file + ".tmp", root.ToJsonString(Indented) + "\n");
		File.Move(file + ".tmp", file, overwrite: true);
		log.LogInformation("Claude Code checks every file it writes in the workspace now (laborchestra check, a hook in {File})", file);
		return true;
	}

	private static string? FindOnPath(string program) =>
		(Environment.GetEnvironmentVariable("PATH") ?? "").Split(Path.PathSeparator, StringSplitOptions.RemoveEmptyEntries)
			.SelectMany(dir => OperatingSystem.IsWindows() ? new[] { Path.Combine(dir, program + ".exe"), Path.Combine(dir, program) } : [Path.Combine(dir, program)])
			.FirstOrDefault(File.Exists);
}
