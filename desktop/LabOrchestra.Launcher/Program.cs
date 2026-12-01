using System.Diagnostics;
using System.Runtime.InteropServices;
using LabOrchestra.Tray.Core;

// The fixed place of an installed LabOrchestra on Windows and Linux (see InstallLayout): it starts the tray app of the current version with the
// same arguments and ends. Keep it this small: updates do not replace it.
try
{
	var program = Path.Combine(InstallLayout.CurrentVersionFolder(AppContext.BaseDirectory), InstallLayout.ProgramName);
	var start = new ProcessStartInfo(program) { UseShellExecute = false };
	foreach (var argument in args) start.ArgumentList.Add(argument);
	using var process = Process.Start(start) ?? throw new InvalidOperationException($"{program} did not start");
	// the commands without a window are for scripts, which want their result
	if (!args.Contains("--command") && !args.Contains("--ui-check")) return 0;
	process.WaitForExit();
	return process.ExitCode;
}
catch (Exception e)
{
	Console.Error.WriteLine(e.Message);
	if (OperatingSystem.IsWindows()) Native.MessageBox(0, e.Message, "LabOrchestra does not start", 0x10 /* error icon */);
	return 1;
}

internal static partial class Native
{
	[LibraryImport("user32.dll", EntryPoint = "MessageBoxW", StringMarshalling = StringMarshalling.Utf16)]
	internal static partial int MessageBox(nint window, string text, string title, uint type);
}
