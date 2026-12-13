namespace LabOrchestra.Server.Recording;

/// <summary>
/// What a change of a device's state becomes in a recording's <c>events.jsonl</c>: one line per field that changed, with the field's full
/// path (<c>channels.1.pressure</c>), never a nested object, so that a reader needs no patch rules: a <c>value</c> line sets the field (an
/// index one past the end of a list appends), a <c>removed</c> line takes it away (list elements from the end). A value is a number, text,
/// true/false, null, a list of plain values (an oscilloscope's ranges) or an empty list or object: a new object or list is written as an empty
/// one first, then its fields, so that a reader never has to guess whether <c>x.0</c> is in a list or an object. A list of plain values is
/// always written whole, also when one element changed, so that a field has one name. Works on the state as the file has it so far, which it
/// keeps up to date.
/// </summary>
public static class EventLines
{
	public readonly record struct Line(bool Removed, string Field, object? Value);

	/// <summary>The lines of a patch (<c>{"set": {...}, "del": [...]}</c>), applied to <paramref name="state"/>.</summary>
	public static List<Line> Patch(Dictionary<string, object?> state, Dictionary<string, object?> patch)
	{
		var lines = new List<Line>();
		var lists = new List<(string Path, object? Old)>(); // lists of plain values that the patch changes an element of: written whole, once
		bool InPlainList(string path)
		{
			for (var cut = path.IndexOf('.'); cut >= 0; cut = path.IndexOf('.', cut + 1))
			{
				if (!TryGet(state, path[..cut], out var value) || value is not List<object?> list || Structured(list)) continue;
				if (!lists.Any(l => l.Path == path[..cut])) lists.Add((path[..cut], Plain.Clone(list)));
				return true;
			}
			return false;
		}
		if (patch.TryGetValue("del", out var deletions) && deletions is List<object?> paths)
			foreach (var path in paths.Select(p => p?.ToString() ?? ""))
			{
				var whole = InPlainList(path);
				if (Remove(state, path) && !whole) lines.Add(new(true, path, null));
			}
		if (patch.TryGetValue("set", out var assignments) && assignments is Dictionary<string, object?> sets)
			foreach (var (path, value) in sets)
			{
				if (!InPlainList(path))
				{
					var exists = TryGet(state, path, out var old);
					Diff(old, exists, value, path, lines);
				}
				Set(state, path, Plain.Clone(value));
			}
		foreach (var (path, old) in lists)
			if (TryGet(state, path, out var now)) Diff(old, true, Plain.Clone(now), path, lines);
		return lines;
	}

	/// <summary>The lines that say a whole state (at the start of a recording, so that the events file needs no header to be read).</summary>
	public static List<Line> Whole(Dictionary<string, object?> state)
	{
		var lines = new List<Line>();
		DiffMap(new(), state, "", lines);
		return lines;
	}

	/// <summary>The lines that turn <paramref name="state"/> into <paramref name="now"/> (a device that registered again), applied.</summary>
	public static List<Line> Replace(Dictionary<string, object?> state, Dictionary<string, object?> now)
	{
		var lines = new List<Line>();
		DiffMap(state, now, "", lines);
		state.Clear();
		foreach (var (key, value) in now) state[key] = Plain.Clone(value);
		return lines;
	}

	private static string Child(string path, string key) => path.Length == 0 ? key : $"{path}.{key}";

	private static bool IsContainer(object? value) => value is Dictionary<string, object?> or List<object?>;

	/// <summary>An object with fields, or a list with an object or list in it: written field by field, not as one value.</summary>
	private static bool Structured(object? value) =>
		value is Dictionary<string, object?> { Count: > 0 } || value is List<object?> list && list.Any(IsContainer);

	private static void DiffMap(Dictionary<string, object?> old, Dictionary<string, object?> now, string path, List<Line> lines)
	{
		foreach (var key in old.Keys.Where(k => !now.ContainsKey(k)).Order(StringComparer.Ordinal).ToList()) lines.Add(new(true, Child(path, key), null));
		foreach (var (key, value) in now) Diff(old.TryGetValue(key, out var before) ? before : null, old.ContainsKey(key), value, Child(path, key), lines);
	}

