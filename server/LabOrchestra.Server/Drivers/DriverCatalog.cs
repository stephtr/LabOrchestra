using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.Loader;
using LabOrchestra.Sdk;

namespace LabOrchestra.Server.Drivers;

/// <summary>Loads a plugin assembly in its own context (its own dependencies stay its own), but shares the SDK and the logging
/// abstractions with the server, so that a Device of the plugin is a Device for the server. A context that is <paramref name="collectible"/>
/// can be unloaded again.</summary>
public sealed class PluginLoadContext(string path, bool collectible = false) : AssemblyLoadContext(Path.GetFileNameWithoutExtension(path), collectible)
{
	private readonly AssemblyDependencyResolver _resolver = new(path);

	protected override Assembly? Load(AssemblyName name)
	{
		if (name.Name == "LabOrchestra.Sdk" || name.Name!.StartsWith("Microsoft.Extensions.")) return null; // from the server
		return _resolver.ResolveAssemblyToPath(name) is { } found ? LoadFromAssemblyPath(found) : null;
	}

	/// <summary>A native library of a NuGet package the plugin uses (OpenCvSharp's <c>runtimes/&lt;platform&gt;/native/</c>), found through the plugin's
	/// deps.json; else the usual search.</summary>
	protected override IntPtr LoadUnmanagedDll(string name)
		=> _resolver.ResolveUnmanagedDllToPath(name) is { } found ? LoadUnmanagedDllFromPath(found) : IntPtr.Zero;
}

/// <summary>Where plugins are looked for. A <see cref="Dynamic"/> folder is watched: a plugin that appears there is loaded while the server runs, and
/// (with reloading on) one that changes is replaced and one that goes is unloaded. The server's own folder is loaded as it is, once.</summary>
public sealed record PluginFolder(string Path, bool Dynamic);

/// <summary>What a look at the dynamic folders found.</summary>
public sealed record PluginChange(string File, bool IsNew, bool Removed, IReadOnlyList<string> Drivers);

/// <summary>The drivers (C# device classes marked with [Driver]) of the server and of the plugin folders.
/// <para><b>Reloading.</b> With <c>reload</c> on, a plugin of a dynamic folder is loaded from a copy of its folder (so that building it again is not
/// blocked by a file in use, which Windows does for native libraries) into a context that can be unloaded. Replacing one is: stop its devices
/// (the caller), <see cref="Apply"/>, start them. Unloading frees the old code only if nothing refers to it any more; what is left is counted
/// (<see cref="StillLoaded"/>) and reported, never an error. Native libraries stay loaded until the server ends.</para></summary>
public sealed class DriverCatalog
{
	private sealed class Plugin
	{
		public required string File { get; init; }
		public required string Stamp { get; init; }
		public string? Shadow { get; init; }
		public PluginLoadContext? Context { get; set; }
		public List<string> Drivers { get; } = [];
		public int Generation { get; init; }
		public bool Reloadable { get; init; }
	}

	private readonly object _lock = new();
	private readonly Dictionary<string, Type> _drivers = new();
	private readonly Dictionary<string, Plugin> _plugins = new(); // by file
	private readonly Dictionary<string, (string Message, string Stamp)> _problems = new(); // by file: why it is not loaded, and the stamp of the file then
	private readonly Dictionary<string, string> _refused = new(); // driver -> why its plugin is not used
	private readonly List<WeakReference> _unloaded = [];
	private readonly Dictionary<string, string> _warnedChanged = new();
	private readonly List<PluginFolder> _folders;
	private readonly bool _reload;
	private readonly string? _shadowRoot;
	private readonly ILogger _log;
	private int _generation;

	/// <param name="reload">Plugins of dynamic folders are loaded so that they can be replaced and unloaded (needs <paramref name="shadowRoot"/>).</param>
	public DriverCatalog(IEnumerable<PluginFolder> folders, ILogger<DriverCatalog> log, bool reload = false, string? shadowRoot = null)
	{
		(_folders, _reload, _shadowRoot, _log) = ([.. folders], reload && shadowRoot is not null, shadowRoot, log);
		if (_shadowRoot is not null) { try { if (Directory.Exists(_shadowRoot)) Directory.Delete(_shadowRoot, recursive: true); } catch (IOException) { } catch (UnauthorizedAccessException) { } } // copies of an earlier run
		foreach (var folder in _folders.Where(f => Directory.Exists(f.Path)))
			foreach (var file in Directory.GetFiles(folder.Path, "*.dll").Where(Workspace.IsVisible).Order(StringComparer.Ordinal))
				Apply(new PluginChange(file, true, false, []), folder);
		log.LogInformation("{Count} driver(s): {Names}", _drivers.Count, string.Join(", ", Names));
	}

