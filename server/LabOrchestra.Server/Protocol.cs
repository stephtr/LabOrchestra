namespace LabOrchestra.Server;

/// <summary>
/// The version of the wire protocol (hub methods and their arguments, events, state patches, frames), separate from the versions of the
/// packages. Clients and workers say which one they speak with <c>?protocol=N</c> on the hub URL (without it the current one is assumed);
/// the server refuses another one with a message that says which side is older and what to install (<see cref="Mismatch"/>), so that a
/// worker pinned to an older laborchestra fails at once with that message instead of later with a missing method.
/// Raise <see cref="Current"/> with every change of the hub surface that an older client would not understand; <c>test_protocol.py</c>
/// keeps the surface in <c>python/tests/protocol_surface.json</c> and fails when it changes and the number does not.
/// </summary>
public static class Protocol
{
	public const int Current = 2;

	public static bool IsSupported(int version) => version == Current;

	/// <summary>Why a client that asked for protocol <paramref name="asked"/> cannot connect, and what to do about it.</summary>
	public static string Mismatch(string asked)
	{
		var server = $"LabOrchestra {Install.VersionText}";
		var install = $"pip install \"laborchestra=={Install.VersionText}\"";
		if (!int.TryParse(asked, out var version))
			return $"This server ({server}) speaks protocol {Current}; the client asked for '{asked}'.";
		return version < Current
			? $"This laborchestra package speaks protocol {version}, older than the server's protocol {Current} ({server}). Install the matching package: {install}"
			: $"This laborchestra package speaks protocol {version}, newer than the server's protocol {Current} ({server}). Update LabOrchestra, or install the matching package: {install}";
	}
}
