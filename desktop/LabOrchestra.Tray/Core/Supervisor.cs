namespace LabOrchestra.Tray.Core;

public enum ServerState
{
	/// <summary>Stopped because the user wants it so.</summary>
	Stopped,
	Starting,
	Running,
	/// <summary>It should run and does not: the last start failed or it ended by itself. It is tried again after a pause.</summary>
	Failed,
}

public sealed record Snapshot(ServerState State, ServerStatus? Status = null, string? Error = null, DateTime? NextTry = null);

/// <summary>Keeps the server in the state the user wants. A server that ends by itself (a crash) is started again, with growing pauses, up to
/// once a minute for as long as needed: a lab computer may have nobody in front of it. <see cref="TickAsync"/> is called regularly.</summary>
public sealed class Supervisor(ServerController server, Func<DateTime>? clock = null)
{
	private static readonly TimeSpan Longest = TimeSpan.FromSeconds(60);
	private static readonly TimeSpan Healthy = TimeSpan.FromSeconds(60);
	private readonly Func<DateTime> _now = clock ?? (() => DateTime.UtcNow);
	private readonly SemaphoreSlim _gate = new(1, 1);
	private bool _wanted;
	private int _failures;
	private DateTime _runningSince;

	public ServerController Server { get; } = server;
	public Snapshot Current { get; private set; } = new(ServerState.Stopped);
	public event Action<Snapshot>? Changed;

	/// <summary>The pause before the next try after <paramref name="failures"/> in a row: 2, 4, 8, ... seconds, at most a minute.</summary>
	public static TimeSpan Pause(int failures) => TimeSpan.FromSeconds(Math.Min(Longest.TotalSeconds, Math.Pow(2, Math.Clamp(failures, 1, 10))));

	private void Set(Snapshot snapshot)
	{
		if (Current.State == snapshot.State && Current.Error == snapshot.Error && Current.NextTry == snapshot.NextTry && Describe(Current.Status) == Describe(snapshot.Status)) { Current = snapshot; return; }
		Current = snapshot;
		Changed?.Invoke(snapshot);
	}

	private static string Describe(ServerStatus? s) => s is null ? "" : $"{s.Pid}|{s.Recording}|{s.RunsActive}|{s.Devices}|{string.Join(',', s.DevicesFailing)}|{s.Network?.Fingerprint}|{s.Network?.Warning}";

	public Task StartAsync() => ExclusiveAsync(async () =>
	{
		_wanted = true;
		_failures = 0;
		await TryStartAsync();
	});

	public Task StopAsync() => ExclusiveAsync(async () =>
	{
		_wanted = false;
		await Server.StopAsync();
		Set(new(ServerState.Stopped));
	});

	public Task RestartAsync() => ExclusiveAsync(async () =>
	{
		_wanted = true;
		_failures = 0;
		Set(new(ServerState.Starting));
		await Server.StopAsync();
		await TryStartAsync();
	});

	/// <summary>Looks at the server; does nothing while a start or stop is going on.</summary>
	public async Task TickAsync()
	{
		if (!await _gate.WaitAsync(0)) return;
		try
		{
			var (probe, status) = await Server.ProbeAsync();
			if (probe == Probe.Running)
			{
				if (Current.State != ServerState.Running) { _wanted = true; _runningSince = _now(); } // also one that was started by hand
				if (_now() - _runningSince > Healthy) _failures = 0;
				Set(new(ServerState.Running, status));
				return;
			}
			if (!_wanted) { Set(new(ServerState.Stopped)); return; }
			if (Current.State == ServerState.Running)
			{
				// one missed answer is not a crash: a busy computer. It is one when our process ended, or it stays silent
				if (Server.OwnProcessEnded != true && (await Server.ProbeAsync()).Probe == Probe.Running) return;
				Failed("The server stopped unexpectedly." + (Server.Output.Length > 0 ? "\n" + Server.Output : ""));
				return;
			}
			if (Current.State == ServerState.Failed && _now() >= Current.NextTry) await TryStartAsync();
		}
		finally { _gate.Release(); }
	}

	private async Task TryStartAsync()
	{
		Set(new(ServerState.Starting));
		try
		{
			var status = await Server.StartAsync();
			_runningSince = _now();
			Set(new(ServerState.Running, status));
		}
		catch (Exception e) when (e is InvalidOperationException or System.ComponentModel.Win32Exception or IOException or UnauthorizedAccessException)
		{
			Failed(e.Message);
		}
	}

	private void Failed(string error)
	{
		_failures++;
		Set(new(ServerState.Failed, Error: error, NextTry: _now() + Pause(_failures)));
	}

	private async Task ExclusiveAsync(Func<Task> work)
	{
		await _gate.WaitAsync();
		try { await work(); }
		finally { _gate.Release(); }
	}
}
