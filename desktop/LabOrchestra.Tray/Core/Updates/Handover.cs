using System.Text.Json;
using System.Text.Json.Serialization;

namespace LabOrchestra.Tray.Core.Updates;

/*
 * The contract between two versions. The OLD version's updater installs the new one, so what passes between them must not change without a new
 * layout number (InstallLayout.Version):
 *   1. The new tray app is started as   <tray> --updated <report file> [--config <file>] [--hidden]
 *      or, without windows (tests),     <tray> --command take-over --report <report file> [--config <file>]
 *   2. When its server runs (or does not) it writes the report file (HandoverReport).
 *   3. The updater writes <data>/update-state.json (UpdateOutcome); the tray app that runs afterwards shows it once.
 * (The plan below passes only between two copies of the same version and may change freely.)
 */

public sealed record HandoverReport(
	[property: JsonPropertyName("format")] int Format,
	[property: JsonPropertyName("ok")] bool Ok,
	[property: JsonPropertyName("pid")] int Pid,
	[property: JsonPropertyName("problem")] string? Problem)
{
	public static void Write(string file, bool ok, int serverPid, string? problem)
	{
		File.WriteAllText(file + ".tmp", JsonSerializer.Serialize(new HandoverReport(1, ok, serverPid, problem), UpdateJson.Default.HandoverReport));
		File.Move(file + ".tmp", file, overwrite: true);
	}
}

public sealed record UpdateOutcome(
	[property: JsonPropertyName("format")] int Format,
	[property: JsonPropertyName("kind")] string Kind,
	[property: JsonPropertyName("from")] string From,
	[property: JsonPropertyName("to")] string To,
	[property: JsonPropertyName("ok")] bool Ok,
	[property: JsonPropertyName("message")] string? Message,
	[property: JsonPropertyName("backup")] string? Backup,
	[property: JsonPropertyName("newly_failing")] string[] NewlyFailing,
	[property: JsonPropertyName("shown")] bool Shown)
{
	public const string FileName = "update-state.json";

	public void Write(string dataDir)
	{
		Directory.CreateDirectory(dataDir);
		var file = Path.Combine(dataDir, FileName);
		File.WriteAllText(file + ".tmp", JsonSerializer.Serialize(this, UpdateJson.Default.UpdateOutcome));
		File.Move(file + ".tmp", file, overwrite: true);
	}

	public static UpdateOutcome? Read(string dataDir) => UpdateJson.TryRead(Path.Combine(dataDir, FileName), UpdateJson.Default.UpdateOutcome);

	/// <summary>The outcome that the running version has yet to tell: of an update to it, or of one away from it that did not work.</summary>
	public static UpdateOutcome? Unshown(string dataDir, string running) =>
		Read(dataDir) is { Shown: false } o && running == (o.Ok ? o.To : o.From) ? o : null;

	public string Title => (Ok, Kind) switch
	{
		(true, "rollback") => $"LabOrchestra is back at {To}",
		(true, "downgrade") => $"LabOrchestra is now at {To}",
		(true, _) => $"LabOrchestra was updated to {To}",
		(false, "rollback") => $"Going back to {To} did not work",
		(false, "downgrade") => $"Switching to {To} did not work",
		_ => $"The update to {To} did not work",
	};

	public string Text =>
		(Ok
			? NewlyFailing.Length > 0 ? $"These devices or services worked before and do not now: {string.Join(", ", NewlyFailing)}. Their logs on the Devices page say why. You can go back to {From} with “Check for Updates…”." : $"Everything that ran before has been started again."
			: $"LabOrchestra {From} runs again, with the settings it had.\n\n{Message}")
		+ (Backup is null ? "" : $"\n\nA copy of the settings from before: {Backup}");
}

/// <summary>What the old tray app hands to its copy that does the installation.</summary>
public sealed record UpdatePlan(
	string Kind, string From, string To, bool Bundle, string Root, string Source, string? ConfigFile, int WaitForPid, bool Headless, bool Hidden);

[JsonSerializable(typeof(HandoverReport))]
[JsonSerializable(typeof(UpdateOutcome))]
[JsonSerializable(typeof(UpdatePlan))]
internal sealed partial class UpdateJson : JsonSerializerContext
{
	public static T? TryRead<T>(string file, System.Text.Json.Serialization.Metadata.JsonTypeInfo<T> type) where T : class
	{
		try { return File.Exists(file) ? JsonSerializer.Deserialize(File.ReadAllText(file), type) : null; }
		catch (Exception e) when (e is IOException or UnauthorizedAccessException or JsonException) { return null; }
	}
}
