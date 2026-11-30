using System.Security.Cryptography;
using System.Text;

namespace LabOrchestra.Tray.Core;

/// <summary>Holds a lock file while the tray app runs; the system releases it also when the app crashes.</summary>
public static class SingleInstance
{
	public static IDisposable? TryTake(string? configFile)
	{
		var folder = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "LabOrchestra");
		Directory.CreateDirectory(folder);
		var key = configFile is null ? "default" : Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(Path.GetFullPath(configFile))))[..12].ToLowerInvariant();
		try { return new FileStream(Path.Combine(folder, $"tray-{key}.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None); }
		catch (IOException) { return null; }
	}
}
