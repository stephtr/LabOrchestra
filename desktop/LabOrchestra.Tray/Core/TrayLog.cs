using System.Text;

namespace LabOrchestra.Tray.Core;

/// <summary>The tray app's own log: <c>&lt;data&gt;/logs/tray.log</c> (the server and the workers have theirs; the updater writes <c>update.log</c>).
/// Unhandled errors end up here, so that a crash leaves a reason. It never throws: a log that cannot be written must not become the next problem.</summary>
public static class TrayLog
{
	private const long MaxBytes = 1_000_000;
	private static readonly object Gate = new();
	private static string? _file;

	/// <summary>Starts logging into <paramref name="dataDir"/>/logs. The file is kept to about 1 MB (the one before is <c>tray.log.1</c>).</summary>
	public static void Start(string dataDir)
	{
		try
		{
			var logs = Path.Combine(dataDir, "logs");
			Directory.CreateDirectory(logs);
			var file = Path.Combine(logs, "tray.log");
			if (File.Exists(file) && new FileInfo(file).Length > MaxBytes) File.Move(file, file + ".1", overwrite: true);
			_file = file;
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException) { _file = null; }
		AppDomain.CurrentDomain.UnhandledException += (_, e) => Error("Unhandled exception (the app ends)", e.ExceptionObject as Exception);
		TaskScheduler.UnobservedTaskException += (_, e) => { Error("Task failed and nobody looked", e.Exception); e.SetObserved(); };
		Info($"Tray app {AppVersion.Text} started (process {Environment.ProcessId})");
	}

	public static void Info(string message) => Write("INFO ", message);

	public static void Error(string message, Exception? error = null) => Write("ERROR", error is null ? message : $"{message}: {error}");

	private static void Write(string level, string message)
	{
		if (_file is null) return;
		try
		{
			var line = new StringBuilder().Append(DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss.fff")).Append(' ').Append(level).Append(' ').Append(message).AppendLine().ToString();
			lock (Gate) File.AppendAllText(_file, line);
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException) { }
	}
}
