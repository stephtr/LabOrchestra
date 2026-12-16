using System.Net.Sockets;

namespace LabOrchestra.Server.Network;

public sealed partial class InstrumentNetwork
{
	/// <summary>How long an answer of the probe for a web page (TCP port 80 of an allowed device) holds before it is asked again.</summary>
	private static readonly TimeSpan WebProbeEvery = TimeSpan.FromSeconds(20);
	private static readonly TimeSpan WebProbeTimeout = TimeSpan.FromSeconds(1);
	private readonly object _webLock = new();
	private readonly Dictionary<string, (bool Open, DateTime At)> _web = [];
	private readonly HashSet<string> _probing = [];

	/// <summary>Whether the device at <paramref name="ip"/> accepts connections on port 80 (so that it has a web page: cameras, lasers and controllers
	/// often do), or null while that is not known yet. Never waits: the answer comes from the last probe, and one is started in the background when it
	/// is missing or older than 20 s; a change (also the first answer) is announced with <see cref="Changed"/>, so that a page asks again.
	/// A test points the probe at a listener of its own with <c>LABORCHESTRA_WEB_PROBE_TEST</c> (<c>host:port</c>).</summary>
	public bool? WebOpen(string ip)
	{
		lock (_webLock)
		{
			var known = _web.TryGetValue(ip, out var entry);
			if ((!known || DateTime.UtcNow - entry.At > WebProbeEvery) && _probing.Add(ip)) _ = Task.Run(() => ProbeWeb(ip));
			return known ? entry.Open : null;
		}
	}

	private async Task ProbeWeb(string ip)
	{
		var open = false;
		try
		{
			var (host, port) = (ip, 80);
			if (Environment.GetEnvironmentVariable("LABORCHESTRA_WEB_PROBE_TEST") is { Length: > 0 } test && test.Split(':') is [var h, var p] && int.TryParse(p, out var tp)) (host, port) = (h, tp);
			using var client = new TcpClient();
			using var timeout = new CancellationTokenSource(WebProbeTimeout);
			await client.ConnectAsync(host, port, timeout.Token);
			open = true;
		}
		catch (Exception e) when (e is SocketException or OperationCanceledException or IOException) { } // nobody listens, or nobody answers
		bool? before;
		lock (_webLock)
		{
			before = _web.TryGetValue(ip, out var entry) ? entry.Open : null;
			_web[ip] = (open, DateTime.UtcNow);
			_probing.Remove(ip);
		}
		if (before != open) Changed?.Invoke();
	}
}
