using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using LabOrchestra.Server.Network.Dhcp;

namespace LabOrchestra.Server.Network;

/// <summary>
/// The instrument network: a small DHCP server for the network card that the lab's instruments are connected to. It writes down every device that asks
/// and answers only the ones that were allowed, each with the address it was given (so an instrument keeps its address and has a name here). Off by
/// default and bound to one network card, one without a gateway: the lab's other network must never get a second DHCP server.
/// Kept in <c>instrument-network.json</c> of the data folder (this computer's network, not the workspace's).
/// </summary>
public sealed partial class InstrumentNetwork
{
	private const int MostSeen = 200;
	/// <summary>The longest name: a host name's label (RFC 1123), which is what the device gets it as (option 12).</summary>
	public const int MostNameLength = 63;
	private static readonly TimeSpan DeclinePause = TimeSpan.FromMinutes(10);
	/// <summary>How often the page is told that devices were seen again (a new device, a conflict or a change by a person is told at once).</summary>
	private static readonly TimeSpan SeenEvery = TimeSpan.FromSeconds(10);
	private DateTime _notified = DateTime.MinValue;
	private bool _pending;
	private readonly HashSet<string> _warnedOutside = new();
	private static readonly TimeSpan SaveEvery = TimeSpan.FromSeconds(30);
	private readonly string _file;
	private readonly ILogger<InstrumentNetwork> _log;
	private readonly object _lock = new();
	private DateTime _saved = DateTime.MinValue;
	private bool _dirty;

	/// <param name="Declined">When the device last said that its address is taken by another device (DHCPDECLINE): it gets no answer for <see cref="DeclinePause"/>.</param>
	public sealed record Device(string Name, string Ip, DateTime? LastSeen, DateTime? Declined = null);
	public sealed record Seen(string? VendorClass, string? Hostname, string? RequestedIp, DateTime First, DateTime Last, int Count);

	private bool _enabled;
	private string? _adapter;
	private string _poolStart = "", _poolEnd = "";
	private int _leaseSeconds = 7 * 24 * 3600;
	private Dictionary<string, Device> _devices = new();
	private Dictionary<string, Seen> _seen = new();
	private HashSet<string> _ignored = new();

	/// <summary>Told when anything the page shows changed (settings, devices, the list of what was seen).</summary>
	public event Action? Changed;
	/// <summary>Told when a device that is neither allowed nor ignored asks for the first time (for a notification).</summary>
	public event Action<string, Seen>? NewDevice;

	public InstrumentNetwork(string dataDir, ILogger<InstrumentNetwork> log)
	{
		_file = Path.Combine(dataDir, "instrument-network.json");
		_log = log;
		Load();
	}

	public bool Enabled { get { lock (_lock) return _enabled; } }
	public string? AdapterId { get { lock (_lock) return _adapter; } }
	public int LeaseSeconds { get { lock (_lock) return _leaseSeconds; } }

	[GeneratedRegex("^[a-z][a-z0-9]*(_[a-z0-9]+)*$")]
	private static partial Regex SnakeCase();
	[GeneratedRegex("^([0-9a-f]{2}:){5}[0-9a-f]{2}$")]
	private static partial Regex MacAddress();

	private void Load()
	{
		if (!File.Exists(_file)) return;
		try
		{
			var json = JsonNode.Parse(File.ReadAllText(_file)) as JsonObject ?? throw new JsonException("not an object");
			_enabled = json["enabled"]?.GetValue<bool>() ?? false;
			_adapter = json["adapter"]?.GetValue<string>();
			_poolStart = json["pool_start"]?.GetValue<string>() ?? "";
			_poolEnd = json["pool_end"]?.GetValue<string>() ?? "";
			_leaseSeconds = json["lease_s"]?.GetValue<int>() ?? _leaseSeconds;
			foreach (var (mac, node) in json["devices"] as JsonObject ?? [])
				if (node is JsonObject d && d["name"]?.GetValue<string>() is { } name && d["ip"]?.GetValue<string>() is { } ip)
					_devices[mac] = new Device(name, ip, Time(d["last_seen"]), Time(d["declined"]));
			foreach (var node in json["ignored"] as JsonArray ?? []) if (node?.GetValue<string>() is { } mac) _ignored.Add(mac);
			foreach (var (mac, node) in json["seen"] as JsonObject ?? [])
				if (node is JsonObject s)
					_seen[mac] = new Seen(s["vendor_class"]?.GetValue<string>(), s["hostname"]?.GetValue<string>(), s["requested_ip"]?.GetValue<string>(),
						Time(s["first_seen"]) ?? DateTime.UtcNow, Time(s["last_seen"]) ?? DateTime.UtcNow, s["count"]?.GetValue<int>() ?? 1);
		}
		catch (Exception e) when (e is JsonException or InvalidOperationException or FormatException or IOException)
		{
			// the file is the user's list of devices: never replaced while it cannot be read
			_log.LogError("instrument-network.json could not be read ({Message}); the instrument network stays off until it is fixed or removed", e.Message);
			_enabled = false;
			Unreadable = e.Message;
		}
	}

