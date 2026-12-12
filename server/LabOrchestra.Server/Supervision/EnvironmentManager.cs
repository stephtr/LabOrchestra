using System.Collections.Concurrent;
using System.Diagnostics;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using LabOrchestra.Server.Logging;

namespace LabOrchestra.Server.Supervision;

/// <summary>
/// Gives every device a Python environment with exactly the dependencies of its file (PEP 723 header:
/// <c># /// script</c> ... <c>dependencies = ["pyserial"]</c>) and the laborchestra package, built with uv.
/// Environments are immutable and named by what is in them: other dependencies, another Python or another laborchestra
/// make another environment, and devices with the same needs share one.
/// </summary>
public sealed partial class EnvironmentManager(IConfiguration config, string dataDir, LogStore logs, ILogger<EnvironmentManager> log, string? workspacePath = null)
{
	/// <summary>What laborchestra needs (requires-python of python/pyproject.toml).</summary>
	private const string MinimumPython = ">=3.11";
	/// <summary>What "Download Python" installs when the computer has none that fits.</summary>
	private const string DownloadedPython = "3.13";
	private const string NoPythonHelp = "No Python 3.11 or newer was found on this computer. Install one, or let LabOrchestra download it: Settings, Python, Python environments, \"Download Python\".";
	private readonly ConcurrentDictionary<string, SemaphoreSlim> _locks = new();
	private readonly Lazy<string?> _uv = new(() => FindUv(config["uv"]));
	/// <summary>The uv the server uses (bundled with a release, configured, or on the PATH), or null.</summary>
	public string? UvPath => _uv.Value;
	private bool _warnedNoUv;
	private readonly ConcurrentDictionary<string, string> _inUse = new(); // device -> the environment it runs in
	/// <summary>Environments that were built again and still do not start (the Python under them is broken): not tried again for a while, so a device
	/// that keeps restarting does not build an environment every second.</summary>
	private readonly ConcurrentDictionary<string, (DateTimeOffset At, string Message)> _broken = new();
	private static readonly TimeSpan BrokenRetry = TimeSpan.FromMinutes(2);

	// \r?: files saved on Windows have CRLF line endings
	[GeneratedRegex(@"(?m)^# /// script\r?$\s(?<content>(?:^#(?:| .*?)\r?$\s)+)^# ///\r?$")]
	private static partial Regex ScriptBlock();

	[GeneratedRegex(@"^laborchestra(?:\s|\[|<|>|=|!|~|;|$)", RegexOptions.IgnoreCase)]
	private static partial Regex OwnPackage();

	private static string? FindUv(string? configured)
	{
		foreach (var candidate in new[] { configured, Install.Current.BundledTool("uv"), "uv" }.Where(c => !string.IsNullOrWhiteSpace(c)))
		{
			try
			{
				using var process = Process.Start(new ProcessStartInfo(candidate!, "--version") { RedirectStandardOutput = true, RedirectStandardError = true, UseShellExecute = false });
				process?.WaitForExit(5000);
				if (process?.ExitCode == 0) return candidate;
			}
			catch (System.ComponentModel.Win32Exception) { /* not there */ }
		}
		return null;
	}

	/// <summary>The dependencies and the Python requirement from the PEP 723 header of a device file (empty if there is none).</summary>
	public static (string? RequiresPython, List<string> Dependencies) ReadScriptMetadata(string file)
	{
		var match = ScriptBlock().Match(File.ReadAllText(file));
		if (!match.Success) return (null, []);
		var toml = string.Join('\n', match.Groups["content"].Value.Split('\n').Select(l => l.TrimEnd('\r')).Select(l => l.Length > 2 ? l[2..] : ""));
		var requires = Regex.Match(toml, @"requires-python\s*=\s*""([^""]*)""") is { Success: true } r ? r.Groups[1].Value : null;
		var dependencies = new List<string>();
		if (Regex.Match(toml, @"dependencies\s*=\s*\[(?<items>[^\]]*)\]") is { Success: true } d)
			dependencies.AddRange(Regex.Matches(d.Groups["items"].Value, @"""([^""]*)""").Select(m => m.Groups[1].Value));
		return (requires, dependencies.Where(x => !OwnPackage().IsMatch(x.Trim())).ToList()); // the server brings its own laborchestra
	}

