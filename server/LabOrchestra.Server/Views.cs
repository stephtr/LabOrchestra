using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace LabOrchestra.Server;

/// <summary>The views of the dashboard: one file <c>views/&lt;id&gt;.json</c> per view in the workspace. Views are global (shared by all clients).
/// The server checks the id, the format version and the size, and keeps the rest as the client wrote it: the layout belongs to the client,
/// so a new kind of widget needs no server change. The folder is watched, so a manual edit or a <c>git pull</c> reaches every client.
/// <para>What the user drags (the <c>sizes</c> of a split, whether an area is <c>fixed</c>) is not part of the file: it changes with every drag
/// and would fill the version history with numbers. It is kept next to the other data of the server (<c>view-sizes/&lt;id&gt;.json</c>, by the id of the
/// node), shared by all clients, and put back into the view when it is read, so clients see one view.</para>
/// <para>A view file that cannot be read (not plain JSON, a newer format) is left out and reported (<see cref="Broken"/>, sent to clients as
/// <c>{"broken": "why"}</c>), and never overwritten: a save under its id is refused until the file is fixed or removed by hand.</para></summary>
public sealed partial class ViewStore : IDisposable
{
	public const int CurrentVersion = 2;
	private const int MaxBytes = 1024 * 1024;

	private static readonly JsonSerializerOptions WriteOptions = StrictJson.Indented;
	private const string CommentHint = "write a note into a \"description\" of the view instead";

	private readonly object _gate = new();
	private readonly string _folder;
	private readonly string _sizesFolder;
	private readonly ILogger _log;
	private Dictionary<string, JsonNode> _views = [];
	private Dictionary<string, string> _broken = [];
	private FileSystemWatcher? _watcher;
	private Timer? _debounce;

	public ViewStore(string workspacePath, string dataDirectory, ILogger<ViewStore> log)
	{
		_folder = Path.Combine(workspacePath, "views");
		_sizesFolder = Path.Combine(dataDirectory, "view-sizes");
		_log = log;
		(_views, _broken) = Read();
	}

	/// <summary>Fires after any change (views are small: clients get them all again, <see cref="Texts"/>).</summary>
	public event Action? Changed;

	[GeneratedRegex("^[a-z][a-z0-9]*(_[a-z0-9]+)*$")]
	private static partial Regex SnakeCase();

	/// <summary>The views as JSON text, the form in which they go to clients; a file that could not be read as <c>{"broken": "why"}</c>.</summary>
	public Dictionary<string, string> Texts()
	{
		lock (_gate)
		{
			var texts = _views.ToDictionary(v => v.Key, v => v.Value.ToJsonString());
			foreach (var (id, why) in _broken) texts[id] = new JsonObject { ["broken"] = why }.ToJsonString();
			return texts;
		}
	}

	/// <summary>The view files that could not be read, by id, and why.</summary>
	public IReadOnlyDictionary<string, string> Broken
	{
		get { lock (_gate) return new Dictionary<string, string>(_broken); }
	}

	public IReadOnlyDictionary<string, JsonNode> All()
	{
		lock (_gate) return new Dictionary<string, JsonNode>(_views);
	}

	/// <summary>The view files of a workspace that this version cannot use, and why (for the check before an update).</summary>
	public static List<(string Id, string Message)> Problems(string workspacePath)
	{
		var problems = new List<(string, string)>();
		Read(Path.Combine(workspacePath, "views"), (id, message) => problems.Add((id, message)));
		return problems;
	}

	private (Dictionary<string, JsonNode> Views, Dictionary<string, string> Broken) Read()
	{
		var broken = new Dictionary<string, string>();
		var views = Read(_folder, (id, message) =>
		{
			if (_broken.GetValueOrDefault(id) != message) _log.LogError("views/{File} was not loaded, and it is not overwritten until it is fixed: {Message}", id + ".json", message);
			broken[id] = message;
		});
		foreach (var (id, view) in views) PutSizesBack(id, view);
		return (views, broken);
	}

