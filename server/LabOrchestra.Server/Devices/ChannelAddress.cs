using System.Collections;
using LabOrchestra.Server.Hubs;
using Microsoft.AspNetCore.SignalR;

namespace LabOrchestra.Server.Devices;

/// <summary>The channel of a call is part of its address, not one of its arguments: <c>lab.laser.pump.set_power(0.05)</c>, or
/// <c>lab.laser.set_power(0.05)</c> on a device with one channel. A driver still declares <c>set_power(channel, power)</c> (an action whose
/// first parameter is <c>channel</c> is a channel action); this puts the index of the channel in front of the arguments before the call goes
/// to the device. The channel is an index or a name; which list it counts in is the one of the action's owner: a part's actions
/// (<c>generator.set_frequency</c>) address its <c>generator.channels</c>, the device's own the top-level <c>channels</c>.
/// Nothing is guessed: without a channel the device must have exactly one and the call takes exactly the required arguments, so a call that
/// still passes the channel as its first argument always has one too many and is refused with what to write instead.</summary>
public static class ChannelAddress
{
	/// <summary>True for an action of one channel: the schema's <c>of_channel</c> flag (a worker pinned to an older <c>laborchestra</c> does not send
	/// it: then the first parameter is looked at, as the flag is computed).</summary>
	public static bool OfChannel(IDictionary action) =>
		action.Contains("of_channel") ? action["of_channel"] is true
			: (action["params"] as IList)?.OfType<IDictionary>().FirstOrDefault()?["name"] as string == "channel";

	/// <summary>The arguments as the device's action takes them, or a <see cref="HubException"/> that says what is wrong.</summary>
	public static object?[] Resolve(DeviceRegistry registry, string device, string action, object? channel, object?[] args)
	{
		var (parameters, lists, listOf, ofChannel) = registry.Read(device, e => Describe(e, action));
		if (parameters is null) // unknown action (the device says so) or no schema yet
			return channel is null ? args : throw Error("ValueError", $"Device '{device}' has no action '{action}' to call on a channel");
		var isChannelAction = ofChannel;
		if (!isChannelAction)
		{
			if (channel is not null) throw Error("ValueError", $"{device}.{action} is not an action of a channel");
			return args;
		}
		var rest = parameters.Skip(1).Select(p => p.Name).ToList();
		if (args.Length > rest.Count)
			throw Error("TypeError", $"{device}.{action} takes {Count(rest)}, {args.Length} given. The channel is not an argument: "
				+ $"call it on the channel ({OnChannel(device, action)}), or without one where there is only one channel");
		// without a channel a call takes exactly the required arguments: a call that passes the channel first (set_power(0, 0.05)) always has
		// at least one more than those, so it can never be taken for one that uses an optional argument (calibrate(channel, pressure=0): is
		// calibrate(0) channel 0, or pressure 0 on the only channel?). By the number of arguments alone, never by their values.
		var required = parameters.Skip(1).Where(p => p.Required).Select(p => p.Name).ToList();
		if (channel is null && args.Length > required.Count)
			throw Error("TypeError", $"{device}.{action} takes {Count(required)} when no channel is named, {args.Length} given. The channel is not an "
				+ $"argument: to pass {string.Join(", ", rest.Skip(required.Count))} too, call it on the channel ({OnChannel(device, action)})");
		var names = lists!.GetValueOrDefault(listOf!);
		// an action whose channel may be left out (the Elliptec's stop(channel=None) stops every stage) gets the driver's default
		if (channel is null && !parameters[0].Required && names is not { Count: 1 }) return [null, .. args];
		return [Index(device, action, channel, listOf, names, lists!), .. args];
	}

	private static (List<(string Name, bool Required)>? Parameters, Dictionary<string, List<string>>? Lists, string? ListOf, bool OfChannel) Describe(DeviceEntry entry, string action)
	{
		if (entry.Schema is not Dictionary<string, object?> schema) return (null, null, null, false);
		var spec = (schema.GetValueOrDefault("actions") as IList)?.OfType<IDictionary>().FirstOrDefault(a => a["name"] as string == action);
		if (spec is null) return (null, null, null, false);
		var parameters = (spec["params"] as IList)?.OfType<IDictionary>().Select(p => (p["name"] as string ?? "", p["required"] is not false)).ToList() ?? [];
		var lists = entry.State is null ? new Dictionary<string, List<string>>() : Lists(entry.State);
		return (parameters, lists, ListOf(action), OfChannel(spec));
	}

