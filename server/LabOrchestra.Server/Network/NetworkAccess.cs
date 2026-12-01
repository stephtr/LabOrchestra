using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;

namespace LabOrchestra.Server.Network;

/// <summary>
/// Access for other computers: an HTTPS listener next to the local one, off by default (settings <c>network</c>, <c>network_names</c>,
/// <c>network_port</c>), switched on, off or changed while the server runs. When it cannot be set up (a bad name, a taken port, ...), the server
/// runs for this computer only and says why: a lab computer must not stop measuring because of the network.
/// </summary>
public sealed class NetworkAccess
{
	private const int ShortestPassphrase = 12;
	private readonly string _dataDir, _passphrase;
	private readonly bool _ownHttps;
	private readonly object _apply = new();

	/// <summary>What is in force, replaced as a whole: readers on other threads see one or the other.</summary>
	private sealed record Current(bool Wanted, int Port, string[] Names, string? Problem, X509Certificate2? Certificate);
	private volatile Current _current = new(false, NetworkNames.DefaultPort, [], null, null);

	/// <summary>Asked for in the settings.</summary>
	public bool Wanted => _current.Wanted;
	public int Port => _current.Port;
	public string[] Names => _current.Names;
	/// <summary>Why it does not work although it is wanted.</summary>
	public string? Problem => _current.Problem;
	/// <summary>Why the last change of the settings made a new certificate (other computers then have to trust it again).</summary>
	public string? NewCertificate { get; private set; }
	public X509Certificate2? Certificate => _current.Certificate;
	public bool Active => _current.Certificate is not null;
	/// <summary>The port the web server should listen on for the network, or none.</summary>
	public int? ListeningPort => Active ? Port : null;

	public NetworkAccess(IConfiguration config, string dataDir, string passphrase, string localUrls)
	{
		(_dataDir, _passphrase) = (dataDir, passphrase);
		_ownHttps = localUrls.Split(';').Any(u => u.TrimStart().StartsWith("https:", StringComparison.OrdinalIgnoreCase));
		Apply(config);
	}

	/// <summary>Takes the settings as they are now. The caller then tells the web server (<see cref="ListeningPort"/>).</summary>
	public void Apply(IConfiguration config)
	{
		lock (_apply)
		{
			NewCertificate = null;
			var wanted = config["network"];
			if (string.IsNullOrWhiteSpace(wanted)) { _current = new(false, NetworkNames.DefaultPort, [], null, null); return; }
			if (!bool.TryParse(wanted, out var on)) { _current = new(true, NetworkNames.DefaultPort, [], $"The setting network must be true or false, not '{wanted}'.", null); return; }
			if (!on) { _current = new(false, NetworkNames.DefaultPort, [], null, null); return; }
			var port = NetworkNames.DefaultPort;
			string[] names = [];
			try
			{
				if (config["network_port"] is { Length: > 0 } text)
					port = int.TryParse(text, out var number) && number is > 0 and < 65536 ? number : throw new InvalidOperationException($"network_port must be a port number, not '{text}'.");
				names = NetworkNames.Parse(config["network_names"]);
				if (_ownHttps) throw new InvalidOperationException("The setting urls has an https address of its own: use either that or network access.");
				if (_passphrase.Length < ShortestPassphrase)
					throw new InvalidOperationException($"The passphrase is too short to be reachable from the network (at least {ShortestPassphrase} characters). Without the setting passphrase, a long random one is used.");
				if (!(Active && port == Port)) CheckPortIsFree(port); // a port that we are listening on is taken, by us
				var certificate = ServerCertificate.LoadOrCreate(_dataDir, names, out var why);
				NewCertificate = why;
				_current = new(true, port, names, null, certificate);
			}
			catch (Exception e) when (e is InvalidOperationException or IOException or UnauthorizedAccessException or CryptographicException)
			{
				_current = new(true, port, names, e.Message, null);
			}
		}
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
		lock (_apply)
		{
			if (!Active) throw new InvalidOperationException("Network access is not running.");
			// the old one is not disposed: a connection may be using it right now
			_current = _current with { Certificate = ServerCertificate.Create(_dataDir, Names) };
			NewCertificate = "it was renewed";
		}
	}

	public Dictionary<string, object?> Describe()
	{
		var (wanted, port, names, problem, certificate) = _current;
		var daysLeft = certificate is null ? (int?)null : (int)Math.Floor((certificate.NotAfter.ToUniversalTime() - DateTime.UtcNow).TotalDays);
		return new()
		{
			["wanted"] = wanted,
			["active"] = certificate is not null,
			["problem"] = problem,
			["port"] = port,
			["names"] = names,
			["urls"] = certificate is null ? [] : names.Select(n => NetworkNames.Url(n, port)).ToArray(),
			["fingerprint"] = certificate is null ? null : ServerCertificate.Fingerprint(certificate),
			["not_after"] = certificate?.NotAfter.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ", System.Globalization.CultureInfo.InvariantCulture),
			["days_left"] = daysLeft,
			["expires_soon"] = daysLeft is < ServerCertificate.WarnDays,
		};
	}
}