	/// <summary>The geometry of a view as the user left it: <c>{node id: {sizes: [...], fixed: true}}</c>.</summary>
	private JsonObject? ReadSizes(string id)
	{
		try
		{
			var file = Path.Combine(_sizesFolder, id + ".json");
			return File.Exists(file) ? StrictJson.Parse(ReadShared(file), $"view-sizes/{id}.json") as JsonObject : null;
		}
		catch (Exception e) when (e is InvalidOperationException or IOException)
		{
			_log.LogWarning("view-sizes/{Id}.json was not read, the default sizes are used: {Message}", id, e.Message);
			return null;
		}
	}

	private void PutSizesBack(string id, JsonNode view)
	{
		if (ReadSizes(id) is not { } geometry) return;
		Walk(view["root"], node =>
		{
			if (node["id"]?.GetValue<string>() is not { } nodeId || geometry[nodeId] is not JsonObject saved) return;
			if (node["kind"]?.GetValue<string>() == "split" && saved["sizes"] is JsonArray sizes) node["sizes"] = sizes.DeepClone();
			if (node["kind"]?.GetValue<string>() == "area" && saved["fixed"]?.GetValue<bool>() == true) node["fixed"] = true;
		});
	}

	private static void Walk(JsonNode? node, Action<JsonObject> visit)
	{
		if (node is not JsonObject obj) return;
		visit(obj);
		if (obj["children"] is JsonArray children) foreach (var child in children) Walk(child, visit);
	}

	/// <summary>The view without what the user dragged, and that geometry on its own.</summary>
	private static (JsonNode Layout, JsonObject Geometry) TakeSizesOut(JsonNode view)
	{
		var layout = view.DeepClone();
		var geometry = new JsonObject();
		Walk(layout["root"], node =>
		{
			if (node["id"]?.GetValue<string>() is not { } nodeId) return;
			var entry = new JsonObject();
			if (node["kind"]?.GetValue<string>() == "split" && node["sizes"] is JsonArray sizes)
			{
				entry["sizes"] = sizes.DeepClone();
				node.Remove("sizes");
			}
			if (node["kind"]?.GetValue<string>() == "area" && node["fixed"]?.GetValue<bool>() == true)
			{
				node.Remove("fixed");
				entry["fixed"] = true;
			}
			if (entry.Count > 0) geometry[nodeId] = entry;
		});
		return (layout, geometry);
	}

	private static Dictionary<string, JsonNode> Read(string folder, Action<string, string> problem)
	{
		var views = new Dictionary<string, JsonNode>();
		if (!Directory.Exists(folder)) return views;
		foreach (var file in Directory.EnumerateFiles(folder, "*.json").Where(Workspace.IsVisible).Order())
		{
			var id = Path.GetFileNameWithoutExtension(file);
			try
			{
				if (!SnakeCase().IsMatch(id)) throw new InvalidOperationException("the file name must be a snake_case id");
				var node = StrictJson.Parse(ReadShared(file), Path.GetFileName(file), CommentHint) ?? throw new InvalidOperationException("the file is empty");
				Check(node);
				views[id] = node;
			}
			catch (Exception e) when (e is InvalidOperationException or JsonException or IOException)
			{
				problem(id, e.Message);
			}
		}
		return views;
	}

	private static void Check(JsonNode node)
	{
		if (node is not JsonObject obj) throw new InvalidOperationException("a view is a JSON object");
		var version = obj["version"]?.GetValue<int>() ?? 1;
		if (version > CurrentVersion)
			throw new InvalidOperationException($"the view has the format version {version}, but this LabOrchestra understands up to {CurrentVersion}: update LabOrchestra");
	}

