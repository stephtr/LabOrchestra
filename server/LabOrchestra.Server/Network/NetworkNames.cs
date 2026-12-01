using System.Net;
using System.Text.RegularExpressions;

namespace LabOrchestra.Server.Network;

/// <summary>The names under which other computers reach this one (also used by the tray app, which asks for them).</summary>
public static partial class NetworkNames
{
	public const int DefaultPort = 5443;

	[GeneratedRegex(@"^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")]
	private static partial Regex HostName();

	/// <summary>"lab-pc, lab-pc.local, 192.168.1.20" as a list, lower case, without repetitions. Throws with a message for the user.</summary>
	public static string[] Parse(string? text)
	{
		var names = (text ?? "").Split([',', ';', ' ', '\n'], StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
			.Select(n => n.TrimEnd('.').ToLowerInvariant()).Select(n => IPAddress.TryParse(n.Trim('[', ']'), out var ip) ? ip.ToString() : n).Distinct().ToArray();
		if (names.Length == 0) throw new InvalidOperationException("Network access needs at least one name or IP address under which other computers reach this one.");
		foreach (var name in names)
		{
			if (IPAddress.TryParse(name, out var address))
			{
				if (address.Equals(IPAddress.Any) || address.Equals(IPAddress.IPv6Any)) throw new InvalidOperationException($"'{name}' is not an address another computer can use.");
				continue;
			}
			// digits and dots only would be taken for an address that does not exist
			if (!HostName().IsMatch(name) || name.All(c => c is '.' or >= '0' and <= '9'))
				throw new InvalidOperationException($"'{name}' is not a computer name or IP address (no https://, no port, no *).");
		}
		return names;
	}

	public static string Url(string name, int port) => $"https://{(name.Contains(':') ? $"[{name}]" : name)}:{port}";
}
