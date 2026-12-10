using System.Globalization;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace LabOrchestra.Server.Devices;

/// <summary>Values a device asked to keep (its "persist" list), one JSON file per device in the data directory.</summary>
public sealed class SettingsStore(string directory)
{
	public string? Load(string deviceId)
	{
		var file = FileOf(deviceId);
		return File.Exists(file) ? File.ReadAllText(file) : null;
	}

	public void Save(string deviceId, Dictionary<string, object?> values)
	{
		Directory.CreateDirectory(directory);
		var file = FileOf(deviceId);
		var temporary = file + ".tmp";
		File.WriteAllText(temporary, JsonSerializer.Serialize(values, Options));
		File.Move(temporary, file, overwrite: true); // a crash never leaves half a file
	}

	private static readonly JsonSerializerOptions Options = new() { WriteIndented = true, Converters = { new PythonFloat(), new PythonSingle() } };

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
