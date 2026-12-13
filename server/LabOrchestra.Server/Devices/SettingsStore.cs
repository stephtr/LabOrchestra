using System.Globalization;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using LabOrchestra.Server.Logging;

namespace LabOrchestra.Server.Devices;

/// <summary>Values a device asked to keep (its "persist" list, a C# device's SaveSettings), one JSON file per device in the data directory:
/// <c>{"format": 1, "source": "driver:picoscope", "values": {...}}</c>. The source is what runs the device as devices.json names it (<c>file:...</c>,
/// <c>driver:...</c>, <c>package:...</c>, <c>remote</c>): values saved for another source (an id used again for another instrument) are not applied
/// and are replaced at the next save. A file of before 2026-12-13 is the values alone and is applied. NaN and infinities are written as Python's json
/// writes them, and read back by both languages.</summary>
public sealed class SettingsStore(string directory, Func<string, string?>? sourceOf = null, LogStore? logs = null)
{
	public const int Format = 1;
	private const string Sentinel = "\u0001laborchestra-float:"; // a NaN or infinity while the file is parsed (JSON has no word for them)
	private const string SentinelInJson = "\\u0001laborchestra-float:"; // the same inside a JSON string, where a control character must be escaped

	/// <summary>The source of a device's settings: what runs it, as devices.json names it.</summary>
	public static string? SourceOf(DeviceConfig? device) => device switch
	{
		null => null,
		{ Remote: true } => "remote",
		{ File: { } file } => "file:" + file.Replace('\\', '/'),
		{ Driver: { } driver } => "driver:" + driver,
		{ Package: { } package } => "package:" + package,
		_ => null,
	};

	/// <summary>Two sources are the same when they run the same thing: old names of drivers count as the new ones, and a package's version does not count
	/// (an update of the package keeps its settings).</summary>
	public static bool SameSource(string a, string b) => Identity(a) == Identity(b);

	private static string Identity(string source)
	{
		if (source.StartsWith("file:" + Workspace.ShippedPrefix, StringComparison.Ordinal)) source = "driver:" + source[("file:" + Workspace.ShippedPrefix).Length..];
		if (source.StartsWith("driver:", StringComparison.Ordinal)) return "driver:" + Workspace.CurrentName(source["driver:".Length..]);
		if (source.StartsWith("package:", StringComparison.Ordinal))
		{
			var package = source["package:".Length..].Trim();
			var looksLikeName = package.Length > 0 && char.IsLetterOrDigit(package[0]) && !package.Contains('/') && !package.Contains('\\') && !package.EndsWith(".whl", StringComparison.OrdinalIgnoreCase);
			if (looksLikeName) return "package:" + package[..(package.IndexOfAny(['=', '<', '>', '!', '~', '[', ';', '@', ' ']) is var cut and >= 0 ? cut : package.Length)].ToLowerInvariant().Replace('_', '-').Replace('.', '-');
		}
		return source;
	}

	/// <summary>The values saved for the device, as plain values (NaN as a double), or null when there are none or they belong to another source.</summary>
	public Dictionary<string, object?>? Load(string deviceId)
	{
		var file = FileOf(deviceId);
		if (!File.Exists(file)) return null;
		string? source;
		Dictionary<string, object?>? values;
		try { (source, values) = Read(File.ReadAllText(file), file); }
		catch (Exception e) when (e is JsonException or IOException or InvalidCastException)
		{
			logs?.Add($"device:{deviceId}", "WARNING", "supervisor", $"The saved settings ({file}) could not be read, so the defaults are used (the next save replaces them): {e.Message}");
			return null;
		}
		if (source is not null && sourceOf?.Invoke(deviceId) is { } current && !SameSource(source, current))
		{
			logs?.Add($"device:{deviceId}", "INFO", "supervisor", $"The saved settings were made for {source}, not for {current}: they are not used (the next save replaces them)");
			return null;
		}
		return values;
	}

	/// <summary>The values as JSON text for a Python worker (NaN as Python writes it), or null.</summary>
	public string? LoadText(string deviceId) => Load(deviceId) is { } values ? JsonSerializer.Serialize(values, Options) : null;

	/// <summary>The values for a C# device (NaN and infinities as the strings "NaN", "Infinity", which its options read with named literals), or null.</summary>
	public JsonElement? LoadElement(string deviceId) =>
		Load(deviceId) is { } values ? JsonSerializer.SerializeToElement(values, new JsonSerializerOptions { NumberHandling = JsonNumberHandling.AllowNamedFloatingPointLiterals }) : null;

	public void Save(string deviceId, Dictionary<string, object?> values)
	{
		var content = new Dictionary<string, object?> { ["format"] = Format };
		if (sourceOf?.Invoke(deviceId) is { } source) content["source"] = source;
		content["values"] = values;
		Directory.CreateDirectory(directory);
		var file = FileOf(deviceId);
		var temporary = file + ".tmp";
		File.WriteAllText(temporary, JsonSerializer.Serialize(content, Options));
		File.Move(temporary, file, overwrite: true); // a crash never leaves half a file
	}

