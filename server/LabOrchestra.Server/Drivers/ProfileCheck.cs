using System.Text.Json;

namespace LabOrchestra.Server.Drivers;

/// <summary>Checks the state and the actions of a C# device against the profiles it claims, as the Python worker does for Python devices
/// (the same rules: <c>Builtin/profiles.json</c> is derived from the Python classes by <c>docs/gen/generate.py</c>). Extra fields and actions
/// are fine. The rules that need code (<c>validate</c> of a profile, such as the unit of a position that follows its type) are not checked
/// here: a report is a hint for the author, and the device keeps running either way.</summary>
public static class ProfileCheck
{
	private static readonly Lazy<JsonElement> Profiles = new(() =>
	{
		var file = Path.Combine(AppContext.BaseDirectory, "builtin", "profiles.json");
		return File.Exists(file) ? JsonDocument.Parse(File.ReadAllText(file)).RootElement.GetProperty("profiles").Clone() : default;
	});

	/// <summary>The state description of a profile (field -> {type, nullable, items, fields}), for the generated types; null when unknown.</summary>
	public static JsonElement? StateOf(string profile) =>
		Profiles.Value.ValueKind == JsonValueKind.Object && Profiles.Value.TryGetProperty(profile, out var p) && p.TryGetProperty("state", out var state) ? state : null;

	/// <summary>The names of the actions of a profile (empty when unknown).</summary>
	public static IReadOnlySet<string> ActionsOf(string profile) =>
		Profiles.Value.ValueKind == JsonValueKind.Object && Profiles.Value.TryGetProperty(profile, out var p)
			? p.GetProperty("actions").EnumerateArray().Select(a => a.GetProperty("name").GetString()!).ToHashSet()
			: new HashSet<string>();

	/// <summary>Problems of a device's state (already in wire form, snake_case) and actions against its profiles; empty when it conforms.
	/// A profile with a mount (<c>at</c>, a part of the device) is checked against the state at its mount and the actions <c>at.x</c>; one
	/// without against the whole state and the actions without a dot.</summary>
	public static List<string> Check(IEnumerable<(string Name, string? At)> claimed, IDictionary<string, object?> state, IEnumerable<string> actionNames, Func<string, IReadOnlyList<string>> parameterNames)
	{
		var problems = new List<string>();
		if (Profiles.Value.ValueKind != JsonValueKind.Object) return problems;
		var allActions = actionNames.ToList();
		foreach (var (profileName, at) in claimed)
		{
			if (!Profiles.Value.TryGetProperty(profileName, out var profile)) { problems.Add($"{profileName}: there is no such profile"); continue; }
			var prefix = at is null ? "" : at + ".";
			var actions = at is null ? allActions.Where(a => !a.Contains('.')).ToHashSet() : allActions.Where(a => a.StartsWith(prefix, StringComparison.Ordinal)).Select(a => a[prefix.Length..]).ToHashSet();
			var part = state;
			if (at is not null)
			{
				if (!state.TryGetValue(at, out var mountedValue) || mountedValue is not IDictionary<string, object?> mounted) { problems.Add($"{profileName}: {at} is missing"); part = null!; }
				else part = mounted;
			}
			if (part is not null)
				foreach (var field in profile.GetProperty("state").EnumerateObject())
				{
					if (!part.TryGetValue(field.Name, out var value))
					{
						// a capability the driver may leave out (the schema says "optional")
						if (!(field.Value.TryGetProperty("optional", out var optionalField) && optionalField.GetBoolean())) problems.Add($"{profileName}: {prefix}{field.Name} is missing");
					}
					else foreach (var problem in CheckValue(value, field.Value, prefix + field.Name)) problems.Add($"{profileName}: {problem}");
				}
			foreach (var action in profile.GetProperty("actions").EnumerateArray())
			{
				var name = action.GetProperty("name").GetString()!;
				if (!actions.Contains(name))
				{
					if (!action.GetProperty("optional").GetBoolean()) problems.Add($"{profileName}: the action {prefix}{name} is missing");
					continue;
				}
				var have = parameterNames(prefix + name);
				var i = 0;
				foreach (var parameter in action.GetProperty("params").EnumerateArray())
				{
					var wanted = parameter.GetProperty("name").GetString();
					if (i >= have.Count || have[i] != wanted) { problems.Add($"{profileName}: {prefix}{name}: parameter {i + 1} must be called '{wanted}'"); break; }
					i++;
				}
			}
		}
		return problems;
	}

	private static IEnumerable<string> CheckValue(object? value, JsonElement type, string path)
	{
		var nullable = type.TryGetProperty("nullable", out var n) && n.GetBoolean();
		if (value is null) { if (!nullable) yield return $"{path} must not be null"; yield break; }
		switch (type.GetProperty("type").GetString())
		{
			case "json": break;
			case "bool": if (value is not bool) yield return $"{path} must be bool, got {Name(value)}"; break;
			case "int": if (value is not (int or long or short or byte)) yield return $"{path} must be int, got {Name(value)}"; break;
			case "float": if (value is not (int or long or short or byte or float or double or decimal)) yield return $"{path} must be float, got {Name(value)}"; break;
			case "str": if (value is not string) yield return $"{path} must be str, got {Name(value)}"; break;
			case "enum":
				var allowed = type.GetProperty("values").EnumerateArray().Select(v => v.ToString()).ToList();
				if (value is not string text || !allowed.Contains(text)) yield return $"{path} is {value}, expected one of [{string.Join(", ", allowed)}]";
				break;
			case "list":
				if (value is not System.Collections.IList list) { yield return $"{path} must be a list, got {Name(value)}"; break; }
				for (var i = 0; i < list.Count; i++)
					foreach (var problem in CheckValue(list[i], type.GetProperty("items"), $"{path}[{i}]")) yield return problem;
				break;
			case "object":
				if (value is not IDictionary<string, object?> map) { yield return $"{path} must be an object, got {Name(value)}"; break; }
				foreach (var field in type.GetProperty("fields").EnumerateObject())
				{
					if (!map.TryGetValue(field.Name, out var sub)) { if (field.Value.GetProperty("required").GetBoolean()) yield return $"{path}.{field.Name} is missing"; }
					else foreach (var problem in CheckValue(sub, field.Value, $"{path}.{field.Name}")) yield return problem;
				}
				break;
		}
	}

	private static string Name(object value) => value.GetType().Name;
}
