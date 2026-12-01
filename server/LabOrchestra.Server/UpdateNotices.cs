using System.Text.RegularExpressions;

namespace LabOrchestra.Server;

/// <summary>A newer version of LabOrchestra that the tray app found, kept so that the dashboard can say it. The server does not check by
/// itself: only the tray app has the keys to check a version file, and only it will install. Not saved: the tray app says it again.</summary>
public sealed partial class UpdateNotices
{
	public const int LongestNotes = 20_000;

	[GeneratedRegex(@"^\d{1,9}\.\d{1,9}\.\d{1,9}(-[0-9A-Za-z.-]{1,64})?\z")]
	private static partial Regex VersionText();

	private (string Version, string Notes)? _current;

	public event Action<Dictionary<string, object?>?>? Changed;

	public string? Version => _current?.Version;

	/// <summary>For the dashboard: <c>{version, notes}</c> (the notes are plain text), or null.</summary>
	public Dictionary<string, object?>? Describe() => _current is { } c ? new() { ["version"] = c.Version, ["notes"] = c.Notes } : null;

	/// <summary>A null version takes the notice away.</summary>
	public void Set(string? version, string? notes)
	{
		if (version is not null && !VersionText().IsMatch(version)) throw new ArgumentException("That is not a version.");
		if (notes?.Length > LongestNotes) throw new ArgumentException($"The notes are longer than {LongestNotes} characters.");
		(string, string)? next = version is null ? null : (version, notes ?? "");
		if (next == _current) return;
		_current = next;
		Changed?.Invoke(Describe());
	}
}
