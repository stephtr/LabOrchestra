using System.Text.Json;
using System.Text.RegularExpressions;

namespace LabOrchestra.Server.Drivers;

/// <summary>Labels and names for the channels of a device, filled in by the server's host for in-process devices (the Python worker does the
/// same for its devices, <c>_channels.py</c>: keep the two alike): a driver does nothing for them. The option <c>channel_names</c> of the device
/// in devices.json gives the labels ("RF out"): a list for the top-level <c>channels</c>, or an object from the path of a channel list to its
/// list. The name is made from the label every time (<c>rf_out</c>; scripts use it: <c>lab.laser.pump.set_power(0.05)</c>), never kept apart
/// from it, so that it follows the signal when the cables are swapped; it is unique within the device and none of its actions or members.
/// Without a label a channel is <c>channel_&lt;index&gt;</c> "Channel &lt;index&gt;" (<c>&lt;mount&gt;_&lt;index&gt;</c> in a mounted list).</summary>
public static partial class ChannelNames
{
	public const string Option = "channel_names";

	/// <summary>Positioners: true for a channel whose plus moves the wrong way on the screen (the same shape as <see cref="Option"/>, true or
	/// false per channel); the host marks it <c>is_inverted</c> in the state, the driver never sees it (<c>_channels.mark_inverted</c>).</summary>
	public const string InvertedOption = "inverted_channels";

	/// <summary>Sets <c>is_inverted: true</c> on the channels <see cref="InvertedOption"/> lists.</summary>
	public static void MarkInverted(Dictionary<string, object?> state, JsonElement? inverted)
	{
		var wanted = new Dictionary<string, JsonElement>();
		if (inverted is { ValueKind: JsonValueKind.Array } list) wanted["channels"] = list;
		else if (inverted is { ValueKind: JsonValueKind.Object } map)
			foreach (var p in map.EnumerateObject().Where(p => p.Value.ValueKind == JsonValueKind.Array)) wanted[p.Name] = p.Value;
		var lists = new List<(string Path, List<object?> Channels)>();
		Walk(state, "", lists);
		foreach (var (path, channels) in lists)
		{
			if (!wanted.TryGetValue(path, out var given)) continue;
			var flags = given.EnumerateArray().Select(e => e.ValueKind == JsonValueKind.True).ToList();
			for (var i = 0; i < channels.Count && i < flags.Count; i++)
				if (flags[i]) ((Dictionary<string, object?>)channels[i]!)["is_inverted"] = true;
		}
	}

	/// <summary>What a device has in a script besides its actions (<c>lab.&lt;device&gt;.&lt;this&gt;</c>).</summary>
	/// <summary>What a part (<c>lab.osc.generator.x</c>) and a channel (<c>lab.osc.photodiode.x</c>) have in a script: no action may be called
	/// like that (<see cref="DriverSchema.Actions"/>). The same lists as the Python package's.</summary>
	public static readonly HashSet<string> PartMembers = ["state", "channels", "call", "wait_for"];
	public static readonly HashSet<string> ChannelMembers = ["name", "label", "index", "state", "call", "wait_for"];

	public static readonly HashSet<string> DeviceMembers = ["id", "state", "status", "schema", "changed", "error", "call", "channels", "wait_for", "wait_ready", "restart", "get_logs"];

	[GeneratedRegex("[a-z0-9]+")]
	private static partial Regex Word();

	[GeneratedRegex("^[a-z][a-z0-9]*(_[a-z0-9]+)*$")]
	private static partial Regex SnakeCase();

	/// <summary>The name of a label: "Fore vacuum" -> "fore_vacuum", "N₂ line" -> "n2_line", "Kühler" -> "kuhler", "1st" -> "channel_1st"; "" when nothing is left.</summary>
	public static string Snake(string text)
	{
		var folded = new string(text.Normalize(System.Text.NormalizationForm.FormKD).Where(char.IsAscii).ToArray());
		var name = string.Join("_", Word().Matches(folded.ToLowerInvariant()).Select(m => m.Value));
		return name.Length > 0 && char.IsDigit(name[0]) ? "channel_" + name : name;
	}