	/// <summary>Plugin files that could not be loaded or are refused, and why.</summary>
	public IReadOnlyList<(string Plugin, string Message)> Failed { get { lock (_lock) return _problems.Select(p => (Path.GetFileName(p.Key), p.Value.Message)).ToList(); } }

	/// <summary>How many unloaded plugins are still in memory, because something refers to them.</summary>
	public int StillLoaded { get { lock (_lock) { _unloaded.RemoveAll(w => !w.IsAlive); return _unloaded.Count; } } }

	public Type? Find(string name) { lock (_lock) return _drivers.GetValueOrDefault(Workspace.CurrentName(name)); }

	/// <summary>What to say when a driver is not there: why its plugin is not used, if that is the reason.</summary>
	public string Missing(string name)
	{
		lock (_lock)
			return _refused.TryGetValue(name, out var why) ? $"The driver '{name}' cannot be used. {why}" : $"There is no driver '{name}' (drivers: {string.Join(", ", _drivers.Keys.Order())})";
	}

	public IReadOnlyList<string> Names { get { lock (_lock) return _drivers.Keys.Order().ToList(); } }

	public List<Dictionary<string, object?>> List() { lock (_lock) return _drivers.Keys.Order().Select(n => new Dictionary<string, object?>
	{
		["driver"] = n,
		["class"] = _drivers[n].Name,
		["doc"] = _drivers[n].GetCustomAttribute<DriverAttribute>()?.Description,
		["title"] = _drivers[n].GetCustomAttribute<DriverAttribute>()?.Title,
		["maker"] = _drivers[n].GetCustomAttribute<DriverAttribute>()?.Maker,
		["category"] = _drivers[n].GetCustomAttribute<DriverAttribute>()?.Category,
	}).ToList(); }

	/// <summary>The plugins: where they are, what they offer, whether they can be replaced, and the ones that failed.</summary>
	public List<Dictionary<string, object?>> Plugins()
	{
		lock (_lock)
		{
			_unloaded.RemoveAll(w => !w.IsAlive);
			var loaded = _plugins.Values.Select(p => new Dictionary<string, object?> { ["file"] = p.File, ["drivers"] = p.Drivers.Order().ToList(), ["reloadable"] = p.Reloadable, ["generation"] = p.Generation, ["problem"] = null, ["builtin"] = _folders.Any(f => !f.Dynamic && Path.GetDirectoryName(p.File) == f.Path) });
			var failed = _problems.Select(p => new Dictionary<string, object?> { ["file"] = p.Key, ["drivers"] = new List<string>(), ["reloadable"] = false, ["generation"] = 0, ["problem"] = p.Value.Message, ["builtin"] = false });
			return [.. loaded, .. failed];
		}
	}

	private static string StampOf(string file)
	{
		var info = new FileInfo(file);
		return $"{info.LastWriteTimeUtc.Ticks}:{info.Length}";
	}

