using System.Text.Json;
using System.Text.Json.Serialization;

namespace LabOrchestra.Server.Drivers;

/// <summary>How C# options, state and results look on the wire: snake_case names, like everything else.</summary>
public static class Wire
{
	/// <summary>New settings for every device (and every look at a schema), never one for all: they remember the types they have serialized, which
	/// would keep the code of a plugin in memory for good, so that it could not be replaced.</summary>
	public static JsonSerializerOptions NewJson() => new()
	{
		PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
		DictionaryKeyPolicy = JsonNamingPolicy.SnakeCaseLower,
		NumberHandling = JsonNumberHandling.AllowNamedFloatingPointLiterals,
		UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow, // an option that does not exist is an error, not ignored
		Converters = { new JsonStringEnumConverter(JsonNamingPolicy.SnakeCaseLower) },
	};

	public static string Name(string csharpName) => JsonNamingPolicy.SnakeCaseLower.ConvertName(csharpName);
}
