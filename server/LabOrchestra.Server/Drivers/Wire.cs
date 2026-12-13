using System.Globalization;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace LabOrchestra.Server.Drivers;

/// <summary>How C# options, state and results look on the wire: snake_case names of properties, like everything else; dictionary keys as they are.</summary>
public static class Wire
{
	/// <summary>New settings for every device (and every look at a schema), never one for all: they remember the types they have serialized, which
	/// would keep the code of a plugin in memory for good, so that it could not be replaced.</summary>
	public static JsonSerializerOptions NewJson() => new()
	{
		PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
		// the keys of a dictionary are data, not names of the code: "CH1" stays "CH1" (a channel of the instrument, a GenICam feature)
		NumberHandling = JsonNumberHandling.AllowNamedFloatingPointLiterals,
		UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow, // an option that does not exist is an error, not ignored
		Converters = { new JsonStringEnumConverter(JsonNamingPolicy.SnakeCaseLower) },
	};

	/// <summary>The settings for what a device sends (its state, the results of its actions): like <see cref="NewJson"/>, and a floating-point value
	/// stays one (20.0, not 20, which the plain values would read as a whole number: a script would get an int, and a recording a column that
	/// changes its type); NaN and infinity, which JSON lacks, are null, an invalid reading.</summary>
	public static JsonSerializerOptions NewSentJson()
	{
		var options = NewJson();
		options.Converters.Add(new Float());
		options.Converters.Add(new Single());
		return options;
	}

	private static void WriteFloat(Utf8JsonWriter writer, double value, string text)
	{
		if (!double.IsFinite(value)) writer.WriteNullValue();
		else writer.WriteRawValue(text.Contains('.') || text.Contains('E') ? text : text + ".0");
	}

	private sealed class Float : JsonConverter<double>
	{
		public override double Read(ref Utf8JsonReader reader, Type typeToConvert, JsonSerializerOptions options) => reader.GetDouble();
		public override void Write(Utf8JsonWriter writer, double value, JsonSerializerOptions options) => WriteFloat(writer, value, value.ToString("R", CultureInfo.InvariantCulture));
	}

	private sealed class Single : JsonConverter<float>
	{
		public override float Read(ref Utf8JsonReader reader, Type typeToConvert, JsonSerializerOptions options) => reader.GetSingle();
		public override void Write(Utf8JsonWriter writer, float value, JsonSerializerOptions options) => WriteFloat(writer, value, value.ToString("R", CultureInfo.InvariantCulture));
	}

	public static string Name(string csharpName) => JsonNamingPolicy.SnakeCaseLower.ConvertName(csharpName);
}