	/// <summary>Why the file could not be read; it is then not written over.</summary>
	public string? Unreadable { get; private set; }

	private static DateTime? Time(JsonNode? node) => node?.GetValue<string>() is { } s && DateTime.TryParse(s, null, System.Globalization.DateTimeStyles.RoundtripKind, out var t) ? t.ToUniversalTime() : null;
	private static string Text(DateTime? time) => time is { } t ? t.ToUniversalTime().ToString("o") : "";

	private void Save(bool now)
	{
		if (Unreadable is not null) return;
		lock (_lock)
		{
			_dirty = true;
			if (!now && DateTime.UtcNow - _saved < SaveEvery) return;
			var json = new JsonObject
			{
				["version"] = 1, ["enabled"] = _enabled, ["adapter"] = _adapter, ["pool_start"] = _poolStart, ["pool_end"] = _poolEnd, ["lease_s"] = _leaseSeconds,
				["devices"] = new JsonObject(_devices.OrderBy(d => d.Value.Name).Select(d => KeyValuePair.Create<string, JsonNode?>(d.Key, new JsonObject { ["name"] = d.Value.Name, ["ip"] = d.Value.Ip, ["last_seen"] = d.Value.LastSeen is null ? null : Text(d.Value.LastSeen), ["declined"] = d.Value.Declined is null ? null : Text(d.Value.Declined) }))),
				["ignored"] = new JsonArray(_ignored.Order().Select(m => (JsonNode?)m).ToArray()),
				["seen"] = new JsonObject(_seen.OrderByDescending(s => s.Value.Last).Take(MostSeen).Select(s => KeyValuePair.Create<string, JsonNode?>(s.Key, new JsonObject
					{ ["vendor_class"] = s.Value.VendorClass, ["hostname"] = s.Value.Hostname, ["requested_ip"] = s.Value.RequestedIp, ["first_seen"] = Text(s.Value.First), ["last_seen"] = Text(s.Value.Last), ["count"] = s.Value.Count }))),
			};
			Directory.CreateDirectory(Path.GetDirectoryName(_file)!);
			var temporary = _file + ".tmp";
			File.WriteAllText(temporary, json.ToJsonString(new JsonSerializerOptions { WriteIndented = true, Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping }) + "\n");
			File.Move(temporary, _file, true);
			_saved = DateTime.UtcNow;
			_dirty = false;
		}
	}

	/// <summary>Writes what changed since the last write (called now and then, and when the server stops).</summary>
	public void Flush() { lock (_lock) if (_dirty) Save(now: true); }

	// ---- the network cards ----

	/// <param name="Index">The card's index for IPv4 (what a received packet says it came in on); -1 when not known (the tests' card).</param>
	public sealed record Adapter(string Id, string Name, string Description, IPAddress Address, IPAddress Mask, bool HasGateway, bool FromDhcp = false, int Index = -1)
	{
		/// <summary>Why the instrument network must not answer on this card, or null. A card with a router behind it is connected to a network that has a DHCP server
		/// of its own; one that gets its address from DHCP (Windows tells; a card that fell back to 169.254.x.x is one of them) is not a server whose address stays.
		/// A fixed 169.254.x.x address is the lab's choice (link-local networks are fine for instruments).</summary>
		public string? Unfit =>
			HasGateway ? $"{Name} has a gateway, so it is connected to a network with a router: the instrument network never answers there. Choose the card that only the instruments are connected to."
			: FromDhcp ? $"{Name} gets its address from DHCP (it may show 169.254.x.x while it finds no server). Give the card a fixed address in the network settings of the system (for example 192.168.50.1, mask 255.255.255.0): the instruments need a server whose own address does not change."
			: null;

