namespace LabOrchestra.Server;

/// <summary>Puts a file that was written next to another in its place (so that a crash never leaves half a file). On Windows the replace
/// fails ("access denied", or a sharing violation) while another program has the target open without allowing a delete: an editor or git
/// reading it, the virus scanner, a script polling it. Such a hold lasts milliseconds, so the replace is tried again for up to a second
/// before the error reaches the caller (a view saved by the dashboard failed this way in the browser test).</summary>
public static class FileReplace
{
	public static void Move(string temporary, string file)
	{
		for (var attempt = 1; ; attempt++)
		{
			try
			{
				File.Move(temporary, file, overwrite: true);
				return;
			}
			catch (Exception e) when (attempt < 20 && OperatingSystem.IsWindows() && Held(e))
			{
				Thread.Sleep(50);
			}
		}
	}

	private static bool Held(Exception e) =>
		e is UnauthorizedAccessException || e is IOException and not FileNotFoundException and not DirectoryNotFoundException;
}