	/// <summary>The interpreter to run the worker of a device with. An interpreter that is named explicitly (a path) is used as it is;
	/// otherwise an environment is made (and reused when it exists).</summary>
	public async Task<string> GetPythonAsync(string deviceId, string deviceFile, string? explicitPython, CancellationToken cancel)
	{
		// the server's own setting "python" is a prepared interpreter that is used as it is (the tests and some labs do this); a device's own `python` is only the
		// base of its environment: the laborchestra package and the file's dependencies are installed into a venv made from it (a 32-bit Python for a 32-bit DLL)
		if (explicitPython is null && config["python"] is { } configured && File.Exists(configured)) return configured;
		var (requires, dependencies) = ReadScriptMetadata(deviceFile);
		return await BuildAsync(deviceId, requires, dependencies, explicitPython ?? config["python"], cancel, asIs: explicitPython is null);
	}

	/// <summary>An interpreter that has the laborchestra package and nothing else: for the MCP bridge that Claude Desktop starts on this computer. The
	/// environment stays where it is (under the data folder), so the path in Claude's configuration keeps working.</summary>
	public Task<string> GetBridgePythonAsync(CancellationToken cancel) => BuildAsync("_mcp_bridge", null, [], config["python"], cancel);

	/// <summary>An interpreter with the laborchestra package: what an editor uses to resolve <c>import laborchestra</c> (VS Code's <c>python.defaultInterpreterPath</c>).</summary>
	public Task<string> GetEditingPythonAsync(CancellationToken cancel) => BuildAsync("_editing", null, [], config["python"], cancel);

	/// <summary>The interpreter for a device that an installed package offers: an environment with the package (a pip requirement, or the
	/// folder or wheel of one) and its dependencies. A folder is installed editable, so that changes to it are seen by the next start.</summary>
	public Task<string> GetPackagePythonAsync(string deviceId, string package, string? explicitPython, CancellationToken cancel) =>
		BuildAsync(deviceId, null, [package.Trim()], explicitPython ?? config["python"], cancel, asIs: explicitPython is null);