		/// <summary>Something to check that does not stop the switch: only Windows tells whether an address is fixed, so a 169.254.x.x address elsewhere may be one the
		/// system took by itself.</summary>
		public string? Warning =>
			!OperatingSystem.IsWindows() && Index > 0 && Address.GetAddressBytes() is [169, 254, ..]
				? $"{Name} has an address in 169.254.x.x. The system cannot tell here whether it is fixed or one the system took by itself when it found no DHCP server: make sure it is a fixed address."
				: null;
	}

	/// <summary>Network cards that are up and have an IPv4 address.</summary>
	public static List<Adapter> Adapters()
	{
		// for the tests, which have no network card of their own to answer on: LABORCHESTRA_DHCP_TEST_ADAPTER=<address>/<mask> is the only card there is
		if (Environment.GetEnvironmentVariable("LABORCHESTRA_DHCP_TEST_ADAPTER") is { Length: > 0 } fake && fake.Split('/') is [var testAddress, var testMask])
			return [new Adapter("test", "test", "a network card for the tests", IPAddress.Parse(testAddress), IPAddress.Parse(testMask), false)];
		var found = new List<Adapter>();
		foreach (var nic in NetworkInterface.GetAllNetworkInterfaces())
		{
			if (nic.OperationalStatus != OperationalStatus.Up || nic.NetworkInterfaceType is NetworkInterfaceType.Loopback or NetworkInterfaceType.Tunnel) continue;
			var properties = nic.GetIPProperties();
			var address = properties.UnicastAddresses.FirstOrDefault(a => a.Address.AddressFamily == AddressFamily.InterNetwork && a.IPv4Mask is not null);
			if (address is null) continue;
			var gateway = properties.GatewayAddresses.Any(g => g.Address.AddressFamily == AddressFamily.InterNetwork && !g.Address.Equals(IPAddress.Any));
			var (fromDhcp, index) = (false, -1);
			try
			{
				var v4 = properties.GetIPv4Properties();
				index = v4.Index;
				fromDhcp = OperatingSystem.IsWindows() && v4.IsDhcpEnabled; // only Windows tells (elsewhere there is only the warning for 169.254.x.x)
			}
			catch (Exception e) when (e is NetworkInformationException or PlatformNotSupportedException) { }
			found.Add(new Adapter(nic.Id, nic.Name, nic.Description, address.Address, address.IPv4Mask!, gateway, fromDhcp, index));
		}
		return found;
	}

	public Adapter? CurrentAdapter() => AdapterId is { } id ? Adapters().FirstOrDefault(a => a.Id == id) : null;

	/// <summary>Why the instrument network cannot answer now, or null when it can (or is off).</summary>
	public string? Problem()
	{
		lock (_lock)
		{
			if (Unreadable is not null) return $"instrument-network.json cannot be read: {Unreadable}";
			if (!_enabled) return null;
		}
		var adapter = CurrentAdapter();
		if (adapter is null) return "The network card is not there (unplugged, or another card was chosen): choose the card of the instrument network.";
		return adapter.Unfit;
	}

	// ---- settings ----

	public void Configure(bool enabled, string? adapterId, string? poolStart, string? poolEnd, int? leaseSeconds)
	{
		lock (_lock)
		{
			if (Unreadable is not null) throw new InvalidOperationException($"instrument-network.json cannot be read ({Unreadable}): fix or remove the file first");
			var adapter = adapterId is null ? null : Adapters().FirstOrDefault(a => a.Id == adapterId) ?? throw new ArgumentException("There is no such network card (any more)");
			if (enabled && adapter?.Unfit is { } unfit) throw new ArgumentException(unfit);
			if (enabled && adapter is null) throw new ArgumentException("Choose the network card of the instrument network first");
			var (start, end) = (poolStart, poolEnd);
			if (adapter is not null && (string.IsNullOrWhiteSpace(start) || string.IsNullOrWhiteSpace(end))) (start, end) = DefaultPool(adapter);
			if (adapter is not null) CheckPool(adapter, start!, end!);
			if (leaseSeconds is { } l && l is < 60 or > 365 * 24 * 3600) throw new ArgumentException("The lease time must be between a minute and a year");
			(_enabled, _adapter, _poolStart, _poolEnd) = (enabled, adapterId, start ?? "", end ?? "");
			if (leaseSeconds is { } seconds) _leaseSeconds = seconds;
			Save(now: true);
		}
		Changed?.Invoke();
	}