	/// <summary>"channel_0" -> "Channel 0".</summary>
	public static string Humanize(string name)
	{
		var text = name.Replace('_', ' ');
		return text.Length == 0 ? text : char.ToUpperInvariant(text[0]) + text[1..];
	}

	/// <summary>The label of a text given: as typed, except a snake_case name, which reads as words ("pump" -> "Pump").</summary>
	public static string LabelOf(string text) => SnakeCase().IsMatch(text.Trim()) ? Humanize(text.Trim()) : text.Trim();

	public static string DefaultName(string path, int index) =>
		path == "channels" ? $"channel_{index}" : $"{Snake(path[..path.LastIndexOf('.')].Replace('.', '_'))}_{index}";

	/// <summary>Names every channel of the state in place; returns what was wrong with the names given (for the log).</summary>
	public static List<string> Apply(Dictionary<string, object?> state, JsonElement? names, IEnumerable<string>? actions = null)
	{
		var wanted = new Dictionary<string, List<string>>();
		if (names is { ValueKind: JsonValueKind.Array } list) wanted["channels"] = Texts(list);
		else if (names is { ValueKind: JsonValueKind.Object } map)
			foreach (var p in map.EnumerateObject().Where(p => p.Value.ValueKind == JsonValueKind.Array)) wanted[p.Name] = Texts(p.Value);
		var lists = new List<(string Path, List<object?> Channels)>();
		Walk(state, "", lists);
		// a mounted profile's list is a member too (lab.osc.generator[0])
		var members = new HashSet<string>(DeviceMembers.Concat(lists.Where(l => l.Path != "channels").Select(l => l.Path[..^".channels".Length].Replace('.', '_'))));
		var reserved = new HashSet<string>(members);
		// an action of a part (generator.set_on) reserves its mount and its own name (lab.osc.generator.set_on is the action, never a channel)
		if (actions is not null) reserved.UnionWith(actions.SelectMany(a => new[] { a.Split('.')[0], a.Split('.')[^1] }));
		var used = new HashSet<string>(lists.SelectMany(l => Enumerable.Range(0, l.Channels.Count).Select(i => DefaultName(l.Path, i))));
		var problems = new List<string>();
		foreach (var (path, channels) in lists)
		{
			wanted.TryGetValue(path, out var given);
			for (var i = 0; i < channels.Count; i++)
			{
				var name = DefaultName(path, i);
				var label = Humanize(name);
				var raw = given is not null && i < given.Count ? given[i] : "";
				if (raw.Trim().Length > 0)
				{
					var wish = Snake(raw);
					if (wish.Length == 0) problems.Add($"the channel '{raw}' ({path}[{i}]) has no letters or digits for its name in scripts");
					else if (reserved.Contains(wish)) problems.Add($"the channel '{raw}' ({path}[{i}]) would be '{wish}' in scripts, which is also {(members.Contains(wish) ? "a member" : "an action")} of the device: choose another");
					else if (used.Contains(wish) && wish != name) problems.Add($"the channel '{raw}' ({path}[{i}]) would be '{wish}' in scripts, like another channel: the names must differ within a device");
					else { used.Remove(name); name = wish; label = LabelOf(raw); used.Add(name); }
				}
				var channel = (Dictionary<string, object?>)channels[i]!;
				channel["name"] = name;
				channel["label"] = label;
			}
		}
		return problems;
	}

	private static List<string> Texts(JsonElement list) =>
		list.EnumerateArray().Select(e => e.ValueKind == JsonValueKind.String ? e.GetString() ?? "" : e.ValueKind == JsonValueKind.Null ? "" : e.ToString()).ToList();

	private static void Walk(Dictionary<string, object?> node, string path, List<(string, List<object?>)> lists)
	{
		foreach (var (key, value) in node)
		{
			var here = path.Length == 0 ? key : $"{path}.{key}";
			if (key == "channels" && value is List<object?> channels && channels.Count > 0 && channels.All(c => c is Dictionary<string, object?>)) lists.Add((here, channels));
			else if (value is Dictionary<string, object?> child) Walk(child, here, lists);
		}
	}
}
