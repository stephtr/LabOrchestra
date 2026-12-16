using System.Diagnostics;
using System.Text.RegularExpressions;

namespace LabOrchestra.Server.Network.Dhcp;

/// <summary>
/// Who has a UDP port on this Windows computer, and whether Windows keeps it for itself. A bind that fails with "access denied" or "in use" says
/// nothing about who holds the port; here it is looked up with <c>netstat</c> (the process, and for <c>svchost</c> the Windows services in it, from
/// <c>tasklist /svc</c>) and <c>netsh int ipv4 show excludedportrange</c> (ranges that Hyper-V, WinNAT and Docker reserve). Neither needs administrator rights.
/// </summary>
public static partial class PortHolders
{
	/// <summary>The programs that have the UDP port ("name (process 1234)", services in brackets), or none where it could not be found out.</summary>
	public static List<string> Find(int port)
	{
		var found = new List<string>();
		if (!OperatingSystem.IsWindows()) return found;
		var ids = new SortedSet<int>();
		foreach (var line in Run("netstat", "-ano -p UDP").Split('\n'))
			if (NetstatLine().Match(line) is { Success: true } m && int.Parse(m.Groups[1].Value) == port) ids.Add(int.Parse(m.Groups[2].Value));
		foreach (var id in ids) found.Add(Describe(id));
		return found;
	}

	/// <summary>Whether Windows reserves the port (an excluded port range: a bind in it is refused as "access denied").</summary>
	public static bool IsReserved(int port)
	{
		if (!OperatingSystem.IsWindows()) return false;
		foreach (var line in Run("netsh", "int ipv4 show excludedportrange protocol=udp").Split('\n'))
			if (RangeLine().Match(line) is { Success: true } m && int.Parse(m.Groups[1].Value) <= port && port <= int.Parse(m.Groups[2].Value)) return true;
		return false;
	}

	private static string Describe(int id)
	{
		string name;
		try { name = Process.GetProcessById(id).ProcessName; } catch (Exception e) when (e is ArgumentException or InvalidOperationException) { return $"a program that has just ended (process {id})"; }
		if (!name.Equals("svchost", StringComparison.OrdinalIgnoreCase)) return $"{name} (process {id})";
		// "svchost.exe","1234","SharedAccess,Dnscache"
		var services = Run("tasklist", $"/svc /fi \"PID eq {id}\" /fo csv /nh").Split('\n').Select(l => l.Split("\",\"")).FirstOrDefault(p => p.Length >= 3)?[2].Trim().Trim('"');
		return string.IsNullOrWhiteSpace(services) || services == "N/A" ? $"{name} (process {id})" : $"a Windows service ({services}; process {id})";
	}

	private static string Run(string program, string arguments)
	{
		try
		{
			using var process = Process.Start(new ProcessStartInfo(program, arguments) { RedirectStandardOutput = true, RedirectStandardError = true, UseShellExecute = false, CreateNoWindow = true });
			if (process is null) return "";
			var output = process.StandardOutput.ReadToEndAsync();
			if (!process.WaitForExit(TimeSpan.FromSeconds(5))) { try { process.Kill(); } catch (InvalidOperationException) { } return ""; }
			return output.Result;
		}
		catch (Exception e) when (e is System.ComponentModel.Win32Exception or InvalidOperationException) { return ""; }
	}

	// "  UDP    192.168.0.1:67         *:*                                    1234"
	[GeneratedRegex(@"^\s*UDP\s+\S+:(\d+)\s+\*:\*\s+(\d+)\s*$")]
	private static partial Regex NetstatLine();

	// "     49152       65535" or "      1234        1234     *" (numbers only: the headings are in the system's language)
	[GeneratedRegex(@"^\s*(\d+)\s+(\d+)\s*\*?\s*$")]
	private static partial Regex RangeLine();
}