	/// <summary>What changed in the dynamic folders since the plugins were loaded; nothing is loaded or unloaded. A plugin that was loaded as it is
	/// (not reloadable) is not reported when it changes: that needs a restart, which is said once.</summary>
	public IReadOnlyList<PluginChange> Detect()
	{
		var changes = new List<PluginChange>();
		var seen = new HashSet<string>();
		lock (_lock)
		{
			foreach (var folder in _folders.Where(f => f.Dynamic && Directory.Exists(f.Path)))
				foreach (var file in Directory.GetFiles(folder.Path, "*.dll").Where(Workspace.IsVisible))
				{
					seen.Add(file);
					string stamp;
					try { stamp = StampOf(file); } catch (IOException) { continue; }
					if (_plugins.TryGetValue(file, out var known))
					{
						if (known.Stamp == stamp) continue;
						if (known.Reloadable) changes.Add(new(file, false, false, known.Drivers.ToList()));
						else if (_warnedChanged.GetValueOrDefault(file) != stamp)
						{
							_warnedChanged[file] = stamp;
							_log.LogWarning("The plugin {Plugin} changed on disk: restart the server to use the new one (or switch plugin_reload on)", Path.GetFileName(file));
						}
					}
					else if (!(_problems.TryGetValue(file, out var problem) && problem.Stamp == stamp)) changes.Add(new(file, true, false, [])); // new, or failed before and changed since
				}
			foreach (var (file, plugin) in _plugins.Where(p => !seen.Contains(p.Key) && p.Value.Reloadable && _folders.Any(f => f.Dynamic && Path.GetDirectoryName(p.Key) == f.Path)).ToList())
				changes.Add(new(file, false, true, plugin.Drivers.ToList()));
		}
		return changes;
	}

	/// <summary>Replaces, adds or unloads one plugin. <b>The devices of the plugin must be stopped before</b> (they hold its code).</summary>
	public void Apply(PluginChange change) => Apply(change, _folders.FirstOrDefault(f => Path.GetDirectoryName(change.File) == f.Path) ?? new PluginFolder(Path.GetDirectoryName(change.File)!, true));

	private void Apply(PluginChange change, PluginFolder folder)
	{
		lock (_lock)
		{
			if (_plugins.Remove(change.File, out var old))
			{
				foreach (var driver in old.Drivers) _drivers.Remove(driver);
				var shadow = old.Shadow;
				if (old.Context is not null) _unloaded.Add(Unload(old));
				if (shadow is not null) TryDelete(shadow);
				Collect();
			}
			foreach (var driver in _refused.Where(r => r.Value.StartsWith($"The plugin {Path.GetFileName(change.File)} ", StringComparison.Ordinal)).Select(r => r.Key).ToList()) _refused.Remove(driver);
			_problems.Remove(change.File);
			if (change.Removed) { _log.LogInformation("The plugin {Plugin} was removed", Path.GetFileName(change.File)); return; }
			Load(change.File, folder);
		}
	}

	[MethodImpl(MethodImplOptions.NoInlining)]
	private static WeakReference Unload(Plugin plugin)
	{
		var weak = new WeakReference(plugin.Context, trackResurrection: true);
		plugin.Context!.Unload();
		plugin.Context = null;
		return weak;
	}

	/// <summary>Gives the garbage collector the chance to free what was unloaded (it is not instant; a context that something still refers to stays).</summary>
	private void Collect()
	{
		ClearJsonCaches();
		for (var i = 0; i < 20 && _unloaded.Any(w => w.IsAlive); i++)
		{
			GC.Collect();
			GC.WaitForPendingFinalizers();
			if (_unloaded.Any(w => w.IsAlive)) Thread.Sleep(50);
		}
		_unloaded.RemoveAll(w => !w.IsAlive);
		if (_unloaded.Count > 0) _log.LogWarning("{Count} replaced plugin(s) could not be freed from memory: something still refers to their code. They stay until the server restarts", _unloaded.Count);
	}

	/// <summary>System.Text.Json remembers the types it has serialized in a cache that all settings of the same kind share and that a static
	/// reference keeps, so a plugin's classes would stay in memory as long as the server runs. The runtime clears that cache when .NET hot reload
	/// changes code (this handler is internal, hence the reflection): the cache builds up again by itself, at the next use. If it cannot be
	/// reached, a replaced plugin just stays in memory (and is reported).</summary>
	private void ClearJsonCaches()
	{
		try
		{
			typeof(System.Text.Json.JsonSerializer).Assembly.GetType("System.Text.Json.JsonSerializerOptionsUpdateHandler")?.GetMethod("ClearCache", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static)?.Invoke(null, [null]);
		}
		catch (Exception e) when (e is TargetInvocationException or MethodAccessException or InvalidOperationException) { _log.LogDebug("The JSON cache could not be cleared: {Message}", e.Message); }
	}

	private static void TryDelete(string folder)
	{
		try { Directory.Delete(folder, recursive: true); }
		catch (IOException) { } // a native library may still be loaded from there: removed at the next start
		catch (UnauthorizedAccessException) { }
	}

