using System.Diagnostics;
using System.Text.Json;

namespace LabOrchestra.Tray.Core.Updates;

/// <summary>
/// Switches to another version. Runs without windows in a copy of the tray app that did the preparation (<c>--apply-update &lt;plan&gt;</c>), so
/// that no file of any version is in use. In order: wait until that tray app has ended; refuse while something is being measured; stop the
/// server; back up the settings; put the other version in place; start its tray app and wait until it says it works, and that it still does a
/// little later. Then it is committed. <b>If anything goes wrong after the server was stopped, the version before is put back with the
/// settings it had, and started.</b> The outcome goes to update-state.json and logs/update.log.
/// </summary>
public sealed class UpdateApplier(UpdatePlan plan)
{
	private static readonly TimeSpan ReportWithin = TimeSpan.FromSeconds(150);
	private static readonly TimeSpan StaysHealthy = TimeSpan.FromSeconds(10);

	private readonly Installation _installation = new(plan.Bundle, plan.Root);
	private StreamWriter? _log;

	public static async Task<int> RunAsync(string planFile)
	{
		var plan = UpdateJson.TryRead(planFile, UpdateJson.Default.UpdatePlan);
		if (plan is null) { Console.Error.WriteLine($"{planFile} is not a plan for an update"); return 2; }
		return await new UpdateApplier(plan).ApplyAsync(planFile) ? 0 : 1;
	}

	private void Log(string line)
	{
		if (line.Contains("#token=", StringComparison.Ordinal)) return; // the login line holds the passphrase
		try
		{
			lock (this) _log?.WriteLine($"{DateTime.Now:yyyy-MM-dd HH:mm:ss} {line}");
		}
		catch (Exception e) when (e is IOException or ObjectDisposedException) { }
	}

	private async Task<bool> ApplyAsync(string planFile)
	{
		var config = LauncherConfig.Load(plan.ConfigFile);
		var logs = Path.Combine(config.DataDir, "logs");
		Directory.CreateDirectory(logs);
		using var log = _log = new StreamWriter(new FileStream(Path.Combine(logs, "update.log"), FileMode.Append, FileAccess.Write, FileShare.ReadWrite)) { AutoFlush = true };
		Log($"{plan.Kind} from {plan.From} to {plan.To} in {plan.Root}");

		var current = _installation.CurrentRoot(plan.From);
		IDisposable? lockHeld = null;
		Backup? backup = null;
		Process? newTray = null;
		var stopped = false;
		var put = false;
		try
		{
			await WaitForOldTrayAsync();
			// while this is held, a tray app that somebody starts now does not start a server of its own
			lockHeld = await TakeLockAsync();

			string[] failingBefore;
			using (var server = new ServerController(config, _installation.ServerProgram(current)))
			{
				var (probe, status) = await server.ProbeAsync();
				if (probe == Probe.Foreign) throw new UpdateException($"Something else answers at {config.BaseUrl}. Nothing was changed.");
				if (status?.Busy is { } busy) throw new UpdateException($"{busy} Nothing was changed: try again when it has ended.");
				failingBefore = status?.DevicesFailing ?? [];
				Log("stopping the server");
				stopped = true;
				await server.StopAsync();
				if ((await server.ProbeAsync()).Probe != Probe.Nothing) throw new UpdateException("The server did not stop.");
			}
			backup = Backup.Create(config, plan.From, DateTime.Now);
			Log($"settings backed up to {backup.Folder}");
			var place = _installation.Put(plan.Source, plan.From, plan.To);
			put = true;
			Log($"{plan.To} is at {place}");

			lockHeld.Dispose();
			lockHeld = null;
			var report = Path.Combine(Path.GetDirectoryName(planFile)!, "report.json");
			File.Delete(report);
			newTray = StartTray(_installation.TrayProgram(place), report);
			var pid = await WaitForReportAsync(newTray, report);
			Log($"{plan.To} reports that its server runs (pid {pid}); watching it for a moment");
			await Task.Delay(StaysHealthy);
			string[] failingNow;
			using (var server = new ServerController(config, _installation.ServerProgram(place)))
			{
				var (probe, status) = await server.ProbeAsync();
				if (probe != Probe.Running || status!.Pid != pid) throw new UpdateException($"The server of {plan.To} did not keep running.");
				if (!plan.Headless && newTray.HasExited) throw new UpdateException($"The tray app of {plan.To} ended again.");
				failingNow = status.DevicesFailing;
			}
			_installation.Commit(plan.From, plan.To);
			Log("committed");
			new UpdateOutcome(1, plan.Kind, plan.From, plan.To, true, null, backup.Folder, failingNow.Except(failingBefore).ToArray(), false).Write(config.DataDir);
			return true;
		}
		catch (Exception e) // whatever it is: back to what worked
		{
			Log($"failed: {e}");
			var message = e is UpdateException ? e.Message : $"{e.GetType().Name}: {e.Message}";
			try
			{
				if (put)
				{
					await StopNewVersionAsync(config, newTray);
					lockHeld ??= await TakeLockAsync();
					_installation.PutBack(plan.Source, plan.From, plan.To);
					backup!.Restore();
					Log($"{plan.From} is back in place, with its settings");
				}
			}
			catch (Exception again)
			{
				Log($"going back failed: {again}");
				message += $"\n\nGoing back to {plan.From} failed too: {again.Message}. The settings from before are in {backup?.Folder}; see {Path.Combine(logs, "update.log")}.";
			}
			new UpdateOutcome(1, plan.Kind, plan.From, plan.To, false, message, backup?.Folder, [], false).Write(config.DataDir);
			lockHeld?.Dispose();
			lockHeld = null;
			// the tray app ended to make room: start it again, whether the server was stopped or not
			try
			{
				Log($"starting {plan.From} again{(stopped ? "" : " (its server was left as it was)")}");
				using var old = StartTray(_installation.TrayProgram(current), Path.Combine(Path.GetDirectoryName(planFile)!, "report-old.json"));
				if (plan.Headless) await old.WaitForExitAsync(new CancellationTokenSource(ReportWithin).Token);
			}
			catch (Exception again) { Log($"{plan.From} did not start: {again.Message}"); }
			return false;
		}
		finally { lockHeld?.Dispose(); }
	}

