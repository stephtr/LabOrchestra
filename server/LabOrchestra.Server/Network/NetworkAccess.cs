using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;

namespace LabOrchestra.Server.Network;

/// <summary>
/// Access for other computers: an HTTPS listener next to the local one, off by default (settings <c>network</c>, <c>network_names</c>,
/// <c>network_port</c>). When it cannot be set up (a bad name, a taken port, ...), the server runs for this computer only and says why:
/// a lab computer must not stop measuring because of the network.
/// </summary>
public sealed class NetworkAccess
{
	private const int ShortestPassphrase = 12;
	private readonly string _dataDir;
	private volatile X509Certificate2? _certificate;

	/// <summary>Asked for in the settings.</summary>
	public bool Wanted { get; }
	public int Port { get; } = NetworkNames.DefaultPort;
	public string[] Names { get; } = [];
	/// <summary>Why it does not work although it is wanted.</summary>
	public string? Problem { get; }
	/// <summary>Why the certificate is a new one since this start (other computers then have to trust it again).</summary>
	public string? NewCertificate { get; private set; }
	public X509Certificate2? Certificate => _certificate;
	public bool Active => _certificate is not null;

	public NetworkAccess(IConfiguration config, string dataDir, string passphrase, string localUrls)
	{
		_dataDir = dataDir;
		var wanted = config["network"];
		if (string.IsNullOrWhiteSpace(wanted)) return;
		if (!bool.TryParse(wanted, out var on)) { Wanted = true; Problem = $"The setting network must be true or false, not '{wanted}'."; return; }
		if (!(Wanted = on)) return;
		try
		{
			if (config["network_port"] is { Length: > 0 } text)
				Port = int.TryParse(text, out var port) && port is > 0 and < 65536 ? port : throw new InvalidOperationException($"network_port must be a port number, not '{text}'.");
			Names = NetworkNames.Parse(config["network_names"]);
			if (localUrls.Split(';').Any(u => u.TrimStart().StartsWith("https:", StringComparison.OrdinalIgnoreCase)))
				throw new InvalidOperationException("The setting urls has an https address of its own: use either that or network access.");
			if (passphrase.Length < ShortestPassphrase)
				throw new InvalidOperationException($"The passphrase is too short to be reachable from the network (at least {ShortestPassphrase} characters). Without the setting passphrase, a long random one is used.");
			CheckPortIsFree(Port);
			_certificate = ServerCertificate.LoadOrCreate(dataDir, Names, out var why);
			NewCertificate = why;
		}
		catch (Exception e) when (e is InvalidOperationException or IOException or UnauthorizedAccessException or CryptographicException) { Problem = e.Message; }
	}

	/// <summary>Kestrel would not start at all with a taken port, so this is looked at before. Both kinds of addresses: on macOS another program
	/// that listens for IPv4 only would not be noticed otherwise, and would get the connections.</summary>
	private static void CheckPortIsFree(int port)
	{
		foreach (var address in new[] { IPAddress.Any, IPAddress.IPv6Any })
		{
			if (address.Equals(IPAddress.IPv6Any) && !Socket.OSSupportsIPv6) continue;
			try
			{
				using var socket = new Socket(address.AddressFamily, SocketType.Stream, ProtocolType.Tcp);
				if (address.Equals(IPAddress.IPv6Any)) socket.DualMode = true;
				if (!OperatingSystem.IsWindows()) socket.SetSocketOption(SocketOptionLevel.Socket, SocketOptionName.ReuseAddress, true); // as Kestrel does: a just closed server is no obstacle
				else socket.ExclusiveAddressUse = true;
				socket.Bind(new IPEndPoint(address, port));
				socket.Listen();
			}
			catch (SocketException e) { throw new InvalidOperationException($"The network port {port} cannot be used ({e.Message}). Is another program or a second LabOrchestra using it? The setting network_port chooses another one."); }
		}
	}

	/// <summary>A new certificate with a new key, served from the next connection on (running ones go on).</summary>
	public void Renew()
	{
		if (!Active) throw new InvalidOperationException("Network access is not running.");
		_certificate = ServerCertificate.Create(_dataDir, Names); // the old one is not disposed: a connection may be using it right now
		NewCertificate = "it was renewed";
	}

	public Dictionary<string, object?> Describe()
	{
		var certificate = _certificate;
		var daysLeft = certificate is null ? (int?)null : (int)Math.Floor((certificate.NotAfter.ToUniversalTime() - DateTime.UtcNow).TotalDays);
		return new()
		{
			["wanted"] = Wanted,
			["active"] = certificate is not null,
			["problem"] = Problem,
			["port"] = Port,
			["names"] = Names,
			["urls"] = certificate is null ? [] : Names.Select(n => NetworkNames.Url(n, Port)).ToArray(),
			["fingerprint"] = certificate is null ? null : ServerCertificate.Fingerprint(certificate),
			["not_after"] = certificate?.NotAfter.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ", System.Globalization.CultureInfo.InvariantCulture),
			["days_left"] = daysLeft,
			["expires_soon"] = daysLeft is < ServerCertificate.WarnDays,
		};
	}
}