	private async Task<string> BuildAsync(string deviceId, string? requires, List<string> dependencies, string? explicitPython, CancellationToken cancel, bool asIs = true)
	{
		if (asIs && explicitPython is not null && File.Exists(explicitPython)) return explicitPython;
		var uv = _uv.Value;
		if (uv is null)
		{
			if (!_warnedNoUv)
			{
				_warnedNoUv = true;
				log.LogWarning("uv was not found: devices run with '{Python}' as it is. Install uv to get an environment per device (https://docs.astral.sh/uv/)", explicitPython ?? "python3");
			}
			return explicitPython ?? (OperatingSystem.IsWindows() ? "python" : "python3");
		}

		var package = config["laborchestra_package"] ?? Install.Current.PythonPackage
			?? throw new InvalidOperationException("The laborchestra package was not found: set 'laborchestra_package' to its folder (or wheel)");
		var wanted = explicitPython ?? requires; // a version such as "3.12", or the requirement of the file; null: uv chooses
		var identity = Directory.Exists(package) ? Path.GetFullPath(package) : $"{Path.GetFileName(package)}:{Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(package)))}";
		dependencies = dependencies.Select(InWorkspace).ToList(); // "./drivers/x" or "vendor/x.whl" is the workspace's, not the server's working folder
		var identities = dependencies.Select(DependencyIdentity).Order().ToList(); // a folder or wheel is identified by where it is / what is in it
		var vendor = VendorFolder();
		// a new or changed file in vendor/ is a new environment: the one before may have been built without it
		var vendorIdentity = vendor is null ? "" : string.Join('\n', Directory.EnumerateFiles(vendor).Where(f => !Path.GetFileName(f).StartsWith('.')).Order(StringComparer.Ordinal).Select(f => $"{Path.GetFileName(f)}:{new FileInfo(f).Length}:{File.GetLastWriteTimeUtc(f).Ticks}"));
		var key = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(string.Join('\n', wanted ?? "", identity, string.Join('\n', identities)) + (vendorIdentity.Length > 0 ? "\nvendor\n" + vendorIdentity : ""))))[..16].ToLowerInvariant();
		var directory = Path.Combine(dataDir, "envs", key);
		var python = Path.Combine(directory, OperatingSystem.IsWindows() ? "Scripts" : "bin", OperatingSystem.IsWindows() ? "python.exe" : "python");
		var marker = Path.Combine(directory, ".ready");

		var gate = _locks.GetOrAdd(key, _ => new SemaphoreSlim(1, 1));
		await gate.WaitAsync(cancel);
		try
		{
			var source = $"device:{deviceId}";
			if (_broken.TryGetValue(key, out var broken) && DateTimeOffset.UtcNow - broken.At < BrokenRetry) throw new InvalidOperationException(broken.Message);
			if (File.Exists(marker))
			{
				// ready once does not mean it still works: the Python under it can be removed, moved or cleaned up
				var problem = await WhyBrokenAsync(python, cancel);
				if (problem is null) { Touch(deviceId, key, directory); return python; }
				log.LogWarning("The environment {Key} no longer works ({Problem}); building it again", key, problem);
				logs.Add(source, "WARNING", "environment", $"The environment {key} no longer works ({problem}); building it again");
			}
			if (Directory.Exists(directory)) Directory.Delete(directory, recursive: true); // an earlier attempt that did not finish, or one that no longer works
			logs.Add(source, "INFO", "environment", $"Preparing the Python environment {key} ({(dependencies.Count == 0 ? "no extra dependencies" : string.Join(", ", dependencies))})");
			var venv = new List<string> { "venv", "--quiet" };
			// without a wish, any Python that laborchestra runs on: uv would otherwise take the first one it finds, which can be too old
			venv.AddRange(["--python", wanted ?? MinimumPython]);
			venv.Add(directory);
			try { await RunAsync(uv, venv, source, cancel); }
			catch (InvalidOperationException e) when (wanted is null && e.Message.Contains("No interpreter found"))
			{
				throw new InvalidOperationException(NoPythonHelp);
			}
			var install = new List<string> { "pip", "install", "--quiet", "--python", python };
			if (vendor is not null) install.AddRange(["--find-links", vendor]); // vendor libraries that are not on PyPI: their wheels or source archives
			if (Directory.Exists(package)) install.AddRange(["--editable", package]); else install.Add(package);
			foreach (var dependency in dependencies)
			{
				if (Directory.Exists(dependency)) install.AddRange(["--editable", Path.GetFullPath(dependency)]);
				else install.Add(dependency);
			}
			await RunAsync(uv, install, source, cancel);
			if (await WhyBrokenAsync(python, cancel) is { } stillBroken)
			{
				// a new environment on the same Python is no better: say so once, and do not build again for a while
				var message = $"The Python environment cannot start although it was just built: {stillBroken}. It is built on {BaseOf(directory) ?? "a Python that uv chose"}, which is probably broken or incomplete. Install a working Python 3.11 or newer, or remove the broken one (\"uv python list\" shows where they are). LabOrchestra tries again in {BrokenRetry.TotalMinutes:0} minutes.";
				_broken[key] = (DateTimeOffset.UtcNow, message);
				throw new InvalidOperationException(message);
			}
			_broken.TryRemove(key, out _);
			File.WriteAllText(marker, JsonSerializer.Serialize(new { wanted, package = identity, dependencies }));
			logs.Add(source, "INFO", "environment", $"The environment {key} is ready");
			Touch(deviceId, key, directory);
			return python;
		}
		catch
		{
			try { if (Directory.Exists(directory)) Directory.Delete(directory, recursive: true); } catch (IOException) { }
			throw;
		}
		finally { gate.Release(); }
	}

	/// <summary>Why an environment's Python does not run (null: it starts as the virtual environment it is and can import laborchestra): a quick start of the interpreter, at most 30 s.</summary>
	private static async Task<string?> WhyBrokenAsync(string python, CancellationToken cancel)
	{
		try
		{
			var info = new ProcessStartInfo(python) { RedirectStandardOutput = true, RedirectStandardError = true, UseShellExecute = false };
			foreach (var a in new[] { "-I", "-c", "import sys, laborchestra; assert sys.prefix != sys.base_prefix, 'not running as a virtual environment (pyvenv.cfg is gone)'" }) info.ArgumentList.Add(a);
			using var process = new Process { StartInfo = info };
			process.Start();
			var output = Task.WhenAll(process.StandardOutput.ReadToEndAsync(cancel), process.StandardError.ReadToEndAsync(cancel));
			using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancel);
			timeout.CancelAfter(TimeSpan.FromSeconds(30));
			try { await process.WaitForExitAsync(timeout.Token); }
			catch (OperationCanceledException) when (!cancel.IsCancellationRequested)
			{
				try { process.Kill(entireProcessTree: true); } catch (InvalidOperationException) { }
				return "it did not answer within 30 seconds";
			}
			if (process.ExitCode == 0) return null;
			var lines = string.Concat(await output).Split('\n', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
			return string.Join(" | ", lines.TakeLast(3));
		}
		catch (Exception e) when (e is System.ComponentModel.Win32Exception or IOException) { return e.Message; }
	}

	/// <summary>The folder of the Python an environment was made from (the "home" line of its pyvenv.cfg).</summary>
	private static string? BaseOf(string directory)
	{
		try { return File.ReadLines(Path.Combine(directory, "pyvenv.cfg")).Select(l => l.Split('=', 2)).FirstOrDefault(p => p.Length == 2 && p[0].Trim() == "home")?[1].Trim(); }
		catch (IOException) { return null; }
	}

	/// <summary><c>vendor/</c> of the workspace, where a lab puts the wheels (or source archives) of libraries that come with a vendor's installer
	/// instead of PyPI: every environment looks there first (<c>uv pip install --find-links</c>). Null when there is none.</summary>
	private string? VendorFolder()
	{
		if (workspacePath is null) return null;
		var folder = Path.Combine(workspacePath, "vendor");
		return Directory.Exists(folder) ? folder : null;
	}

	/// <summary>A dependency written as a relative path (<c>./drivers/my_lib</c>, <c>vendor/x.whl</c>) is a path in the workspace.</summary>
	private string InWorkspace(string dependency)
	{
		var d = dependency.Trim();
		if (workspacePath is null || Path.IsPathRooted(d) || d.Contains("://") || d.Contains('@') || !(d.StartsWith('.') || d.Contains('/') || d.Contains('\\'))) return d;
		return Path.GetFullPath(d, workspacePath);
	}

	private static string DependencyIdentity(string dependency) =>
		Directory.Exists(dependency) ? Path.GetFullPath(dependency)
		: File.Exists(dependency) ? $"{Path.GetFileName(dependency)}:{Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(dependency)))}"
		: dependency;

	/// <summary>A run (or whatever else asked for an environment under an id) is over: the environment is not in use for it any more.</summary>
	public void Release(string id) => _inUse.TryRemove(id, out _);

	private void Touch(string deviceId, string key, string directory)
	{
		_inUse[deviceId] = key;
		try { File.WriteAllText(Path.Combine(directory, ".used"), DateTimeOffset.UtcNow.ToUnixTimeSeconds().ToString()); } catch (IOException) { }
	}

	private static DateTimeOffset LastUsed(string directory)
	{
		var file = Path.Combine(directory, ".used");
		return File.Exists(file) && long.TryParse(File.ReadAllText(file), out var t) ? DateTimeOffset.FromUnixTimeSeconds(t) : new DirectoryInfo(directory).LastWriteTimeUtc;
	}

	/// <summary>The environments on disk: what is in them, how big, when they were last used and by which devices right now.</summary>
	public List<Dictionary<string, object?>> List()
	{
		var root = Path.Combine(dataDir, "envs");
		if (!Directory.Exists(root)) return [];
		return Directory.GetDirectories(root).Where(d => File.Exists(Path.Combine(d, ".ready"))).Order().Select(directory =>
		{
			var key = Path.GetFileName(directory);
			var info = JsonSerializer.Deserialize<JsonElement>(File.ReadAllText(Path.Combine(directory, ".ready")));
			return new Dictionary<string, object?>
			{
				["key"] = key,
				["python"] = info.TryGetProperty("wanted", out var w) && w.ValueKind == JsonValueKind.String ? w.GetString() : null,
				["dependencies"] = info.TryGetProperty("dependencies", out var d) ? d.EnumerateArray().Select(x => x.GetString()).ToList() : [],
				["size_mb"] = Math.Round(new DirectoryInfo(directory).EnumerateFiles("*", SearchOption.AllDirectories).Sum(f => f.Length) / 1048576.0, 1),
				["last_used"] = LastUsed(directory).ToUnixTimeSeconds(),
				["used_by"] = _inUse.Where(kv => kv.Value == key).Select(kv => kv.Key).Order().ToList(),
			};
		}).ToList();
	}

	/// <summary>Deletes environments that no device runs in now and that were not used for <paramref name="olderThanDays"/> days. An environment
	/// of an older version of a device file stays for that time, which is what makes going back to the older file (git) work.</summary>
	public async Task<List<Dictionary<string, object?>>> CleanUpAsync(int olderThanDays)
	{
		var removed = new List<Dictionary<string, object?>>();
		foreach (var env in List())
		{
			var key = (string)env["key"]!;
			if (((List<string>)env["used_by"]!).Count > 0 || DateTimeOffset.UtcNow - DateTimeOffset.FromUnixTimeSeconds((long)env["last_used"]!) < TimeSpan.FromDays(olderThanDays)) continue;
			var gate = _locks.GetOrAdd(key, _ => new SemaphoreSlim(1, 1));
			if (!await gate.WaitAsync(0)) continue; // being built or started just now
			try
			{
				Directory.Delete(Path.Combine(dataDir, "envs", key), recursive: true);
				log.LogInformation("Removed the unused environment {Key}", key);
				removed.Add(env);
			}
			catch (IOException e) { log.LogWarning("Could not remove the environment {Key}: {Message}", key, e.Message); }
			finally { gate.Release(); }
		}
		return removed;
	}

	/// <summary>The Pythons that uv knows on this computer (installed ones, also those it found on the system): version and path.</summary>
	public async Task<List<Dictionary<string, object?>>> ListPythonsAsync()
	{
		var uv = _uv.Value;
		if (uv is null) return [];
		var info = new ProcessStartInfo(uv, "python list --only-installed --output-format json") { RedirectStandardOutput = true, RedirectStandardError = true, UseShellExecute = false };
		using var process = Process.Start(info)!;
		var output = await process.StandardOutput.ReadToEndAsync();
		await process.WaitForExitAsync();
		if (process.ExitCode != 0) return [];
		var found = JsonSerializer.Deserialize<JsonElement>(output).EnumerateArray()
			.Where(p => p.TryGetProperty("path", out var path) && path.ValueKind == JsonValueKind.String)
			.Select(p => (Version: p.GetProperty("version").GetString(), Path: p.GetProperty("path").GetString()!, Implementation: p.TryGetProperty("implementation", out var i) ? i.GetString() : null));
		// One interpreter is often listed several times: python3, python3.15 and /usr/local/bin/python3.15 are links to the same file.
		// Keep one entry per real file, preferably the one that is the file itself.
		return found
			.GroupBy(p => RealPath(p.Path))
			.Select(g => g.FirstOrDefault(p => p.Path == g.Key, g.OrderBy(p => p.Path.Length).First()))
			.Select(p => new Dictionary<string, object?> { ["version"] = p.Version, ["path"] = p.Path, ["implementation"] = p.Implementation })
			.ToList();
	}

	/// <summary>The file a path finally leads to (links followed), or the path itself when that cannot be told.</summary>
	private static string RealPath(string path)
	{
		try { return new FileInfo(path).ResolveLinkTarget(returnFinalTarget: true)?.FullName ?? Path.GetFullPath(path); }
		catch (IOException) { return path; }
	}

	/// <summary>Downloads a Python for the environments (uv keeps it for the user's account). Only on request: this is the confirmation that
	/// a download needs. Refused when the server is set to <c>uv_python_downloads=never</c> on purpose.</summary>
	public async Task InstallPythonAsync(CancellationToken cancel)
	{
		var uv = _uv.Value ?? throw new InvalidOperationException("uv was not found, so LabOrchestra cannot download Python: install Python 3.11 or newer yourself");
		if (config["uv_python_downloads"] == "never") throw new InvalidOperationException("Downloading Python is switched off on this server (uv_python_downloads=never): install Python 3.11 or newer yourself");
		// --no-bin: uv would otherwise put `python3.x` links into ~/.local/bin, on the PATH of the whole account (and uv finds them again as "a Python")
		await RunAsync(uv, ["python", "install", "--no-bin", DownloadedPython], "server", cancel, downloads: "manual");
		log.LogInformation("Python {Version} was downloaded", DownloadedPython);
	}

	private async Task RunAsync(string uv, List<string> arguments, string source, CancellationToken cancel, string? downloads = null)
	{
		var info = new ProcessStartInfo(uv) { RedirectStandardOutput = true, RedirectStandardError = true, UseShellExecute = false };
		foreach (var a in arguments) info.ArgumentList.Add(a);
		info.Environment["UV_PYTHON_DOWNLOADS"] = downloads ?? config["uv_python_downloads"] ?? "never"; // downloading a Python is a decision for the user
		using var process = new Process { StartInfo = info };
		var output = new List<string>();
		void Collect(string? line) { if (!string.IsNullOrWhiteSpace(line)) lock (output) output.Add(line); }
		process.OutputDataReceived += (_, e) => Collect(e.Data);
		process.ErrorDataReceived += (_, e) => Collect(e.Data);
		process.Start();
		process.BeginOutputReadLine();
		process.BeginErrorReadLine();
		try { await process.WaitForExitAsync(cancel); }
		catch (OperationCanceledException) { try { process.Kill(entireProcessTree: true); } catch (InvalidOperationException) { } throw; }
		string[] lines;
		lock (output) lines = output.ToArray();
		foreach (var line in lines) logs.Add(source, process.ExitCode == 0 ? "INFO" : "ERROR", "uv", line);
		if (process.ExitCode != 0)
		{
			// a dependency that no index has: usually a vendor library that comes with the vendor's software, not with PyPI
			var missing = lines.SelectMany(l => NotFound.Matches(l)).Select(m => m.Groups[1].Value).Distinct().ToList();
			if (missing.Count > 0)
				throw new MissingPackagesException(missing, $"{string.Join(", ", missing)} could not be installed: {(missing.Count == 1 ? "it is" : "they are")} not on PyPI under this name. A library that comes with an instrument's software goes into the vendor folder of the workspace: put its wheel (.whl) or source archive (.tar.gz, .zip) into vendor/, then restart the device.");
			throw new InvalidOperationException($"uv {string.Join(' ', arguments.Take(2))} failed (exit code {process.ExitCode}): {string.Join(" | ", lines.TakeLast(4))}");
		}
	}

	/// <summary>uv's words for a package that no index or vendor/ has ("Because smaract-ctl was not found in the package registry and you require ...").</summary>
	private static readonly System.Text.RegularExpressions.Regex NotFound = new(@"\b([A-Za-z0-9][A-Za-z0-9._-]*) was not found in the (?:package registry|provided package locations)");

}

/// <summary>An environment could not be built because these dependencies are not to be had (not on PyPI, not in vendor/): the dashboard asks for them.</summary>
public sealed class MissingPackagesException(IReadOnlyList<string> packages, string message) : InvalidOperationException(message)
{
	public IReadOnlyList<string> Packages { get; } = packages;
}
