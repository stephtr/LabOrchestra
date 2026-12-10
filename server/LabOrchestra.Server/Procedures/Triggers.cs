using System.Globalization;
using System.IO.Enumeration;

namespace LabOrchestra.Server.Procedures;

/// <summary><c>@procedure(on=..., when={...})</c>: whether an event is one the procedure asked for. All conditions that are given must hold; a list
/// means any of its values. <c>tags</c> (each named tag of the recording has that value), <c>name</c> (the recording's name, <c>*</c> and
/// <c>?</c> as wildcards, case ignored), <c>procedure</c> and <c>preset</c> (of the run that made the recording), <c>device</c>
/// (of a <c>device.error</c>). An unknown condition matches nothing (the decorator refuses it already; a newer file on an older server must not
/// start where it should not).</summary>
public static class Triggers
{
	public static bool Matches(Dictionary<string, object?> when, Dictionary<string, object?> data)
	{
		var run = data.GetValueOrDefault("run") as Dictionary<string, object?>;
		foreach (var (key, wanted) in when)
		{
			var ok = key switch
			{
				"tags" => wanted is Dictionary<string, object?> tags && data.GetValueOrDefault("tags") is Dictionary<string, object?> have
					&& tags.All(t => have.TryGetValue(t.Key, out var value) && AnyOf(t.Value, w => Same(w, value))),
				"name" => data.GetValueOrDefault("name") is string name && AnyOf(wanted, w => w is string pattern && FileSystemName.MatchesSimpleExpression(pattern, name, ignoreCase: true)),
				"procedure" => run?.GetValueOrDefault("procedure") is string procedure && AnyOf(wanted, w => w as string == procedure),
				"preset" => run?.GetValueOrDefault("preset") is string preset && AnyOf(wanted, w => w as string == preset),
				"device" => data.GetValueOrDefault("device") is string device && AnyOf(wanted, w => w as string == device),
				_ => false,
			};
			if (!ok) return false;
		}
		return true;
	}

	private static bool AnyOf(object? wanted, Func<object?, bool> test) => wanted is List<object?> list ? list.Any(test) : test(wanted);

	/// <summary>Equal as JSON values: numbers by value (a tag 42 equals 42.0), texts exactly, booleans.</summary>
	private static bool Same(object? a, object? b)
	{
		if (a is null || b is null) return a is null && b is null;
		if (a is bool || b is bool) return a is bool x && b is bool y && x == y;
		if (a is string || b is string) return a is string s && b is string t && s == t;
		try { return Convert.ToDouble(a, CultureInfo.InvariantCulture) == Convert.ToDouble(b, CultureInfo.InvariantCulture); }
		catch (Exception e) when (e is InvalidCastException or FormatException) { return false; }
	}
}
