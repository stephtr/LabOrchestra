namespace LabOrchestra.Tray.Core.Updates;

/// <summary>Checks once a day while the tray app runs, remembers what it found, and keeps the server told, so that the dashboard can say it
/// too. <see cref="TickAsync"/> is called regularly.</summary>
public sealed class UpdateWatcher(UpdateChecker checker, TimeSpan? firstAfter = null, Func<DateTime>? clock = null)
{
	private static readonly TimeSpan Between = TimeSpan.FromHours(24);
	private static readonly TimeSpan AfterAFailure = TimeSpan.FromHours(6);
	private const int LongestNotes = 20_000; // what the server takes
	private readonly Func<DateTime> _now = clock ?? (() => DateTime.UtcNow);
	private DateTime? _next;
	private Task<UpdateResult>? _running;

	public InstalledRelease Installed => checker.Installed;
	/// <summary>The newer version that was found; stays when a later check fails.</summary>
	public UpdateResult? Available { get; private set; }
	/// <summary>The last check, and when it was.</summary>
	public UpdateResult? Last { get; private set; }
	public DateTime? LastAt { get; private set; }
	public event Action? Changed;

	public Task<UpdateResult> CheckNowAsync() => _running is { IsCompleted: false } running ? running : _running = CheckAsync();

	private async Task<UpdateResult> CheckAsync()
	{
		var result = await checker.CheckAsync();
		(Last, LastAt) = (result, _now());
		_next = _now() + (result.State == UpdateState.Failed ? AfterAFailure : Between);
		if (result.State != UpdateState.Failed) Available = result.State == UpdateState.Available ? result : null;
		Changed?.Invoke();
		return result;
	}

	/// <summary>Checks when it is time to: soon after the start, then once a day. Nothing is asked while checking is switched off.</summary>
	public async Task TickAsync(bool enabled)
	{
		if (!enabled) { _next = null; return; }
		_next ??= _now() + (firstAfter ?? TimeSpan.FromSeconds(10));
		if (_now() >= _next) await CheckNowAsync();
	}

	/// <summary>Checking was switched off: what was found is not shown any more.</summary>
	public void Forget()
	{
		(Available, Last, LastAt) = (null, null, null);
		Changed?.Invoke();
	}

	/// <summary>Makes the server's notice match what is known here. A server keeps it only while it runs, so this is done again and again.</summary>
	public async Task TellAsync(ServerController server, ServerStatus status, bool enabled)
	{
		// while it is not known yet (no check has succeeded), what the server has from before stays
		if (enabled && Available is null && Last is null or { State: UpdateState.Failed }) return;
		if (status.Update == Available?.Version) return;
		var notes = Available?.Notes is { Length: > LongestNotes } long_ ? long_[..LongestNotes] : Available?.Notes;
		try { await server.SetUpdateNoticeAsync(Available?.Version, notes); }
		catch (Exception e) when (e is InvalidOperationException or HttpRequestException or TaskCanceledException) { } // e.g. an older server: no notice there
	}
}