	/// <summary>Host addresses 20 to 250 of the card's network (not the card's own), cut to what the network has when it is smaller than a /24; in 169.254.0.0/16 those
	/// of 169.254.1.x, since the first and the last 256 addresses of it are reserved (RFC 3927).</summary>
	private static (string, string) DefaultPool(Adapter a)
	{
		var network = Network(a.Address, a.Mask);
		if (IsLinkLocal(network)) network = FromNumber(Number(network) | 0x100);
		var lastHost = (Number(network) | ~Number(a.Mask)) - 1; // the broadcast address is none
		var end = Math.Min(Number(network) + 250, lastHost);
		var start = Math.Min(Number(network) + 20, end);
		return (FromNumber(start).ToString(), FromNumber(end).ToString());
	}

	private static bool IsLinkLocal(IPAddress ip) => ip.GetAddressBytes() is [169, 254, ..];

	/// <summary>The first and the last 256 addresses of 169.254.0.0/16 are not to be given out (RFC 3927, 2.1).</summary>
	private static bool IsReserved(IPAddress ip) => ip.GetAddressBytes() is [169, 254, 0 or 255, _];

	private static void CheckPool(Adapter a, string start, string end)
	{
		if (!IPAddress.TryParse(start, out var s) || !IPAddress.TryParse(end, out var e)) throw new ArgumentException("The addresses of the range must be IPv4 addresses");
		foreach (var ip in new[] { s, e })
			if (!Network(ip, a.Mask).Equals(Network(a.Address, a.Mask))) throw new ArgumentException($"{ip} is not in the network of {a.Name} ({a.Address}, mask {a.Mask})");
		if (Number(s) > Number(e)) throw new ArgumentException("The range starts after it ends");
		foreach (var ip in new[] { s, e })
			if (IsReserved(ip)) throw new ArgumentException($"{ip} is in a part of 169.254.0.0/16 that is reserved (169.254.0.x and 169.254.255.x): use 169.254.1.0 to 169.254.254.255");
	}

	private static uint Number(IPAddress ip) { var b = ip.GetAddressBytes(); return (uint)(b[0] << 24 | b[1] << 16 | b[2] << 8 | b[3]); }
	private static IPAddress FromNumber(uint n) => new([(byte)(n >> 24), (byte)(n >> 16), (byte)(n >> 8), (byte)n]);
	private static IPAddress Network(IPAddress ip, IPAddress mask) => FromNumber(Number(ip) & Number(mask));
	private static IPAddress Plus(IPAddress ip, uint n) => FromNumber(Number(ip) + n);

	// ---- devices ----

