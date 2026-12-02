using System.Net;
using System.Text.Json;

namespace LabOrchestra.Tray.Core.Updates;

/// <summary>The release that is installed, as its release.json says it. A source checkout has none and is not updated.</summary>
public sealed record InstalledRelease(string Version, string Platform)
{
	/// <summary>Null if there is no such file or it is not one of a release.</summary>
	public static InstalledRelease? Read(string releaseJson)
	{
		try
		{
			using var document = JsonDocument.Parse(File.ReadAllText(releaseJson));
			var version = document.RootElement.GetProperty("version").GetString();
			var platform = document.RootElement.GetProperty("platform").GetString();
			return InstallLayout.IsVersion(version) && platform is not null ? new(version!, platform) : null;
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException or JsonException or KeyNotFoundException or InvalidOperationException) { return null; }
	}
}

/// <summary><c>Older</c>: the channel's newest version is older than the one installed (a switch from preview to stable); never installed by itself.</summary>
public enum UpdateState { UpToDate, Available, Older, Failed }

/// <summary>What a check found. <see cref="Version"/> is the newest version the file names; notes and download only if it is newer than the
/// installed one, the problem only if the check failed.</summary>
public sealed record UpdateResult(UpdateState State, string Installed, string? Version = null, string? Notes = null, UpdatePackage? Package = null, string? Problem = null, int Layout = 0)
{
	/// <summary>Where this computer's package is, or null if there is none for it.</summary>
	public string? Download => Package?.Url;
}

/// <summary>Asks whether there is a newer version: gets the signed version file and believes it only if the signature is good. The request
/// says nothing about the lab or this computer, not even which version is installed.</summary>
public sealed class UpdateChecker(InstalledRelease installed, IReadOnlyList<UpdateKey> keys, string address, HttpMessageHandler? handler = null, string channel = "stable")
{
	public const string DefaultAddress = "https://laborchestra.com/updates/v1/stable.json";
	public static string AddressOf(string channel) => $"https://laborchestra.com/updates/v1/{channel}.json";
	private const int LargestFile = 1024 * 1024;

	public InstalledRelease Installed => installed;

	public async Task<UpdateResult> CheckAsync()
	{
		UpdateResult Failed(string problem) => new(UpdateState.Failed, installed.Version, Problem: problem);
		if (keys.Count == 0) return Failed("This build of LabOrchestra has no update keys, so it cannot check updates.");
		if (!Uri.TryCreate(address, UriKind.Absolute, out var url) || !(url.Scheme == Uri.UriSchemeHttps || (url.Scheme == Uri.UriSchemeHttp && url.IsLoopback)))
			return Failed($"The address for updates, '{address}', is not an https address.");
		try
		{
			// redirects are followed (the address points to where the file really is); .NET does not follow one from https to http
			using var http = handler is null ? new HttpClient() : new HttpClient(handler, disposeHandler: false);
			http.Timeout = TimeSpan.FromSeconds(20);
			http.MaxResponseContentBufferSize = LargestFile;
			using var request = new HttpRequestMessage(HttpMethod.Get, url);
			request.Headers.UserAgent.ParseAdd("LabOrchestra-update-check"); // some servers want one; the same for everybody
			using var response = await http.SendAsync(request);
			if (response.StatusCode != HttpStatusCode.OK) return Failed($"There is no version file at {address} (HTTP {(int)response.StatusCode}).");
			var manifest = SignedManifest.Verify(await response.Content.ReadAsStringAsync(), keys, channel);
			// never back to an older version by itself: an old (and correctly signed) file must not undo an update
			var order = ReleaseVersion.Compare(manifest.Version, installed.Version);
			// except as an offer, to somebody who runs a test version and has chosen the stable channel: stable may be older than what they have
			if (order < 0 && channel == "stable" && installed.Version.Contains('-'))
				return new(UpdateState.Older, installed.Version, manifest.Version, manifest.Notes, manifest.Packages.GetValueOrDefault(installed.Platform), Layout: manifest.Layout);
			if (order <= 0) return new(UpdateState.UpToDate, installed.Version, manifest.Version);
			return new(UpdateState.Available, installed.Version, manifest.Version, manifest.Notes, manifest.Packages.GetValueOrDefault(installed.Platform), Layout: manifest.Layout);
		}
		catch (UpdateException e) { return Failed(e.Message); }
		catch (TaskCanceledException) { return Failed($"{address} did not answer in time."); }
		catch (HttpRequestException e) { return Failed($"{address} cannot be reached: {e.Message}"); }
	}
}
