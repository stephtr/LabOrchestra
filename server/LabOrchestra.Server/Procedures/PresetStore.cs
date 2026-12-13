using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace LabOrchestra.Server.Procedures;

/// <summary>A saved set of parameters for a procedure, started with one click.</summary>
public sealed record Preset(string Id, string Title, string Procedure, JsonObject Params, bool BuiltIn);

/// <summary>Presets: the ones that ship with LabOrchestra (Builtin/presets.json) and those of the workspace (<c>presets.json</c>, written by the UI and
/// readable by hand and git). A workspace entry with the id of a shipped one replaces it; <c>{"hidden": true}</c> removes it from the list.
/// The file is plain JSON (no comments), its ids follow the rule of device and view ids, and an entry has only the keys of <see cref="EntryKeys"/>:
/// a file that breaks this is reported and never overwritten.</summary>
public sealed partial class PresetStore(string workspace)
{
	public const int CurrentVersion = 1;
	public static readonly string[] FileKeys = ["version", "presets"];
	public static readonly string[] EntryKeys = ["title", "procedure", "params", "hidden"];
	private readonly object _lock = new();

	public string File => Path.Combine(workspace, "presets.json");
	private static string BuiltInFile => Path.Combine(AppContext.BaseDirectory, "builtin", "presets.json");

	[GeneratedRegex("^[a-z][a-z0-9]*(_[a-z0-9]+)*$")]
	private static partial Regex ValidId();

	private static JsonObject ReadEntries(string file)
	{
		if (!System.IO.File.Exists(file)) return new JsonObject();
		var root = StrictJson.Parse(System.IO.File.ReadAllText(file), file, "describe a preset in its \"title\" instead");
		if (root is not JsonObject o || o["presets"] is not (null or JsonObject)) throw new InvalidOperationException($"{file} is not valid: it needs an object \"presets\"");
		if (o["version"] is JsonValue v && v.TryGetValue<int>(out var version) && version > CurrentVersion)
			throw new InvalidOperationException($"{file} has the format version {version}, but this LabOrchestra understands up to {CurrentVersion}: update LabOrchestra");
		Known(o, FileKeys, file);
		var entries = o["presets"] as JsonObject ?? new JsonObject();
		foreach (var (id, entry) in entries)
		{
			if (!ValidId().IsMatch(id)) throw new InvalidOperationException($"{file}: the preset id '{id}' must be snake_case and start with a letter (lowercase letters, digits, underscores)");
			if (entry is not JsonObject fields) throw new InvalidOperationException($"{file}: the preset '{id}' is not an object such as {{\"title\": ..., \"procedure\": ..., \"params\": {{...}}}}");
			Known(fields, EntryKeys, $"{file}: the preset '{id}'");
		}
		return entries;
	}

	/// <summary>Refuses a key that is not among <paramref name="allowed"/> (names are case-sensitive): the next save would drop it.</summary>
	private static void Known(JsonObject obj, string[] allowed, string where)
	{
		foreach (var (key, _) in obj)
			if (!allowed.Contains(key, StringComparer.Ordinal))
				throw new InvalidOperationException($"{where} has the key \"{key}\", which presets.json does not know (names are case-sensitive): the keys are {string.Join(", ", allowed)}");
	}

	/// <summary>All presets, and why the workspace's file could not be used (then only the shipped ones are listed).</summary>
	public (List<Preset> Presets, string? Problem) List()
	{
		var all = new Dictionary<string, Preset>();
		var order = new List<string>();
		string? problem = null;
		void Take(JsonObject entries, bool builtIn)
		{
			foreach (var (id, node) in entries)
			{
				if (node is not JsonObject entry) continue;
				if (entry["hidden"] is JsonValue h && h.TryGetValue<bool>(out var hidden) && hidden) { all.Remove(id); continue; }
				if (entry["procedure"]?.GetValueKind() != JsonValueKind.String) continue;
				if (!all.ContainsKey(id)) order.Add(id);
				var title = entry["title"]?.GetValueKind() == JsonValueKind.String ? entry["title"]!.GetValue<string>() : id.Replace('_', ' ');
				all[id] = new Preset(id, title, entry["procedure"]!.GetValue<string>(), (entry["params"] as JsonObject)?.DeepClone() as JsonObject ?? new JsonObject(), builtIn);
			}
		}
		Take(ReadEntries(BuiltInFile), builtIn: true);
		lock (_lock)
		{
			try { Take(ReadEntries(File), builtIn: false); }
			catch (Exception e) when (e is InvalidOperationException or IOException or UnauthorizedAccessException) { problem = e.Message; }
		}
		return (order.Distinct().Where(all.ContainsKey).Select(id => all[id]).ToList(), problem);
	}

	private void Change(Action<JsonObject> change)
	{
		lock (_lock)
		{
			var entries = ReadEntries(File); // a broken file is not overwritten: this throws
			change(entries);
			var root = new JsonObject { ["version"] = CurrentVersion, ["presets"] = entries.DeepClone() };
			var temporary = File + ".tmp";
			System.IO.File.WriteAllText(temporary, root.ToJsonString(StrictJson.Indented) + "\n");
			System.IO.File.Move(temporary, File, overwrite: true);
		}
	}

	public void Save(string id, string title, string procedure, JsonObject parameters)
	{
		if (!ValidId().IsMatch(id) || id.Length > 80) throw new ArgumentException($"A preset id is snake_case and starts with a letter (lowercase letters, digits, underscores), got '{id}'");
		if (string.IsNullOrWhiteSpace(title) || title.Length > 80) throw new ArgumentException("A preset needs a title of at most 80 characters");
		Change(entries => entries[id] = new JsonObject { ["title"] = title.Trim(), ["procedure"] = procedure, ["params"] = parameters.DeepClone() });
	}

	public void Delete(string id)
	{
		var found = List().Presets.FirstOrDefault(p => p.Id == id) ?? throw new ArgumentException($"There is no preset '{id}'");
		var shipped = ReadEntries(BuiltInFile).ContainsKey(found.Id);
		Change(entries =>
		{
			if (shipped) entries[id] = new JsonObject { ["hidden"] = true };
			else entries.Remove(id);
		});
	}
}
