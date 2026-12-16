using System.ComponentModel;
using System.Diagnostics;

namespace LabOrchestra.Server.Network;

/// <summary>
/// The Windows Firewall rule that lets the requests of the instruments reach the DHCP server for instruments. A network without a gateway is in
/// Windows' Public profile, and the rule Windows makes when it asks is for the program's path, which every update changes; so LabOrchestra makes one
/// rule for the port (UDP 67, any program), once, with an administrator prompt (<see cref="Allow"/>). The status is read without administrator rights
/// through the firewall's COM interface (<c>HNetCfg.FwPolicy2</c>), and also names the rules that block LabOrchestra (made by Windows when its prompt
/// was cancelled: a block rule wins over every allow rule).
/// <para>For the tests on any system: <c>LABORCHESTRA_FIREWALL_TEST</c> = <c>missing</c>, <c>blocked</c> or <c>cancel</c> (the prompt is cancelled) makes a
/// firewall of the process's own; <see cref="Allow"/> then turns it to allowed.</para>
/// </summary>
public static class FirewallRule
{
	public const string RuleName = "LabOrchestra DHCP";
	private const int Port = 67;
	private const int Udp = 17, AnyProtocol = 256, Inbound = 1, Block = 0, AllowAction = 1, PublicProfile = 4;

	private static readonly string? Fake = Environment.GetEnvironmentVariable("LABORCHESTRA_FIREWALL_TEST") is { Length: > 0 } v ? v : null;
	private static bool _fakeAllowed;
	private static readonly Lock Gate = new();
	private static (DateTime At, Dictionary<string, object?> Status)? _cached;

	/// <summary>A blocking rule: its name and the program it is for.</summary>
	private sealed record Blocking(string Name, string Program);

	/// <summary><c>{state: allowed | missing | unknown, blocked: [names], problem}</c>; null where there is no Windows Firewall. Read at most every 5 s.</summary>
	public static Dictionary<string, object?>? Status()
	{
		if (Fake is null && !OperatingSystem.IsWindows()) return null;
		lock (Gate)
		{
			if (_cached is { } c && DateTime.UtcNow - c.At < TimeSpan.FromSeconds(5)) return c.Status;
			var status = Read(out _);
			_cached = (DateTime.UtcNow, status);
			return status;
		}
	}

	/// <summary>
	/// Makes the rule for the port and removes the UDP rules that block the server's program, in one administrator prompt. Throws
	/// <see cref="OperationCanceledException"/> when the prompt was cancelled.
	/// </summary>
	public static Dictionary<string, object?> Allow()
	{
		lock (Gate)
		{
			_cached = null;
			if (Fake is not null)
			{
				if (Fake == "cancel") throw new OperationCanceledException("The administrator prompt was cancelled, so the rule was not made.");
				_fakeAllowed = true;
				return Read(out _);
			}
			if (!OperatingSystem.IsWindows()) throw new PlatformNotSupportedException("There is no Windows Firewall on this computer.");
			Read(out var known);
			var lines = new List<string>();
			if (known.HasOwnRule) lines.Add($"advfirewall firewall delete rule name=\"{RuleName}\" dir=in"); // a disabled or changed one of ours
			lines.Add($"advfirewall firewall add rule name=\"{RuleName}\" dir=in action=allow protocol=UDP localport={Port} profile=any enable=yes description=\"Lets the instruments reach LabOrchestra's DHCP server for instruments.\"");
			// only the UDP rules: the TCP ones of the same program may allow network access to the dashboard
			foreach (var b in known.Blocking) lines.Add($"advfirewall firewall delete rule name=\"{b.Name}\" dir=in program=\"{b.Program}\" protocol=udp");
			var script = Path.Combine(Path.GetTempPath(), $"laborchestra-firewall-{Guid.NewGuid():N}.txt");
			File.WriteAllLines(script, lines);
			try
			{
				using var process = Process.Start(new ProcessStartInfo("netsh", $"-f \"{script}\"") { UseShellExecute = true, Verb = "runas", WindowStyle = ProcessWindowStyle.Hidden })
					?? throw new InvalidOperationException("netsh could not be started.");
				if (!process.WaitForExit(TimeSpan.FromSeconds(60))) throw new TimeoutException("netsh did not finish within 60 s.");
				if (process.ExitCode != 0) throw new InvalidOperationException($"netsh could not make the rule (exit code {process.ExitCode}).");
			}
			catch (Win32Exception e) when (e.NativeErrorCode == 1223) // ERROR_CANCELLED: the person said no
			{
				throw new OperationCanceledException("The administrator prompt was cancelled, so the rule was not made.");
			}
			finally { try { File.Delete(script); } catch (IOException) { } }
			var status = Read(out _);
			_cached = (DateTime.UtcNow, status);
			return status;
		}
	}