	/// <summary>Allows a device and gives it an address (the one it asked for or the next free one in the range when none is named) and a name.</summary>
	public Device Allow(string mac, string name, string? ip)
	{
		Writable();
		mac = mac.ToLowerInvariant();
		if (!MacAddress().IsMatch(mac)) throw new ArgumentException($"'{mac}' is not a hardware address (aa:bb:cc:dd:ee:ff)");
		if (!SnakeCase().IsMatch(name)) throw new ArgumentException($"The name '{name}' must be written like a device id: lowercase letters, digits and underscores, starting with a letter");
		if (name.Length > MostNameLength) throw new ArgumentException($"The name '{name}' is longer than {MostNameLength} characters");
		Device device;
		lock (_lock)
		{
			var adapter = CurrentAdapter() ?? throw new InvalidOperationException("Choose the network card of the instrument network first");
			if (_devices.FirstOrDefault(d => d.Value.Name == name && d.Key != mac) is { Key: not null } same && same.Value is not null)
				throw new ArgumentException($"The name '{name}' is used by {same.Key} already");
			IPAddress address;
			if (string.IsNullOrWhiteSpace(ip)) address = _devices.TryGetValue(mac, out var current) ? IPAddress.Parse(current.Ip) : FreeAddress(adapter, _seen.GetValueOrDefault(mac)?.RequestedIp);
			else
			{
				if (!IPAddress.TryParse(ip, out address!) || address.AddressFamily != AddressFamily.InterNetwork) throw new ArgumentException($"'{ip}' is not an IPv4 address");
				if (!Network(address, adapter.Mask).Equals(Network(adapter.Address, adapter.Mask))) throw new ArgumentException($"{address} is not in the network of {adapter.Name} ({adapter.Address}, mask {adapter.Mask})");
				if (address.Equals(adapter.Address)) throw new ArgumentException($"{address} is the address of this computer's network card");
				if (IsReserved(address)) throw new ArgumentException($"{address} is in a part of 169.254.0.0/16 that is reserved (169.254.0.x and 169.254.255.x): use 169.254.1.0 to 169.254.254.255");
				if (_devices.FirstOrDefault(d => d.Value.Ip == address.ToString() && d.Key != mac) is { Key: not null } taken && taken.Value is not null)
					throw new ArgumentException($"{address} belongs to {taken.Value.Name} ({taken.Key}) already");
			}
			// a new address clears a conflict the device reported; the same one keeps it
			device = _devices.TryGetValue(mac, out var before)
				? before with { Name = name, Ip = address.ToString(), Declined = before.Ip == address.ToString() ? before.Declined : null }
				: new Device(name, address.ToString(), _seen.GetValueOrDefault(mac)?.Last);
			_warnedOutside.Remove(mac);
			_devices[mac] = device;
			_ignored.Remove(mac);
			Save(now: true);
		}
		_log.LogInformation("Allowed {Mac} as {Name} with the address {Ip}", mac, device.Name, device.Ip);
		Changed?.Invoke();
		return device;
	}

	private IPAddress FreeAddress(Adapter adapter, string? preferred)
	{
		if (!IPAddress.TryParse(_poolStart, out var start) || !IPAddress.TryParse(_poolEnd, out var end)) (start, end) = (IPAddress.Parse(DefaultPool(adapter).Item1), IPAddress.Parse(DefaultPool(adapter).Item2));
		var used = _devices.Values.Select(d => d.Ip).ToHashSet();
		used.Add(adapter.Address.ToString());
		if (preferred is not null && IPAddress.TryParse(preferred, out var wanted) && Number(wanted) >= Number(start) && Number(wanted) <= Number(end) && !used.Contains(preferred)) return wanted;
		for (var n = Number(start); n <= Number(end); n++)
			if (!used.Contains(FromNumber(n).ToString())) return FromNumber(n);
		throw new InvalidOperationException($"The range {start} to {end} has no free address left");
	}

	public void Ignore(string mac)
	{
		Writable();
		mac = mac.ToLowerInvariant();
		lock (_lock) { _devices.Remove(mac); _ignored.Add(mac); Save(now: true); }
		Changed?.Invoke();
	}

	/// <summary>Removes a device from the allowed and the ignored (it shows as new again when it asks), and from what was seen.</summary>
	public void Forget(string mac)
	{
		Writable();
		mac = mac.ToLowerInvariant();
		lock (_lock) { _devices.Remove(mac); _ignored.Remove(mac); _seen.Remove(mac); Save(now: true); }
		Changed?.Invoke();
	}

	/// <summary>Takes a device off the ignored ones: it is listed as new at once (what was seen of it is kept).</summary>
	public void Unignore(string mac)
	{
		Writable();
		mac = mac.ToLowerInvariant();
		lock (_lock) { _ignored.Remove(mac); Save(now: true); }
		Changed?.Invoke();
	}

	/// <summary>A change by a person while the file cannot be read would only live in memory (it is never written over): refused instead.</summary>
	private void Writable()
	{
		if (Unreadable is not null) throw new InvalidOperationException($"instrument-network.json cannot be read ({Unreadable}): fix or remove the file first");
	}

