namespace LabOrchestra.Tray.Core;

/// <summary>What the setup dialog says about a folder the user picked.</summary>
public static class FolderAdvice
{
	/// <summary>The name of the service that probably synchronizes the folder (judged by its path), or null.</summary>
	public static string? SyncedBy(string folder)
	{
		var parts = folder.Replace('\\', '/').Split('/', StringSplitOptions.RemoveEmptyEntries);
		if (parts.Any(p => p.StartsWith("OneDrive", StringComparison.OrdinalIgnoreCase))) return "OneDrive";
		if (parts.Any(p => p is "Mobile Documents" or "com~apple~CloudDocs" or "iCloudDrive" or "iCloud Drive")) return "iCloud";
		if (parts.Any(p => p.StartsWith("Dropbox", StringComparison.OrdinalIgnoreCase))) return "Dropbox";
		if (parts.Any(p => p is "Google Drive" or "GoogleDrive" or "My Drive")) return "Google Drive";
		return null;
	}

	/// <summary>Free space on the drive of a folder (which need not exist yet), in bytes; null if it cannot be told.</summary>
	public static long? FreeSpace(string folder)
	{
		try
		{
			var existing = new DirectoryInfo(Path.GetFullPath(folder));
			while (existing is not null && !existing.Exists) existing = existing.Parent;
			if (existing is null) return null;
			return new DriveInfo(OperatingSystem.IsWindows() ? Path.GetPathRoot(existing.FullName)! : existing.FullName).AvailableFreeSpace;
		}
		catch (Exception e) when (e is IOException or ArgumentException or UnauthorizedAccessException or NotSupportedException) { return null; }
	}

	public static string Describe(long bytes) => bytes >= 1L << 40 ? $"{bytes / (double)(1L << 40):0.0} TB" : $"{bytes / (double)(1L << 30):0} GB";
}