	private void Load(string file, PluginFolder folder)
	{
		var name = Path.GetFileName(file);
		string stamp;
		try { stamp = StampOf(file); } catch (IOException e) { Problem(file, $"{e.Message}", "?"); return; }
		var info = PluginFile.Read(file);
		if (info.Damaged is not null) { _log.LogWarning("The plugin {Plugin} could not be loaded: {Why}", name, info.Damaged); Problem(file, info.Damaged, stamp); return; }
		if (info.IsNative || info.Sdk is null) return; // a native library, or a dependency of a plugin (no driver can be in a file that does not use the SDK)
		if (info.Sdk is { } needs && PluginFile.WhyNot(needs, PluginFile.ServerSdk) is { } why)
		{
			var reason = $"The plugin {name} {why}.";
			_log.LogWarning("{Reason}", reason);
			Problem(file, reason, stamp);
			foreach (var driver in info.Drivers) _refused[driver] = reason;
			return;
		}
		var reloadable = _reload && folder.Dynamic;
		string? shadow = null;
		try
		{
			var path = Path.GetFullPath(file);
			if (folder.Dynamic && _shadowRoot is not null) // also without reload: a file in use cannot be overwritten on Windows, so a build of the plugin would fail while the server runs
			{
				shadow = Path.Combine(_shadowRoot!, $"{++_generation}");
				CopyFolder(Path.GetDirectoryName(path)!, shadow);
				path = Path.Combine(shadow, name);
			}
			var context = new PluginLoadContext(path, collectible: reloadable);
			var plugin = new Plugin { File = file, Stamp = stamp, Shadow = shadow, Context = context, Generation = _generation, Reloadable = reloadable };
			try
			{
				var assembly = context.LoadFromAssemblyPath(path);
				foreach (var type in assembly.GetTypes().Where(t => !t.IsAbstract && typeof(Device).IsAssignableFrom(t)))
				{
					if (type.GetCustomAttribute<DriverAttribute>() is not { } attribute) continue;
					if (!_drivers.TryAdd(attribute.Name, type)) _log.LogError("Two drivers are called '{Name}' ({First}, {Second}); the second is ignored", attribute.Name, _drivers[attribute.Name].FullName, type.FullName);
					else plugin.Drivers.Add(attribute.Name);
				}
			}
			catch
			{
				foreach (var driver in plugin.Drivers) _drivers.Remove(driver);
				if (reloadable) { _unloaded.Add(Unload(plugin)); }
				else if (shadow is not null) TryDelete(shadow);
				throw;
			}
			_plugins[file] = plugin;
			if (plugin.Drivers.Count > 0) _log.LogInformation("Loaded the plugin {Plugin}: {Drivers}{Reloadable}", name, string.Join(", ", plugin.Drivers), reloadable ? " (can be replaced while the server runs)" : "");
		}
		catch (Exception e) when (e is BadImageFormatException or FileLoadException or FileNotFoundException or ReflectionTypeLoadException or IOException or UnauthorizedAccessException)
		{
			_log.LogWarning("The plugin {Plugin} could not be loaded: {Message}", name, e.Message);
			Problem(file, e is ReflectionTypeLoadException r ? string.Join("; ", r.LoaderExceptions.Where(x => x is not null).Select(x => x!.Message).Distinct().Take(3)) : e.Message, stamp);
			if (shadow is not null) { Collect(); TryDelete(shadow); }
		}
	}

	// the stamp is kept: a plugin that failed is tried again when its file has changed, not at every look
	private void Problem(string file, string message, string stamp) => _problems[file] = (message, stamp);

	private static void CopyFolder(string from, string to)
	{
		var files = Directory.EnumerateFiles(from, "*", SearchOption.AllDirectories).Take(2001).ToList();
		if (files.Count > 2000) throw new IOException($"{from} has too many files to copy it for reloading (a plugin folder holds the plugin and its libraries)");
		foreach (var file in files)
		{
			var target = Path.Combine(to, Path.GetRelativePath(from, file));
			Directory.CreateDirectory(Path.GetDirectoryName(target)!);
			File.Copy(file, target, overwrite: true);
		}
	}
}
