using System.Diagnostics;
using System.Formats.Tar;
using System.IO.Compression;
using System.Net;
using System.Security.Cryptography;

namespace LabOrchestra.Tray.Core.Updates;

/// <summary>Gets a package and unpacks it. Nothing of it is unpacked, let alone run, before it is exactly the file that was signed: its size
/// and checksum come from the signed version file.</summary>
public static class UpdateFiles
{
	public static async Task DownloadAsync(UpdatePackage package, string file, IProgress<double>? progress, CancellationToken cancel, HttpMessageHandler? handler = null)
	{
		SignedManifest.Check(package);
		Directory.CreateDirectory(Path.GetDirectoryName(file)!);
		using var http = handler is null ? new HttpClient() : new HttpClient(handler, disposeHandler: false);
		http.Timeout = Timeout.InfiniteTimeSpan; // a slow line may take long; what is watched is that something keeps coming
		using var silence = CancellationTokenSource.CreateLinkedTokenSource(cancel);
		silence.CancelAfter(TimeSpan.FromSeconds(60));
		try
		{
			using var request = new HttpRequestMessage(HttpMethod.Get, package.Url);
			request.Headers.UserAgent.ParseAdd("LabOrchestra-update");
			using var response = await http.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, silence.Token);
			if (response.StatusCode != HttpStatusCode.OK) throw new UpdateException($"The download is not there: {package.Url} (HTTP {(int)response.StatusCode}).");
			using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
			long total = 0;
			await using (var source = await response.Content.ReadAsStreamAsync(silence.Token))
			await using (var target = new FileStream(file, FileMode.Create, FileAccess.Write))
			{
				var buffer = new byte[1 << 17];
				int read;
				while ((read = await source.ReadAsync(buffer, silence.Token)) > 0)
				{
					silence.CancelAfter(TimeSpan.FromSeconds(60));
					total += read;
					if (total > package.Size) throw new UpdateException("The download is larger than the signed package: it is not that file.");
					hash.AppendData(buffer, 0, read);
					await target.WriteAsync(buffer.AsMemory(0, read), silence.Token);
					progress?.Report((double)total / package.Size);
				}
			}
			if (total != package.Size || Convert.ToHexStringLower(hash.GetHashAndReset()) != package.Sha256)
				throw new UpdateException("The downloaded file is not the one that was signed (it is incomplete or was changed). It was not used.");
		}
		catch (Exception e)
		{
			File.Delete(file);
			if (e is OperationCanceledException && !cancel.IsCancellationRequested) throw new UpdateException("The download stopped: nothing came for a minute.");
			if (e is HttpRequestException) throw new UpdateException($"The download failed: {e.Message}");
			throw;
		}
	}

	/// <summary>Unpacks a package into an empty folder and returns its one folder. (.NET refuses entries that would land outside it.) A disk image
	/// (macOS) is mounted read-only and out of sight, its application copied with <c>ditto</c> (modes, links and the code seal stay), and detached.</summary>
	public static async Task<string> UnpackAsync(string archive, string folder, CancellationToken cancel)
	{
		Directory.CreateDirectory(folder);
		if (archive.EndsWith(".dmg", StringComparison.OrdinalIgnoreCase))
		{
			var target = Path.Combine(folder, "LabOrchestra");
			await Task.Run(() => UnpackDiskImage(archive, target), cancel);
			return target;
		}
		await Task.Run(() =>
		{
			if (archive.EndsWith(".zip", StringComparison.OrdinalIgnoreCase)) ZipFile.ExtractToDirectory(archive, folder);
			else
			{
				using var file = File.OpenRead(archive);
				using var unzipped = new GZipStream(file, CompressionMode.Decompress);
				TarFile.ExtractToDirectory(unzipped, folder, overwriteFiles: false); // keeps which files are programs
			}
		}, cancel);
		var inside = Directory.GetDirectories(folder);
		return inside.Length == 1 ? inside[0] : throw new UpdateException("The package does not look like a LabOrchestra release.");
	}

	private static void UnpackDiskImage(string image, string target)
	{
		var mount = Path.Combine(Path.GetDirectoryName(image)!, "mount");
		Directory.CreateDirectory(mount);
		Run("hdiutil", ["attach", image, "-nobrowse", "-readonly", "-noverify", "-noautoopen", "-mountpoint", mount]);
		try
		{
			var app = Path.Combine(mount, "LabOrchestra.app");
			if (!Directory.Exists(app)) throw new UpdateException("The package does not look like a LabOrchestra release.");
			Directory.CreateDirectory(target);
			Run("ditto", [app, Path.Combine(target, "LabOrchestra.app")]);
		}
		finally
		{
			try { Run("hdiutil", ["detach", mount, "-force"]); } catch (UpdateException) { /* the copy is what counts; a mount left behind is harmless */ }
		}
	}

	private static void Run(string program, string[] arguments)
	{
		var start = new ProcessStartInfo(program) { RedirectStandardOutput = true, RedirectStandardError = true };
		foreach (var a in arguments) start.ArgumentList.Add(a);
		using var process = Process.Start(start) ?? throw new UpdateException($"{program} did not start.");
		var error = process.StandardError.ReadToEndAsync();
		process.StandardOutput.ReadToEnd();
		process.WaitForExit();
		if (process.ExitCode != 0) throw new UpdateException($"{program} failed: {error.Result.Trim()}");
	}
}