	/// <summary>Writes a view (a new one or a replacement), atomically.</summary>
	public void Save(string id, JsonNode view)
	{
		if (!SnakeCase().IsMatch(id)) throw new ArgumentException($"view id '{id}' must be snake_case (lowercase letters, digits, underscores)");
		Check(view);
		var (layout, geometry) = TakeSizesOut(view);
		var text = layout.ToJsonString(WriteOptions) + "\n";
		if (text.Length > MaxBytes) throw new ArgumentException("the view is too large");
		lock (_gate)
		{
			var file = Path.Combine(_folder, id + ".json");
			if (_broken.TryGetValue(id, out var why)) throw new ArgumentException($"views/{id}.json is not saved over: it cannot be read ({why}). Fix or remove the file by hand first");
			if (File.Exists(file) && !_views.ContainsKey(id))
			{
				// a file that appeared since the last look (the watcher has not read it yet): saved over only if it is a view this server reads
				var found = Read(_folder, (_, _) => { }).ContainsKey(id);
				if (!found) throw new ArgumentException($"views/{id}.json is not saved over: it cannot be read. Fix or remove the file by hand first");
			}
			Directory.CreateDirectory(_folder);
			WriteAtomically(file, text);
			WriteGeometry(id, geometry);
			_views = new Dictionary<string, JsonNode>(_views) { [id] = view.DeepClone() };
			Changed?.Invoke(); // under the lock: calls run in parallel, and the last announcement must be the newest state
		}
	}

	/// <summary>Reads a file without keeping others from replacing it: <c>File.ReadAllText</c> does not allow a rename or delete of the file while it
	/// reads, so on Windows a save that comes just as the file watcher reads the previous one failed with "access denied". Even so, Windows keeps the
	/// name of a replaced file that is still open until the reader closes it, so the save retries (<see cref="FileReplace"/>).</summary>
	private static string ReadShared(string file)
	{
		using var stream = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
		using var reader = new StreamReader(stream);
		return reader.ReadToEnd();
	}

	private static void WriteAtomically(string file, string text)
	{
		var temporary = file + ".tmp";
		File.WriteAllText(temporary, text);
		FileReplace.Move(temporary, file);
	}

	/// <summary>Writes the geometry of a view (nothing is kept for a view without any); the entries of nodes that are gone go with the rewrite.
	/// A failure is logged and does not fail the save: the layout is more important than its sizes.</summary>
	private void WriteGeometry(string id, JsonObject geometry)
	{
		try
		{
			var file = Path.Combine(_sizesFolder, id + ".json");
			if (geometry.Count == 0)
			{
				File.Delete(file);
				return;
			}
			Directory.CreateDirectory(_sizesFolder);
			WriteAtomically(file, geometry.ToJsonString(StrictJson.Compact));
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException)
		{
			_log.LogWarning("The sizes of view '{Id}' were not saved: {Message}", id, e.Message);
		}
	}

	public void Delete(string id)
	{
		lock (_gate)
		{
			// a file that cannot be read is listed to clients, so it can be deleted (it is only never saved over)
			if (!_views.ContainsKey(id) && !_broken.ContainsKey(id)) throw new ArgumentException($"there is no view '{id}'");
			File.Delete(Path.Combine(_folder, id + ".json"));
			WriteGeometry(id, []);
			var next = new Dictionary<string, JsonNode>(_views);
			next.Remove(id);
			_views = next;
			var broken = new Dictionary<string, string>(_broken);
			broken.Remove(id);
			_broken = broken;
			Changed?.Invoke();
		}
	}

	public void Watch()
	{
		Directory.CreateDirectory(_folder);
		_watcher = new FileSystemWatcher(_folder, "*.json")
		{
			NotifyFilter = NotifyFilters.LastWrite | NotifyFilters.FileName | NotifyFilters.Size | NotifyFilters.CreationTime,
			EnableRaisingEvents = true,
		};
		FileSystemEventHandler onChange = (_, _) => _debounce = new Timer(_ => Reload(), null, 300, Timeout.Infinite);
		_watcher.Changed += onChange;
		_watcher.Created += onChange;
		_watcher.Deleted += onChange;
		_watcher.Renamed += (s, e) => onChange(s, e);
	}

	private void Reload()
	{
		lock (_gate)
		{
			var (next, broken) = Read();
			if (JsonSerializer.Serialize(next) == JsonSerializer.Serialize(_views) && JsonSerializer.Serialize(broken) == JsonSerializer.Serialize(_broken)) return; // our own write
			(_views, _broken) = (next, broken);
			_log.LogInformation("views changed: {Count} view(s)", next.Count);
			Changed?.Invoke();
		}
	}

	public void Dispose()
	{
		_watcher?.Dispose();
		_debounce?.Dispose();
	}
}