	private static void Diff(object? old, bool exists, object? now, string path, List<Line> lines)
	{
		if (now is Dictionary<string, object?> { Count: > 0 } map)
		{
			if (old is Dictionary<string, object?> before) DiffMap(before, map, path, lines);
			else
			{
				lines.Add(new(false, path, new Dictionary<string, object?>())); // new, or was a value or a list: an empty object first
				foreach (var (key, value) in map) Diff(null, false, value, Child(path, key), lines);
			}
			return;
		}
		if (now is List<object?> list && Structured(list))
		{
			if (old is List<object?> previous && Structured(previous))
			{
				for (var i = previous.Count - 1; i >= list.Count; i--) lines.Add(new(true, Child(path, i.ToString()), null)); // from the end
				for (var i = 0; i < list.Count; i++) Diff(i < previous.Count ? previous[i] : null, i < previous.Count, list[i], Child(path, i.ToString()), lines);
			}
			else
			{
				lines.Add(new(false, path, new List<object?>()));
				for (var i = 0; i < list.Count; i++) Diff(null, false, list[i], Child(path, i.ToString()), lines);
			}
			return;
		}
		if (exists && !Structured(old) && Same(old, now)) return;
		lines.Add(new(false, path, now));
	}

	/// <summary>Equal leaves; a number that changes its type counts as changed (as in the patches).</summary>
	private static bool Same(object? a, object? b) => (a, b) switch
	{
		(null, null) => true,
		(null, _) or (_, null) => false,
		(List<object?> x, List<object?> y) => x.Count == y.Count && x.Zip(y).All(p => Same(p.First, p.Second)),
		(Dictionary<string, object?> x, Dictionary<string, object?> y) => x.Count == 0 && y.Count == 0,
		(double x, double y) => x.Equals(y), // NaN equals NaN here
		_ => a.GetType() == b.GetType() && a.Equals(b),
	};

	private static bool TryGet(object? root, string path, out object? value)
	{
		value = root;
		foreach (var part in path.Split('.'))
		{
			switch (value)
			{
				case Dictionary<string, object?> map when map.TryGetValue(part, out var child): value = child; break;
				case List<object?> list when int.TryParse(part, out var i) && i >= 0 && i < list.Count: value = list[i]; break;
				default: value = null; return false;
			}
		}
		return true;
	}

	private static bool Remove(Dictionary<string, object?> state, string path)
	{
		var cut = path.LastIndexOf('.');
		object? parent = state;
		if (cut >= 0 && !TryGet(state, path[..cut], out parent)) return false;
		var key = path[(cut + 1)..];
		return parent switch
		{
			Dictionary<string, object?> map => map.Remove(key),
			List<object?> list when int.TryParse(key, out var i) && i >= 0 && i < list.Count => RemoveAt(list, i),
			_ => false,
		};
	}

	private static bool RemoveAt(List<object?> list, int index) { list.RemoveAt(index); return true; }

	/// <summary>Sets a field, making the objects and lists on its way (a patch only sets fields whose parent exists; this does not rely on it).</summary>
	private static void Set(Dictionary<string, object?> state, string path, object? value)
	{
		var parts = path.Split('.');
		object node = state;
		for (var i = 0; i < parts.Length; i++)
		{
			var last = i == parts.Length - 1;
			object? Fresh() => last ? value : int.TryParse(parts[i + 1], out _) ? new List<object?>() : new Dictionary<string, object?>();
			switch (node)
			{
				case Dictionary<string, object?> map:
					if (last) { map[parts[i]] = value; return; }
					if (!map.TryGetValue(parts[i], out var child) || !IsContainer(child)) map[parts[i]] = child = Fresh();
					node = child!;
					break;
				case List<object?> list when int.TryParse(parts[i], out var index) && index >= 0:
					while (list.Count <= index) list.Add(null);
					if (last) { list[index] = value; return; }
					if (!IsContainer(list[index])) list[index] = Fresh();
					node = list[index]!;
					break;
				default:
					return; // a path through a value: not a state the device can have
			}
		}
	}
}