	/// <summary>Every list of channels in a state by its path ("channels", "generator.channels"), with the names of its channels.</summary>
	internal static Dictionary<string, List<string>> Lists(Dictionary<string, object?> state)
	{
		var lists = new Dictionary<string, List<string>>();
		Collect(state, "", lists);
		return lists;
	}

	/// <summary>The path of the channel list an action addresses: its part's (<c>generator.set_frequency</c>: <c>generator.channels</c>), else
	/// the device's own <c>channels</c>.</summary>
	internal static string ListOf(string action)
	{
		var dot = action.LastIndexOf('.');
		return dot < 0 ? "channels" : $"{action[..dot]}.channels";
	}

	private static void Collect(Dictionary<string, object?> node, string path, Dictionary<string, List<string>> lists)
	{
		foreach (var (key, value) in node)
		{
			var here = path.Length == 0 ? key : $"{path}.{key}";
			if (key == "channels" && value is IList channels && channels.Count > 0 && channels.Cast<object?>().All(c => c is IDictionary))
				lists[here] = channels.Cast<IDictionary>().Select(c => c["name"] as string ?? "").ToList();
			else if (value is Dictionary<string, object?> child) Collect(child, here, lists);
		}
	}

	private static int Index(string device, string action, object? channel, string? listOf, List<string>? names, Dictionary<string, List<string>> lists)
	{
		if (channel is null)
		{
			if (names is null)
				throw Error("ValueError", lists.Count == 0 ? $"{device}.{action} needs a channel, and the device has no channels to choose from yet"
					: $"{device}.{action} needs a channel, and " + (listOf == "channels" ? $"{device} has no channels of its own" : $"part {listOf![..^".channels".Length]} of {device} has no channels")
					+ $" (its lists: {string.Join(", ", lists.Keys.Select(k => k == "channels" ? k : k[..^".channels".Length]))})");
			if (names.Count == 1) return 0;
			throw Error("ValueError", $"{device} has {names.Count} channels ({string.Join(", ", names)}): say which, lab.{device}.{names[0]}.{action[(action.LastIndexOf('.') + 1)..]}(...)");
		}
		if (channel is string name)
		{
			if (names is not null && names.IndexOf(name) is var found and >= 0) return found;
			var elsewhere = lists.Where(l => l.Key != listOf && l.Value.Contains(name)).Select(l => l.Key).FirstOrDefault();
			if (elsewhere is not null) throw Error("ValueError", $"{name} is a channel of {device}'s {elsewhere}, which {action} does not address");
			throw Error("ValueError", $"{device} has no channel '{name}'" + (names is null ? "" : $" (channels: {string.Join(", ", names)})"));
		}
		var index = channel switch
		{
			int i => i, long l => (int)l, short s => s, byte b => b, sbyte sb => sb, ushort us => us, uint ui => (int)ui, ulong ul => (int)ul,
			double d when d == Math.Floor(d) => (int)d, float f when f == MathF.Floor(f) => (int)f,
			_ => throw Error("TypeError", $"A channel is an index or a name, not {channel}"),
		};
		if (names is not null && (index < 0 || index >= names.Count))
			throw Error("ValueError", $"{device} has {names.Count} channel{(names.Count == 1 ? "" : "s")} ({string.Join(", ", names)}), no channel {index}");
		return index;
	}

	/// <summary>How a script calls an action on a channel: of the device (lab.laser[0].set_power(...)) or of a part (lab.osc.generator[0].set_frequency(...)).</summary>
	private static string OnChannel(string device, string action)
	{
		var dot = action.LastIndexOf('.');
		var owner = dot < 0 ? $"lab.{device}" : $"lab.{device}.{action[..dot]}";
		return $"{owner}[0].{action[(dot + 1)..]}(...) or {owner}.<channel name>.{action[(dot + 1)..]}(...)";
	}

	private static string Count(List<string> parameters) =>
		parameters.Count == 0 ? "no arguments" : $"{parameters.Count} argument{(parameters.Count == 1 ? "" : "s")} ({string.Join(", ", parameters)})";

	private static HubException Error(string type, string message) => new(Errors.Json(type, message));
}
