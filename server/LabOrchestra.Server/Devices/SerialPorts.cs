using LabOrchestra.Sdk;
using System.Runtime.Versioning;
using Microsoft.Win32;

namespace LabOrchestra.Server.Devices;

/// <summary>The serial ports of this computer, for the drop-down of an option such as <c>port</c> (Python drivers say
/// <c>option_choices = {"port": "serial_ports"}</c>). The value is what a driver opens: <c>COM3</c>, or the path of the device file.</summary>
public static class SerialPorts
{
	public static List<Choice> Find()
	{
		var found = new List<Choice>();
		try
		{
			if (OperatingSystem.IsWindows()) found.AddRange(OnWindows());
			else found.AddRange(OnUnix());
		}
		catch (Exception e) when (e is IOException or UnauthorizedAccessException or System.Security.SecurityException)
		{
			// a list that cannot be read is an empty list: the dialog then offers a text field
		}
		return found;
	}

	[SupportedOSPlatform("windows")]
	private static IEnumerable<Choice> OnWindows()
	{
		using var key = Registry.LocalMachine.OpenSubKey(@"HARDWARE\DEVICEMAP\SERIALCOMM");
		if (key is null) yield break;
		foreach (var name in key.GetValueNames())
		{
			if (key.GetValue(name) is not string port) continue;
			var device = name.Split('\\').Last(); // "\Device\USBSER000" -> USBSER000: tells a USB adapter from a built-in port
			yield return new Choice(port, device.Length > 0 ? $"{port} ({device})" : port);
		}
	}

	private static IEnumerable<Choice> OnUnix()
	{
		// the names behind /dev/serial/by-id say which adapter it is (Linux)
		var described = new Dictionary<string, string>();
		if (Directory.Exists("/dev/serial/by-id"))
			foreach (var link in Directory.GetFiles("/dev/serial/by-id"))
				if (new FileInfo(link).ResolveLinkTarget(true) is { } target) described[target.FullName] = Path.GetFileName(link);
		var patterns = OperatingSystem.IsMacOS() ? new[] { "cu.*" } : new[] { "ttyUSB*", "ttyACM*", "ttyAMA*", "rfcomm*" };
		foreach (var pattern in patterns)
			foreach (var path in Directory.GetFiles("/dev", pattern).OrderBy(p => p, StringComparer.Ordinal))
			{
				if (path.Contains("Bluetooth-Incoming-Port") || path.EndsWith("debug-console")) continue;
				yield return new Choice(path, described.TryGetValue(path, out var by) ? $"{path} ({by})" : path);
			}
	}
}
