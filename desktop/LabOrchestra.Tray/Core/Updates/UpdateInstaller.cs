using System.Diagnostics;
using System.Text.Json;

namespace LabOrchestra.Tray.Core.Updates;

/// <summary>A version that is ready to be switched to, and what that would do to the setup.</summary>
public sealed record Prepared(string Kind, string From, string To, string Source, Findings Findings);

/// <summary>The part of an update that happens in the running tray app, with the server still running: get the new version, check it against the
/// setup, and hand the switching over to a copy of this app (<see cref="UpdateApplier"/>), since a program cannot well replace itself.</summary>
public sealed class UpdateInstaller(Installation installation, InstalledRelease running, LauncherConfig config)
{
	private string Current => installation.CurrentRoot(running.Version);

	public async Task<Prepared> PrepareUpdateAsync(UpdateResult update, IProgress<string>? progress, CancellationToken cancel)
	{
		if (update is not { State: UpdateState.Available or UpdateState.Older, Version: { } version, Package: { } package }) throw new UpdateException("There is no download for this kind of computer.");
		if (update.Layout > InstallLayout.Version) throw new UpdateException($"LabOrchestra {version} cannot be installed over this version: download it and install it by hand.");
		var staging = Path.Combine(installation.Staging, version);
		Installation.Remove(staging);
		Directory.CreateDirectory(staging);
		// the archive, what is unpacked from it, and some room
		if (new DriveInfo(Path.GetFullPath(staging)).AvailableFreeSpace is var free && free < package.Size * 5)
			throw new UpdateException($"There is not enough free space where LabOrchestra is installed: {package.Size * 5 / 1e9:0.0} GB are needed, {free / 1e9:0.0} GB are free.");
		var archive = Path.Combine(staging, package.Url.EndsWith(".zip", StringComparison.OrdinalIgnoreCase) ? "package.zip" : package.Url.EndsWith(".dmg", StringComparison.OrdinalIgnoreCase) ? "package.dmg" : "package.tar.gz");
		var last = -1;
		await UpdateFiles.DownloadAsync(package, archive, new Immediate<double>(part =>
		{
			if ((int)(part * 100) is var percent && percent != last) progress?.Report($"Downloading… {last = percent} %");
		}), cancel);
		progress?.Report("Unpacking…");
		var unpacked = await UpdateFiles.UnpackAsync(archive, Path.Combine(staging, "unpacked"), cancel);
		File.Delete(archive);
		var source = installation.IsBundle
			? Directory.GetDirectories(unpacked, "*.app").SingleOrDefault() ?? throw new UpdateException("The package has no application in it.")
			: Path.Combine(unpacked, InstallLayout.VersionsFolder, version);
		var found = installation.ReleaseOf(source);
		if (found is null || found.Version != version || found.Platform != running.Platform || !File.Exists(installation.TrayProgram(source)) || !File.Exists(installation.ServerProgram(source)))
			throw new UpdateException($"The package is not LabOrchestra {version} for {running.Platform}.");
		return new(update.State == UpdateState.Older ? "downgrade" : "update", running.Version, version, source, await CheckAsync(source, progress, cancel));
	}

	public async Task<Prepared> PrepareRollbackAsync(string version, IProgress<string>? progress, CancellationToken cancel)
	{
		if (!installation.Kept(running.Version).Contains(version)) throw new UpdateException($"LabOrchestra {version} is not kept on this computer.");
		var source = installation.KeptRoot(version);
		return new("rollback", running.Version, version, source, await CheckAsync(source, progress, cancel));
	}

	private Task<Findings> CheckAsync(string source, IProgress<string>? progress, CancellationToken cancel)
	{
		progress?.Report("Checking your setup with the other version…");
		return PreflightRunner.CompareAsync(installation.ReleaseFolder(source), installation.ServerProgram(source),
			installation.ReleaseFolder(Current), installation.ServerProgram(Current), config.File, progress, cancel);
	}

	/// <summary>Starts the copy of this app that switches. The caller then ends this app <b>without</b> stopping the server: the copy does that.</summary>
	public void HandOver(Prepared prepared, string? configFile, bool headless, bool hidden)
	{
		var folder = Path.Combine(installation.Staging, "helper");
		Installation.Remove(folder);
		Directory.CreateDirectory(folder);
		var program = Environment.ProcessPath!;
		var copy = Path.Combine(folder, Path.GetFileName(program));
		File.Copy(program, copy); // the release's tray app is one file
		var plan = new UpdatePlan(prepared.Kind, prepared.From, prepared.To, installation.IsBundle, installation.Root, prepared.Source,
			configFile is null ? null : Path.GetFullPath(configFile), Environment.ProcessId, headless, hidden);
		var planFile = Path.Combine(folder, "plan.json");
		File.WriteAllText(planFile, JsonSerializer.Serialize(plan, UpdateJson.Default.UpdatePlan));
		var info = new ProcessStartInfo(copy) { UseShellExecute = false, CreateNoWindow = true, RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true, WorkingDirectory = folder };
		info.ArgumentList.Add("--apply-update");
		info.ArgumentList.Add(planFile);
		ServerController.KeepOwnHandles(); // it outlives this program, and must not keep a script's pipes open
		using var helper = Process.Start(info) ?? throw new UpdateException("The installer did not start.");
	}

	// Progress<T> posts to the thread pool and may deliver out of order
	private sealed class Immediate<T>(Action<T> action) : IProgress<T>
	{
		public void Report(T value) => action(value);
	}
}