	/// <summary>Why an allowed device gets no answer now, or null: an address outside the card's network (the card or its network changed), the card's own
	/// or a reserved one, or a conflict it reported in the last minutes. An older conflict is said, but it is answered again.</summary>
	private static string? DeviceProblem(Device d, Adapter? card, DateTime now)
	{
		if (card is not null && IPAddress.TryParse(d.Ip, out var ip))
		{
			if (!Network(ip, card.Mask).Equals(Network(card.Address, card.Mask)))
				return $"{d.Ip} is not in the network of {card.Name} ({card.Address}, mask {card.Mask}), so it gets no answer: give it an address there.";
			if (ip.Equals(card.Address)) return $"{d.Ip} is the address of this computer's network card, so it gets no answer: give it another one.";
			if (IsReserved(ip)) return $"{d.Ip} is in a reserved part of 169.254.0.0/16, so it gets no answer: give it another address.";
		}
		if (d.Declined is { } declined && now - declined < DeclinePause)
			return $"The device said that {d.Ip} is taken by another device on the network (one with a fixed address?). It gets no answer for {DeclinePause.TotalMinutes:0} minutes: give it another address, or find the device that has this one.";
		if (d.Declined is { } earlier)
			return $"The device said on {earlier.ToLocalTime():g} that {d.Ip} was taken by another device. Give it another address if it happens again.";
		return null;
	}

	/// <summary>What the page shows.</summary>
	public Dictionary<string, object?> Describe()
	{
		var adapters = Adapters();
		lock (_lock)
		{
			var current = _adapter is null ? null : adapters.FirstOrDefault(a => a.Id == _adapter);
			var pool = current is null ? (_poolStart, _poolEnd) : string.IsNullOrEmpty(_poolStart) ? DefaultPool(current) : (_poolStart, _poolEnd);
			return new()
			{
				["enabled"] = _enabled, ["adapter"] = _adapter, ["pool_start"] = pool.Item1, ["pool_end"] = pool.Item2, ["lease_s"] = _leaseSeconds,
				["problem"] = Problem(), ["address"] = current?.Address.ToString(),
				["adapters"] = adapters.Select(a => new Dictionary<string, object?> { ["id"] = a.Id, ["name"] = a.Name, ["description"] = a.Description, ["address"] = a.Address.ToString(), ["mask"] = a.Mask.ToString(), ["has_gateway"] = a.HasGateway, ["unfit"] = a.Unfit, ["warning"] = a.Warning }).ToList(),
				["devices"] = _devices.OrderBy(d => d.Value.Name).Select(d => new Dictionary<string, object?>
				{
					["mac"] = d.Key, ["name"] = d.Value.Name, ["ip"] = d.Value.Ip, ["last_seen"] = d.Value.LastSeen is null ? null : Text(d.Value.LastSeen),
					["vendor_class"] = _seen.GetValueOrDefault(d.Key)?.VendorClass, ["hostname"] = _seen.GetValueOrDefault(d.Key)?.Hostname,
					["problem"] = DeviceProblem(d.Value, current, DateTime.UtcNow),
					["web"] = d.Value.Ip is { Length: > 0 } ip ? WebOpen(ip) : null, // a web page on port 80: the page offers a button to open it
				}).ToList(),
				["unknown"] = _seen.Where(s => !_devices.ContainsKey(s.Key) && !_ignored.Contains(s.Key)).OrderByDescending(s => s.Value.Last).Select(s => Row(s.Key, s.Value)).ToList(),
				["ignored"] = _seen.Where(s => _ignored.Contains(s.Key)).OrderByDescending(s => s.Value.Last).Select(s => Row(s.Key, s.Value)).ToList(),
			};
		}
	}

	private static Dictionary<string, object?> Row(string mac, Seen s) => new() { ["mac"] = mac, ["vendor_class"] = s.VendorClass, ["hostname"] = s.Hostname, ["requested_ip"] = s.RequestedIp, ["first_seen"] = Text(s.First), ["last_seen"] = Text(s.Last), ["count"] = s.Count };

	// ---- answering ----

	private void Notify()
	{
		lock (_lock) { _pending = false; _notified = DateTime.UtcNow; }
		Changed?.Invoke();
	}

	/// <summary>Tells the page that devices were seen again, at most every <see cref="SeenEvery"/> (called every two seconds by the DHCP service): a device
	/// that asks every second would otherwise make every page fetch everything every second.</summary>
	public void Tick()
	{
		lock (_lock) if (!_pending || DateTime.UtcNow - _notified < SeenEvery) return;
		Notify();
	}

