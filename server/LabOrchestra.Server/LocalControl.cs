using System.Collections.Concurrent;
using System.Net;
using LabOrchestra.Server.Auth;
using LabOrchestra.Server.Devices;
using LabOrchestra.Server.Network;
using LabOrchestra.Server.Recording;
using Microsoft.AspNetCore.Authorization;

namespace LabOrchestra.Server;

/// <summary>What the tray app (and a script on the same computer) needs of a running server: how it is doing, ending it in an orderly way (Windows
/// has no signal for that), and a login code that opens the dashboard without the passphrase appearing in a browser's command line.</summary>
public static class LocalControl
{
	private static readonly TimeSpan CodeLifetime = TimeSpan.FromSeconds(60);

	public sealed record LoginRequest(string? Code);
	public sealed record FolderRequest(string? Pattern);
	public sealed record NoticeRequest(string? Version, string? Notes);

	public static void Map(WebApplication app, string passphrase)
	{
		var codes = new ConcurrentDictionary<string, DateTimeOffset>(); // code -> until when it may be used, once
		var signedIn = new AuthorizeAttribute { Roles = Roles.Client };

		app.MapGet("/api/status", (DeviceRegistry registry, RecordingService recordings, RecordingDirectory folders, Procedures.ProcedureService procedures, Workspace workspace, NetworkAccess network, UpdateNotices updates) =>
		{
			var devices = registry.All();
			var recording = recordings.Status();
			return Results.Json(new Dictionary<string, object?>
			{
				["version"] = typeof(LocalControl).Assembly.GetName().Version?.ToString(3),
				["protocol"] = Protocol.Current,
				["pid"] = Environment.ProcessId,
				["workspace"] = workspace.Path,
				["recordings_dir"] = folders.Resolve().Folder,
				["recording"] = recording.TryGetValue("name", out var name) ? name : null,
				["runs_active"] = procedures.List(100).Count(r => r.GetValueOrDefault("ended") is null),
				["devices"] = devices.Count,
				["network"] = network.Describe(),
				["update"] = updates.Version,
				["devices_failing"] = devices.Where(d => (string?)d.Value["status"] is "error" or "degraded").Select(d => d.Key).Order().ToList(),
			});
		}).RequireAuthorization(signedIn);

		app.MapPost("/api/shutdown", (HttpContext http, IHostApplicationLifetime lifetime, ILogger<Program> log) =>
		{
			if (!IsLocal(http)) return Results.StatusCode(StatusCodes.Status403Forbidden);
			log.LogInformation("Shutdown requested through /api/shutdown");
			_ = Task.Run(lifetime.StopApplication); // answered at once; the caller then waits for the process to end
			return Results.Accepted();
		}).RequireAuthorization(signedIn);

		// the tray app wrote new settings: taken over without a restart, so devices, recordings and local connections stay as they are
		app.MapPost("/api/network/reload", async (HttpContext http, NetworkReload reload, ILogger<Program> log) =>
		{
			if (!IsLocal(http)) return Results.StatusCode(StatusCodes.Status403Forbidden);
			try { return Results.Json(await reload.ApplyAsync(log)); }
			catch (Exception e) when (e is InvalidOperationException or IOException or UnauthorizedAccessException) { return Results.Json(new { error = e.Message }, statusCode: StatusCodes.Status409Conflict); }
		}).RequireAuthorization(signedIn);

		app.MapPost("/api/certificate/renew", (HttpContext http, NetworkAccess network, ILogger<Program> log) =>
		{
			if (!IsLocal(http)) return Results.StatusCode(StatusCodes.Status403Forbidden);
			try { network.Renew(); }
			catch (InvalidOperationException e) { return Results.Json(new { error = e.Message }, statusCode: StatusCodes.Status409Conflict); }
			log.LogWarning("The certificate for the network was renewed: other computers have to trust the new one");
			return Results.Json(network.Describe());
		}).RequireAuthorization(signedIn);

		// the same as in the browser, for the tray app's settings
		app.MapPost("/api/recordings-folder", (HttpContext http, FolderRequest request, RecordingDirectory folders) =>
		{
			if (!IsLocal(http)) return Results.StatusCode(StatusCodes.Status403Forbidden);
			try
			{
				folders.Set(request.Pattern ?? "");
				return Results.Json(folders.Describe());
			}
			catch (Exception e) when (e is ArgumentException or InvalidOperationException or IOException or UnauthorizedAccessException) { return Results.Json(new { error = e.Message }, statusCode: StatusCodes.Status409Conflict); }
		}).RequireAuthorization(signedIn);

		// from the tray app, which checks for new versions
		app.MapPost("/api/update-notice", (HttpContext http, NoticeRequest request, UpdateNotices updates) =>
		{
			if (!IsLocal(http)) return Results.StatusCode(StatusCodes.Status403Forbidden);
			try { updates.Set(request.Version, request.Notes); }
			catch (ArgumentException e) { return Results.Json(new { error = e.Message }, statusCode: StatusCodes.Status400BadRequest); }
			return Results.Json(new { });
		}).RequireAuthorization(signedIn);

		app.MapPost("/api/login-code", (HttpContext http) =>
		{
			if (!IsLocal(http)) return Results.StatusCode(StatusCodes.Status403Forbidden);
			foreach (var (old, until) in codes)
				if (until < DateTimeOffset.UtcNow) codes.TryRemove(old, out _);
			var code = TokenService.NewSecret();
			codes[code] = DateTimeOffset.UtcNow + CodeLifetime;
			return Results.Json(new { code });
		}).RequireAuthorization(signedIn);

		// no token needed: the code is the credential, random, short-lived and good for one use, from this computer only
		app.MapPost("/api/login", (HttpContext http, LoginRequest request) =>
			IsLocal(http) && request.Code is { } code && codes.TryRemove(code, out var until) && until >= DateTimeOffset.UtcNow
				? Results.Json(new { token = passphrase })
				: Results.Json(new { error = "This login link was used already or is too old: open the dashboard again." }, statusCode: StatusCodes.Status401Unauthorized));
	}

	private static bool IsLocal(HttpContext http) => http.Connection.RemoteIpAddress is not { } address || IPAddress.IsLoopback(address);
}
