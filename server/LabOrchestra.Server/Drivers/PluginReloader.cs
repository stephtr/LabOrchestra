using LabOrchestra.Server.Recording;
using LabOrchestra.Server.Supervision;

namespace LabOrchestra.Server.Drivers;

/// <summary>Looks at the plugin folders every two seconds: a plugin that appears is loaded, one that changes is replaced and one that goes is
/// unloaded, while the server runs (see <see cref="DriverCatalog"/>). A change is taken when the file has not changed for one look (a build
/// writes it for a moment), and not while a recording is going on: the devices of the plugin stop for the swap, which would cut it.</summary>
public sealed class PluginReloader(DriverCatalog catalog, WorkerSupervisor supervisor, Workspace workspace, RecordingService recordings, ILogger<PluginReloader> log) : BackgroundService
{
	private IReadOnlyList<PluginChange> _last = [];
	private bool _waitingForRecording;

	protected override async Task ExecuteAsync(CancellationToken stoppingToken)
	{
		using var timer = new PeriodicTimer(TimeSpan.FromSeconds(2));
		try
		{
			while (await timer.WaitForNextTickAsync(stoppingToken))
			{
				var now = catalog.Detect();
				var settled = now.Where(c => _last.Any(l => l.File == c.File && l.Removed == c.Removed && l.IsNew == c.IsNew)).ToList();
				_last = now;
				if (settled.Count == 0) continue;
				if (recordings.Status().ContainsKey("name"))
				{
					if (!_waitingForRecording) log.LogInformation("A plugin changed: waiting for the recording to end before it is replaced");
					_waitingForRecording = true;
					continue;
				}
				_waitingForRecording = false;
				foreach (var change in settled) await ApplyAsync(change);
			}
		}
		catch (OperationCanceledException) { }
	}

	private async Task ApplyAsync(PluginChange change)
	{
		var name = Path.GetFileName(change.File);
		var affected = workspace.Devices.Where(d => d.Value.Driver is not null && change.Drivers.Contains(d.Value.Driver)).Select(d => d.Key).ToList();
		try
		{
			if (affected.Count > 0) await supervisor.SuspendAsync(affected, $"The plugin {name} is being replaced");
			var before = catalog.Names.ToHashSet();
			// a build may still be writing: the stamp is taken again by Apply, and a plugin that does not load is tried again when the file changes
			await Task.Run(() => catalog.Apply(change));
			log.LogInformation("The plugin {Plugin} was {What}", name, change.Removed ? "unloaded" : change.IsNew ? "loaded" : "replaced");
			if (affected.Count > 0) await supervisor.ResumeAsync(affected);
			await supervisor.RestartFailedDriverDevicesAsync(catalog.Names.Except(before).ToList()); // devices that waited for a driver that now exists
		}
		catch (Exception e)
		{
			log.LogError(e, "The plugin {Plugin} could not be replaced", name);
			if (affected.Count > 0) await supervisor.ResumeAsync(affected);
		}
	}
}