	private async Task WaitForOldTrayAsync()
	{
		try
		{
			using var old = Process.GetProcessById(plan.WaitForPid);
			using var limit = new CancellationTokenSource(TimeSpan.FromSeconds(30));
			await old.WaitForExitAsync(limit.Token);
		}
		catch (ArgumentException) { } // ended already
		catch (OperationCanceledException) { throw new UpdateException("The tray app did not end. Nothing was changed."); }
	}

	private async Task<IDisposable> TakeLockAsync()
	{
		for (var i = 0; i < 60; i++)
		{
			if (SingleInstance.TryTake(plan.ConfigFile) is { } taken) return taken;
			await Task.Delay(500);
		}
		throw new UpdateException("Another LabOrchestra tray app is running.");
	}

	private Process StartTray(string program, string report)
	{
		var info = new ProcessStartInfo(program) { UseShellExecute = false, CreateNoWindow = true, RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true, WorkingDirectory = Path.GetDirectoryName(program)! };
		var arguments = plan.Headless ? ["--command", "take-over", "--report", report] : new List<string> { "--updated", report };
		if (!plan.Headless && plan.Hidden) arguments.Add("--hidden");
		if (plan.ConfigFile is not null) arguments.AddRange(["--config", plan.ConfigFile]);
		foreach (var argument in arguments) info.ArgumentList.Add(argument);
		var process = new Process { StartInfo = info };
		process.OutputDataReceived += (_, e) => { if (e.Data is { Length: > 0 } line) Log("  " + line); };
		process.ErrorDataReceived += (_, e) => { if (e.Data is { Length: > 0 } line) Log("  " + line); };
		process.Start();
		process.BeginOutputReadLine();
		process.BeginErrorReadLine();
		return process;
	}

	/// <summary>Waits for the new version to say that its server runs; returns the server's process id.</summary>
	private async Task<int> WaitForReportAsync(Process tray, string file)
	{
		var end = DateTime.UtcNow + ReportWithin;
		while (true)
		{
			var ended = tray.HasExited; // looked at first: a report written just before the end is still read
			if (UpdateJson.TryRead(file, UpdateJson.Default.HandoverReport) is { } report)
				return report.Ok ? report.Pid : throw new UpdateException($"{plan.To} could not start its server: {report.Problem}");
			if (ended) throw new UpdateException($"The tray app of {plan.To} ended before it was ready (code {tray.ExitCode}).");
			if (DateTime.UtcNow > end) throw new UpdateException($"{plan.To} did not become ready in {ReportWithin.TotalSeconds:0} s.");
			await Task.Delay(300);
		}
	}

	private async Task StopNewVersionAsync(LauncherConfig config, Process? tray)
	{
		var place = _installation.IsBundle ? _installation.Root : _installation.KeptRoot(plan.To);
		using var server = new ServerController(config, _installation.ServerProgram(place));
		var answers = (await server.ProbeAsync()).Probe == Probe.Running;
		if (tray is { HasExited: false })
		{
			// first the tray app alone (it would start the server again), so that the server can end in order; if it does not answer, all of it
			tray.Kill(entireProcessTree: !answers);
			await tray.WaitForExitAsync(new CancellationTokenSource(TimeSpan.FromSeconds(20)).Token);
		}
		if (answers) await server.StopAsync();
		// whatever of the new version is still there (a server that hangs without answering) holds files and maybe hardware
		var prefix = Path.GetFullPath(place) + Path.DirectorySeparatorChar;
		foreach (var name in new[] { "LabOrchestra.Server", "LabOrchestra" })
			foreach (var process in Process.GetProcessesByName(name))
				using (process)
				{
					try
					{
						if (process.Id != Environment.ProcessId && process.MainModule?.FileName is { } path && path.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
						{
							process.Kill(entireProcessTree: true);
							process.WaitForExit(10_000);
						}
					}
					catch (Exception e) when (e is InvalidOperationException or System.ComponentModel.Win32Exception) { }
				}
	}
}
