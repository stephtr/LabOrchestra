using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace LabOrchestra.Server.Recording;

/// <summary>The tags that recordings and snapshots were given (by the record bar, a script or a procedure), kept in <c>recording_tags.json</c> in
/// the data folder: per key how often and when it was used, whether its values were numbers, and the text values with their counts. The record
/// bar suggests keys by use and, for a key with text values, the values used most. Numbers are not suggested (a peak frequency differs each time).</summary>
public sealed class TagUsage(string file, ILogger log)
{
	private const int MaxKeys = 200, MaxValues = 30;
	private readonly object _gate = new();
	private JsonObject? _data;

	private JsonObject Data()
	{
		if (_data is not null) return _data;
		try { _data = File.Exists(file) ? JsonNode.Parse(File.ReadAllText(file)) as JsonObject : null; }
		catch (Exception e) when (e is JsonException or IOException) { log.LogWarning("{File} cannot be read, the tag suggestions start anew: {Message}", file, e.Message); }
		return _data ??= [];
	}

	public void Add(Dictionary<string, object?>? tags, Dictionary<string, object?>? units = null)
	{
		if (tags is null || tags.Count == 0) return;
		lock (_gate)
		{
			var data = Data();
			var now = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
			foreach (var (key, value) in tags)
			{
				if (data[key] is not JsonObject entry) data[key] = entry = new JsonObject { ["count"] = 0, ["numbers"] = 0, ["values"] = new JsonObject() };
				entry["count"] = (entry["count"]?.GetValue<int>() ?? 0) + 1;
				entry["last"] = now;
				if (units?.GetValueOrDefault(key) is string unit) entry["unit"] = unit; // the last one, offered with the key
				else if (value is not null && value is not string) entry.Remove("unit");
				if (value is sbyte or byte or short or ushort or int or uint or long or ulong or float or double or decimal) entry["numbers"] = (entry["numbers"]?.GetValue<int>() ?? 0) + 1;
				else if (value is string or bool)
				{
					var text = value is bool b ? (b ? "true" : "false") : (string)value;
					var values = entry["values"] as JsonObject ?? [];
					entry["values"] = values;
					values[text] = (values[text]?.GetValue<int>() ?? 0) + 1;
					if (values.Count > MaxValues) values.Remove(values.OrderBy(v => v.Value!.GetValue<int>()).First().Key); // the rarest goes
				}
			}
			while (data.Count > MaxKeys) data.Remove(data.OrderBy(k => k.Value?["last"]?.GetValue<long>() ?? 0).First().Key); // the longest unused goes
			try
			{
				File.WriteAllText(file + ".tmp", data.ToJsonString(), new UTF8Encoding(false));
				File.Move(file + ".tmp", file, overwrite: true);
			}
			catch (IOException e) { log.LogWarning("{File} could not be written: {Message}", file, e.Message); }
		}
	}

	/// <summary><c>[{key, count, numeric, unit (the last one typed), values: [most used first]}]</c>, keys by use (and the last use when equal).</summary>
	public List<Dictionary<string, object?>> Suggestions()
	{
		lock (_gate)
			return Data()
				.Where(k => k.Value is JsonObject)
				.Select(k => (Key: k.Key, Entry: (JsonObject)k.Value!))
				.OrderByDescending(k => k.Entry["count"]?.GetValue<int>() ?? 0).ThenByDescending(k => k.Entry["last"]?.GetValue<long>() ?? 0)
				.Select(k => new Dictionary<string, object?>
				{
					["key"] = k.Key,
					["count"] = k.Entry["count"]?.GetValue<int>() ?? 0,
					// mostly numbers: a field for a number, no list of values
					["numeric"] = (k.Entry["numbers"]?.GetValue<int>() ?? 0) * 2 > (k.Entry["count"]?.GetValue<int>() ?? 0),
					["unit"] = k.Entry["unit"]?.GetValue<string>(),
					["values"] = (k.Entry["values"] as JsonObject ?? []).OrderByDescending(v => v.Value!.GetValue<int>()).Select(v => (object?)v.Key).ToList(),
				})
				.ToList();
	}
}
