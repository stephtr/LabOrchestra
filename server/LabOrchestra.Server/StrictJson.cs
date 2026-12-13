using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace LabOrchestra.Server;

/// <summary>One rule for the JSON files the server reads and writes (devices.json, views, presets.json, config.json, saved settings): plain JSON,
/// no comments and no comma after the last item (programs rewrite these files, and a comment would be lost at the next save), and text written as
/// it is (<c>°</c>, <c>µ</c>, <c>₂</c>, umlauts, <c>'</c>), not as <c>°</c>. Also linked into the tray app: depends on nothing else.</summary>
public static class StrictJson
{
	/// <summary>The encoder of every JSON file the server writes for people to read: text stays readable (the files are UTF-8).</summary>
	public static readonly JavaScriptEncoder Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping;

	/// <summary>Indented with tabs, text not escaped: the way the workspace's files look.</summary>
	public static readonly JsonSerializerOptions Indented = new() { WriteIndented = true, IndentCharacter = '\t', IndentSize = 1, Encoder = Encoder };

	/// <summary>On one line, text not escaped: files of the data folder.</summary>
	public static readonly JsonSerializerOptions Compact = new() { Encoder = Encoder };

	/// <summary>Parses <paramref name="text"/>; a file that is not plain JSON gives an error that names the file, the line and what to do.
	/// <paramref name="commentHint"/> says where a note belongs instead of a comment.</summary>
	public static JsonNode? Parse(string text, string file, string? commentHint = null)
	{
		try { return JsonNode.Parse(text); }
		catch (JsonException e) { throw new InvalidOperationException(Explain(text, file, e, commentHint)); }
	}

	/// <summary>As <see cref="Parse"/>, as a document (dispose it).</summary>
	public static JsonDocument ParseDocument(string text, string file, string? commentHint = null)
	{
		try { return JsonDocument.Parse(text); }
		catch (JsonException e) { throw new InvalidOperationException(Explain(text, file, e, commentHint)); }
	}

	private static string Explain(string text, string file, JsonException e, string? commentHint)
	{
		var line = (e.LineNumber ?? 0) + 1;
		bool Parses(bool comments, bool commas)
		{
			try
			{
				using var _ = JsonDocument.Parse(text, new JsonDocumentOptions { CommentHandling = comments ? JsonCommentHandling.Skip : JsonCommentHandling.Disallow, AllowTrailingCommas = commas });
				return true;
			}
			catch (JsonException) { return false; }
		}
		if (Parses(comments: true, commas: false) || (Parses(comments: true, commas: true) && !Parses(comments: false, commas: true)))
			return $"{file} has a comment (line {line}), which its JSON does not take (the next save would lose it): {commentHint ?? "remove it"}";
		if (Parses(comments: false, commas: true))
			return $"{file} has a comma after the last item of a list or object (line {line}): remove it";
		return $"{file} is not valid JSON (line {line}): {e.Message}";
	}
}
