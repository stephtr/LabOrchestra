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

	/// <summary>Unpacks a package into an empty folder and returns its one folder. (.NET refuses entries that would land outside it.)</summary>
	public static async Task<string> UnpackAsync(string archive, string folder, CancellationToken cancel)
	{
		Directory.CreateDirectory(folder);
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
}