	/// <summary>The device is run by something else now that keeps its settings (its own copy of a shipped driver): the saved values, if they were
	/// made for <paramref name="previous"/>, are saved again for the device's current source.</summary>
	public void Rebind(string deviceId, string? previous)
	{
		var file = FileOf(deviceId);
		if (previous is null || !File.Exists(file)) return;
		var (source, values) = Read(File.ReadAllText(file), file);
		if (values is not null && (source is null || SameSource(source, previous))) Save(deviceId, values);
	}

	/// <summary>The source and values of a file's text: the format of 2026-12-13, or the values alone (before). Throws a JsonException for a broken file.</summary>
	private static (string? Source, Dictionary<string, object?>? Values) Read(string text, string file)
	{
		using var document = JsonDocument.Parse(WithNamedFloats(text));
		var root = document.RootElement;
		if (root.ValueKind != JsonValueKind.Object) return (null, null);
		if (root.TryGetProperty("format", out var format) && format.ValueKind == JsonValueKind.Number && root.TryGetProperty("values", out var values) && values.ValueKind == JsonValueKind.Object)
		{
			if (!format.TryGetInt32(out var version) || version > Format) throw new JsonException($"{file} has the format {format}, but this LabOrchestra understands up to {Format}");
			return (root.TryGetProperty("source", out var source) && source.ValueKind == JsonValueKind.String ? source.GetString() : null, (Dictionary<string, object?>)ToPlain(values)!);
		}
		return (null, (Dictionary<string, object?>)ToPlain(root)!);
	}

	/// <summary>The text with the words NaN, Infinity and -Infinity outside strings made into marked strings, which JSON can hold.</summary>
	private static string WithNamedFloats(string text)
	{
		if (!text.Contains("NaN") && !text.Contains("Infinity")) return text;
		var result = new StringBuilder(text.Length + 32);
		var inString = false;
		for (var i = 0; i < text.Length; i++)
		{
			var c = text[i];
			if (inString)
			{
				result.Append(c);
				if (c == '\\' && i + 1 < text.Length) result.Append(text[++i]);
				else if (c == '"') inString = false;
				continue;
			}
			if (c == '"') { inString = true; result.Append(c); continue; }
			var word = new[] { "-Infinity", "Infinity", "NaN" }.FirstOrDefault(w => string.CompareOrdinal(text, i, w, 0, w.Length) == 0);
			if (word is null) { result.Append(c); continue; }
			result.Append('"').Append(SentinelInJson).Append(word).Append('"');
			i += word.Length - 1;
		}
		return result.ToString();
	}

	private static object? ToPlain(JsonElement e) => e.ValueKind switch
	{
		JsonValueKind.Object => e.EnumerateObject().ToDictionary(p => p.Name, p => ToPlain(p.Value)),
		JsonValueKind.Array => e.EnumerateArray().Select(ToPlain).ToList(),
		JsonValueKind.String when e.GetString() is { } s && s.StartsWith(Sentinel, StringComparison.Ordinal) => s[Sentinel.Length..] switch
		{
			"NaN" => double.NaN,
			"Infinity" => double.PositiveInfinity,
			_ => double.NegativeInfinity,
		},
		_ => Plain.FromJson(e),
	};

	private static readonly JsonSerializerOptions Options = new() { WriteIndented = true, Encoder = StrictJson.Encoder, Converters = { new PythonFloat(), new PythonSingle() } };

	/// <summary>A float stays a float when the device reads it back: System.Text.Json writes 20.0 as 20, which Python reads as an int (so a
	/// remembered set point changed its type after a restart). NaN and infinities are written as Python's json writes them.</summary>
	internal sealed class PythonFloat : JsonConverter<double>
	{
		public override double Read(ref Utf8JsonReader reader, Type typeToConvert, JsonSerializerOptions options) => reader.GetDouble();

		public override void Write(Utf8JsonWriter writer, double value, JsonSerializerOptions options)
		{
			if (double.IsNaN(value)) writer.WriteRawValue("NaN", skipInputValidation: true);
			else if (double.IsInfinity(value)) writer.WriteRawValue(value > 0 ? "Infinity" : "-Infinity", skipInputValidation: true);
			else
			{
				var text = value.ToString("R", CultureInfo.InvariantCulture);
				writer.WriteRawValue(text.Contains('.') || text.Contains('E') ? text : text + ".0");
			}
		}
	}

	internal sealed class PythonSingle : JsonConverter<float>
	{
		private static readonly PythonFloat Double = new();
		public override float Read(ref Utf8JsonReader reader, Type typeToConvert, JsonSerializerOptions options) => reader.GetSingle();
		public override void Write(Utf8JsonWriter writer, float value, JsonSerializerOptions options) => Double.Write(writer, value, options);
	}

	private string FileOf(string deviceId) => Path.Combine(directory, deviceId + ".json");
}