	private sealed class Known
	{
		public bool HasOwnRule;
		public List<Blocking> Blocking = [];
	}

	private static Dictionary<string, object?> Read(out Known known)
	{
		known = new Known();
		if (Fake is not null)
		{
			var blocked = Fake == "blocked" && !_fakeAllowed ? new List<string> { "LabOrchestra.Server" } : [];
			return Describe(_fakeAllowed ? "allowed" : "missing", blocked, null);
		}
		if (!OperatingSystem.IsWindows()) return Describe("unknown", [], "There is no Windows Firewall on this computer.");
		try
		{
			var allowed = false;
			var policy = Activator.CreateInstance(Type.GetTypeFromProgID("HNetCfg.FwPolicy2", throwOnError: true)!)!;
			foreach (dynamic rule in ((dynamic)policy).Rules)
			{
				string name = rule.Name ?? "";
				if (name == RuleName) known.HasOwnRule = true;
				if ((int)rule.Direction != Inbound || !(bool)rule.Enabled) continue;
				int protocol = rule.Protocol;
				if (protocol != Udp && protocol != AnyProtocol) continue;
				string? program = rule.ApplicationName;
				var action = (int)rule.Action;
				if (action == AllowAction && string.IsNullOrEmpty(program) && CoversPort((string?)rule.LocalPorts) && (name == RuleName || ((int)rule.Profiles & PublicProfile) != 0))
					allowed = true;
				else if (action == Block && IsOurs(program) && CoversPort((string?)rule.LocalPorts))
					known.Blocking.Add(new Blocking(name, program!));
			}
			return Describe(allowed ? "allowed" : "missing", known.Blocking.Select(b => b.Name).Distinct().ToList(), null);
		}
		catch (Exception e)
		{
			return Describe("unknown", [], $"The firewall's rules could not be read: {e.Message}");
		}
	}

	private static Dictionary<string, object?> Describe(string state, List<string> blocked, string? problem) =>
		new() { ["state"] = state, ["blocked"] = blocked, ["problem"] = problem };

	/// <summary>A program of LabOrchestra: the server of any version (they all live in the installation's <c>versions</c> folder).</summary>
	private static bool IsOurs(string? program) =>
		program is not null && (string.Equals(program, Environment.ProcessPath, StringComparison.OrdinalIgnoreCase)
			|| Path.GetFileName(program).Equals("LabOrchestra.Server.exe", StringComparison.OrdinalIgnoreCase));

	/// <summary>Whether a rule's local ports (<c>*</c>, <c>67</c>, <c>60-70</c>, lists of these) include the DHCP port.</summary>
	private static bool CoversPort(string? ports)
	{
		if (string.IsNullOrWhiteSpace(ports) || ports.Trim() == "*") return true;
		foreach (var part in ports.Split(',', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries))
		{
			var range = part.Split('-');
			if (range.Length == 1 && int.TryParse(range[0], out var one) && one == Port) return true;
			if (range.Length == 2 && int.TryParse(range[0], out var low) && int.TryParse(range[1], out var high) && low <= Port && Port <= high) return true;
		}
		return false;
	}
}
