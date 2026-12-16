using System.Text.Json;
using System.Text.RegularExpressions;

namespace LabOrchestra.Server.Network;

/// <summary>Which devices of devices.json use an address in their options ("used by" of the instrument network): every text in an entry's config is
/// searched for it as a whole address, so <c>"192.168.50.2"</c> is found in <c>"TCPIP::192.168.50.2::INSTR"</c> and <c>"192.168.50.2:5025"</c>, not in
/// <c>"192.168.50.20"</c>.</summary>
public static class AddressUses
{
	public static List<string> Find(string ip, IReadOnlyDictionary<string, DeviceConfig> devices)
	{
		var whole = new Regex($"(?<![0-9.]){Regex.Escape(ip)}(?![0-9]|\\.[0-9])");
		return devices.Where(d => d.Value.Config?.Values.Any(v => Contains(v, whole)) == true).Select(d => d.Key).Order(StringComparer.Ordinal).ToList();
	}

	private static bool Contains(JsonElement value, Regex whole) => value.ValueKind switch
	{
		JsonValueKind.String => whole.IsMatch(value.GetString()!),
		JsonValueKind.Array => value.EnumerateArray().Any(v => Contains(v, whole)),
		JsonValueKind.Object => value.EnumerateObject().Any(p => Contains(p.Value, whole)),
		_ => false,
	};
}