	/// <summary>Writes the request down and returns the answer for it, or null when nobody answers (a device that is not allowed gets none).</summary>
	public (DhcpType Type, IPAddress Address, List<(byte, byte[])> Options)? Handle(DhcpMessage request, IPAddress server, IPAddress mask)
	{
		var mac = request.Mac;
		if (request.Type is null || !MacAddress().IsMatch(mac)) return null;
		var now = DateTime.UtcNow;
		Device? device;
		Seen? isNew = null;
		var declined = false;
		lock (_lock)
		{
			_devices.TryGetValue(mac, out device);
			if (device is not null)
			{
				// DHCPDECLINE: the device found by ARP that its address is used by another one (RFC 2131, 4.4.1)
				declined = request.Type == DhcpType.Decline && (request.Address(50)?.ToString() ?? device.Ip) == device.Ip;
				device = device with { LastSeen = now, Declined = declined ? now : device.Declined };
				_devices[mac] = device;
			}
			var before = _seen.GetValueOrDefault(mac);
			var requested = request.Address(50)?.ToString() ?? (request.CiAddr.Equals(IPAddress.Any) ? before?.RequestedIp : request.CiAddr.ToString());
			var seen = new Seen(request.Text(60) ?? before?.VendorClass, request.Text(12) ?? before?.Hostname, requested, before?.First ?? now, now, (before?.Count ?? 0) + 1);
			_seen[mac] = seen;
			if (before is null && device is null && !_ignored.Contains(mac)) isNew = seen;
			if (_seen.Count > MostSeen * 2) foreach (var old in _seen.OrderBy(s => s.Value.Last).Take(_seen.Count - MostSeen).Select(s => s.Key).Where(m => !_devices.ContainsKey(m)).ToList()) _seen.Remove(old);
			Save(now: false);
		}
		if (isNew is not null) { _log.LogInformation("A new device asks for an address: {Mac} ({Class}{Name})", mac, isNew.VendorClass ?? "no vendor class", isNew.Hostname is null ? "" : ", " + isNew.Hostname); NewDevice?.Invoke(mac, isNew); }
		if (declined) _log.LogWarning("{Name} ({Mac}) says that its address {Ip} is taken by another device on the network; it gets no answer for {Minutes:0} minutes", device!.Name, mac, device.Ip, DeclinePause.TotalMinutes);
		if (isNew is not null || declined) Notify(); else lock (_lock) _pending = true; // only "last seen" changed: told with the next tick
		if (device is null || request.Type is not (DhcpType.Discover or DhcpType.Request)) return null;
		// no answer while its address does not fit the card or it reported a conflict a moment ago (said once in the log, and on the page)
		var card = new Adapter("", "the network card", "", server, mask, false);
		var recent = device with { Declined = device.Declined is { } d && now - d < DeclinePause ? d : null };
		if (DeviceProblem(recent, card, now) is { } problem)
		{
			bool first;
			lock (_lock) first = _warnedOutside.Add(mac);
			if (first) _log.LogWarning("{Name} ({Mac}) gets no answer: {Problem}", device.Name, mac, problem);
			return null;
		}
		lock (_lock) _warnedOutside.Remove(mac);

		var address = IPAddress.Parse(device.Ip);
		List<(byte, byte[])> Options() => [(1, mask.GetAddressBytes()), (12, System.Text.Encoding.ASCII.GetBytes(device.Name)), (51, DhcpMessage.Number((uint)LeaseSeconds)),
			(58, DhcpMessage.Number((uint)LeaseSeconds / 2)), (59, DhcpMessage.Number((uint)(LeaseSeconds * 7L / 8)))];
		switch (request.Type)
		{
			case DhcpType.Discover:
				return (DhcpType.Offer, address, Options());
			case DhcpType.Request:
				// the client picked another server's offer: nothing to say
				if (request.Address(54) is { } chosen && !chosen.Equals(server)) return null;
				var asked = request.Address(50) ?? (request.CiAddr.Equals(IPAddress.Any) ? null : request.CiAddr);
				return asked is not null && asked.Equals(address) ? (DhcpType.Ack, address, Options()) : (DhcpType.Nak, IPAddress.Any, [(56, System.Text.Encoding.ASCII.GetBytes($"{device.Name} has the address {address}"))]);
			default:
				return null;
		}
	}
}
