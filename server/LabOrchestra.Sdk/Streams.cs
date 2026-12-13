namespace LabOrchestra.Sdk;

/// <summary>One frame of a stream: a small description and the data (float32 samples or bytes). <c>Sequence</c> grows with every new
/// frame; the server asks for a frame only when it can send one.</summary>
public sealed record StreamFrame(long Sequence, Dictionary<string, object?> Meta, byte[] Data);

/// <summary>
/// A stream a device offers to displays. The server asks for a frame <b>per client, when that client can take one</b>
/// (it has acknowledged the previous ones), so a slow client gets fewer frames of the same freshness instead of a growing queue.
/// </summary>
public interface IStreamSource
{
	/// <summary>The sequence number of the newest frame; cheap to read, it is looked at often.</summary>
	long LatestSequence { get; }

	/// <param name="parameters">What this client asked for (e.g. the range of the x axis); empty for the defaults.</param>
	/// <param name="afterSequence">The sequence number of the last frame this client got; return null if there is nothing newer.</param>
	StreamFrame? Render(StreamParameters parameters, long afterSequence);
}

/// <summary>What a client asked of a stream, read by type: a number may arrive as any integer or floating-point type (MessagePack sends 0 as a
/// byte and 2.5 as a double), so read it with <see cref="Number"/> or <see cref="Integer"/>, never by casting. A value of another type than
/// asked for counts as not given.</summary>
public sealed class StreamParameters
{
	private readonly IReadOnlyDictionary<string, object?> _values;

	public StreamParameters(IReadOnlyDictionary<string, object?> values) => _values = values;

	/// <summary>No parameters: every value is its default.</summary>
	public static StreamParameters None { get; } = new(new Dictionary<string, object?>());

	/// <summary>Everything as it came (the plain values).</summary>
	public IReadOnlyDictionary<string, object?> Values => _values;

	public bool Has(string name) => _values.TryGetValue(name, out var v) && v is not null;

	public double Number(string name, double fallback) => AsNumber(_values.GetValueOrDefault(name)) ?? fallback;

	/// <summary>A whole number (a floating-point value is rounded).</summary>
	public long Integer(string name, long fallback) => AsNumber(_values.GetValueOrDefault(name)) is { } v && double.IsFinite(v) ? (long)Math.Round(v) : fallback;

	public string? Text(string name, string? fallback = null) => _values.GetValueOrDefault(name) as string ?? fallback;

	public bool Flag(string name, bool fallback = false) => _values.GetValueOrDefault(name) is bool b ? b : fallback;

	/// <summary>A list of numbers, or null when it is not given or not all numbers.</summary>
	public double[]? Numbers(string name)
	{
		if (_values.GetValueOrDefault(name) is not System.Collections.IEnumerable items || items is string) return null;
		var found = new List<double>();
		foreach (var item in items)
			if (AsNumber(item) is { } v) found.Add(v);
			else return null;
		return [.. found];
	}

	private static double? AsNumber(object? value) => value switch
	{
		bool => null,
		byte or sbyte or short or ushort or int or uint or long or ulong or float or double or decimal => Convert.ToDouble(value, System.Globalization.CultureInfo.InvariantCulture),
		_ => null,
	};
}

public sealed class StreamRegistry
{
	private readonly Dictionary<string, IStreamSource> _sources = new();

	public void Register(string name, IStreamSource source)
	{
		lock (_sources) _sources[name] = source;
	}

	public IStreamSource? Find(string name)
	{
		lock (_sources) return _sources.GetValueOrDefault(name);
	}

	public IReadOnlyList<string> Names()
	{
		lock (_sources) return _sources.Keys.Order().ToList();
	}
}

/// <summary>What a device needs from a recording that is running: a place for its own data files (next to events.jsonl).</summary>
public interface IRecordingSession
{
	string Name { get; }
	/// <summary>Opens a new file inside the recording, e.g. "het_C0.npy".</summary>
	Stream CreateFile(string fileName);
}
