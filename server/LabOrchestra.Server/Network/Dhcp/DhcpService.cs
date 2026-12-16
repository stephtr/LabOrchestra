using System.Net;
using System.Net.Sockets;

namespace LabOrchestra.Server.Network.Dhcp;

/// <summary>
/// Runs the DHCP server of <see cref="InstrumentNetwork"/>, only while the instrument network is on and the chosen network card is fit for it. Answers go out
/// as broadcasts (a device without an address cannot receive anything else) and must leave by that card:
/// <list type="bullet">
/// <item>Windows: the socket is bound to the card's address (a socket for a specific address receives the broadcasts that come in on that card and sends by it).</item>
/// <item>Linux and macOS: the socket is bound to all addresses (a specific one needs more rights on macOS, and Linux does not deliver broadcasts to it) and tied
/// to the card with <c>SO_BINDTODEVICE</c> / <c>IP_BOUND_IF</c> for sending. Port 67 needs the sysctl <c>net.ipv4.ip_unprivileged_port_start</c> on Linux (a capability on the file would be lost with every update, which installs into a new folder), nothing on macOS.</item>
/// </list>
/// A received packet says which card it came in on where the system tells (<see cref="IPPacketInformation"/>: Windows, Linux; not macOS, where .NET gets 0 and the
/// socket's tie to the card has to do); those of other cards are dropped, so the office network is never answered or listed. A change of the settings or of the card is noticed within two seconds.
/// <para>For the tests the ports can be changed (<c>LABORCHESTRA_DHCP_PORT</c>, <c>LABORCHESTRA_DHCP_CLIENT_PORT</c>) and the answer sent back to
/// whoever asked (<c>LABORCHESTRA_DHCP_REPLY_TO_SENDER</c>).</para>
/// </summary>
public sealed class DhcpService(InstrumentNetwork network, ILogger<DhcpService> log) : BackgroundService
{
	private static readonly int ServerPort = int.TryParse(Environment.GetEnvironmentVariable("LABORCHESTRA_DHCP_PORT"), out var p) ? p : 67;
	private static readonly int ClientPort = int.TryParse(Environment.GetEnvironmentVariable("LABORCHESTRA_DHCP_CLIENT_PORT"), out var p) ? p : 68;
	private static readonly bool ReplyToSender = Environment.GetEnvironmentVariable("LABORCHESTRA_DHCP_REPLY_TO_SENDER") == "1";

	private Socket? _socket;
	private string? _boundTo, _lastProblem;
	private DateTime _failedAt;
	/// <summary>A port that another program holds is tried again now and then: it may have been stopped.</summary>
	private static readonly TimeSpan RetryAfter = TimeSpan.FromSeconds(30);
	private CancellationTokenSource? _listening;

	/// <summary>What is wrong with the socket (the port is taken, ...), shown next to the settings.</summary>
	public string? SocketProblem { get; private set; }

	protected override async Task ExecuteAsync(CancellationToken stop)
	{
		using var timer = new PeriodicTimer(TimeSpan.FromSeconds(2));
		try
		{
			do
			{
				Reconcile(stop);
				network.Tick();
				network.Flush();
			} while (await timer.WaitForNextTickAsync(stop));
		}
		catch (OperationCanceledException) { }
		Close();
		network.Flush();
	}

	private void Reconcile(CancellationToken stop)
	{
		var adapter = network.Enabled && network.Problem() is null ? network.CurrentAdapter() : null;
		var wanted = adapter is null ? null : $"{adapter.Address}/{adapter.Mask}";
		var problem = network.Enabled ? network.Problem() : null;
		if (problem != _lastProblem) { _lastProblem = problem; if (problem is not null) log.LogWarning("The instrument network does not answer: {Problem}", problem); }
		if (wanted == _boundTo && (wanted is null || _socket is not null || DateTime.UtcNow - _failedAt < RetryAfter)) return;
		Close();
		if (adapter is null) return;
		Socket? socket = null;
		var step = "tie it to the network card";
		try
		{
			socket = new Socket(AddressFamily.InterNetwork, SocketType.Dgram, ProtocolType.Udp) { EnableBroadcast = true };
			var allAddresses = adapter.Index > 0 && !OperatingSystem.IsWindows();
			if (allAddresses) TieToCard(socket, adapter);
			step = $"listen on port {ServerPort}";
			socket.Bind(new IPEndPoint(allAddresses ? IPAddress.Any : adapter.Address, ServerPort));
			_socket = socket;
			_boundTo = wanted;
			SocketProblem = null;
			_listening = CancellationTokenSource.CreateLinkedTokenSource(stop);
			_ = Task.Run(() => ListenAsync(socket, adapter, _listening.Token));
			log.LogInformation("The instrument network answers allowed devices on {Name} ({Address})", adapter.Name, adapter.Address);
		}
		catch (SocketException e)
		{
			socket?.Dispose();
			_boundTo = wanted; // tried again later, or at once when something changes
			_failedAt = DateTime.UtcNow;
			var problem2 = Describe(step, e);
			if (problem2 != SocketProblem) log.LogWarning("{Problem}", problem2);
			SocketProblem = problem2;
		}
	}

	/// <summary>Makes the socket send by the card and receive only from it (Linux: <c>SO_BINDTODEVICE</c> with the card's name; macOS: <c>IP_BOUND_IF</c> with its index).</summary>
	private static void TieToCard(Socket socket, InstrumentNetwork.Adapter adapter)
	{
		if (OperatingSystem.IsLinux()) socket.SetRawSocketOption(1 /* SOL_SOCKET */, 25 /* SO_BINDTODEVICE */, System.Text.Encoding.ASCII.GetBytes(adapter.Name + "\0"));
		else socket.SetRawSocketOption(0 /* IPPROTO_IP */, 25 /* IP_BOUND_IF */, BitConverter.GetBytes(adapter.Index));
	}

	private string Describe(string step, SocketException e) =>
		OperatingSystem.IsWindows() && step.StartsWith("listen") && e.SocketErrorCode is SocketError.AddressAlreadyInUse or SocketError.AccessDenied
			? DescribeWindows(e)
		: e.SocketErrorCode == SocketError.AddressAlreadyInUse
			? $"Port {ServerPort} is in use already: another DHCP server runs on this computer (Windows' Internet Connection Sharing, Hyper-V, macOS' Internet Sharing or another program). Switch it off first."
		: e.SocketErrorCode is SocketError.AccessDenied && OperatingSystem.IsLinux() && step.StartsWith("listen")
			? $"The server is not allowed to use port {ServerPort}. Allow it once for this computer (it survives updates, but every program may then use ports from {ServerPort} up): echo 'net.ipv4.ip_unprivileged_port_start={ServerPort}' | sudo tee /etc/sysctl.d/90-laborchestra-dhcp.conf && sudo sysctl --system"
		: e.SocketErrorCode is SocketError.AccessDenied && OperatingSystem.IsLinux()
			? "Linux before version 5.7 lets only privileged programs tie a socket to a network card. Update the kernel, or start the server as root."
		: $"The server could not {step}: {e.Message}";

	/// <summary>Windows says "access denied" when another program holds port 67 for itself (the usual case: the DHCP program this one replaces, or Internet Connection Sharing) or when Windows reserves it.</summary>
	private static string DescribeWindows(SocketException e)
	{
		var holders = PortHolders.Find(ServerPort);
		if (holders.Count > 0)
			return $"Port {ServerPort} is held by {string.Join(" and ", holders)}: probably the DHCP program that this replaces, or Windows' Internet Connection Sharing (stop it, then this tries again by itself within half a minute).";
		if (PortHolders.IsReserved(ServerPort))
			return $"Windows keeps port {ServerPort} for itself (an excluded port range, made by Hyper-V, WinNAT or Docker). In a command prompt as administrator: net stop winnat && net start winnat. Or see the ranges with: netsh int ipv4 show excludedportrange protocol=udp";
		return $"The server could not listen on port {ServerPort}: {e.Message} No program was found that holds it; a program of another user or a service that keeps the port for itself may. Stop other DHCP servers on this computer (Internet Connection Sharing, a DHCP program) and wait half a minute.";
	}

	private void Close()
	{
		_listening?.Cancel();
		_listening = null;
		try { _socket?.Dispose(); } catch (ObjectDisposedException) { }
		_socket = null;
		_boundTo = null;
	}

	private async Task ListenAsync(Socket socket, InstrumentNetwork.Adapter adapter, CancellationToken stop)
	{
		var buffer = new byte[1500];
		EndPoint any = new IPEndPoint(IPAddress.Any, 0);
		while (!stop.IsCancellationRequested)
		{
			try
			{
				var received = await socket.ReceiveMessageFromAsync(buffer, SocketFlags.None, any, stop);
				if (adapter.Index > 0 && received.PacketInformation.Interface is > 0 and var came && came != adapter.Index) continue; // came in on another card: not ours (macOS reports none: there only IP_BOUND_IF limits it)
				var request = DhcpMessage.Parse(buffer.AsSpan(0, received.ReceivedBytes));
				if (request is null || !request.GiAddr.Equals(IPAddress.Any)) continue; // a relayed request comes from another network
				if (network.Handle(request, adapter.Address, adapter.Mask) is not { } answer) continue;
				var reply = request.Reply(answer.Type, answer.Address, adapter.Address, answer.Options);
				await socket.SendToAsync(reply, SocketFlags.None, Destination(request, answer.Type, (IPEndPoint)received.RemoteEndPoint), stop);
			}
			catch (OperationCanceledException) { return; }
			catch (ObjectDisposedException) { return; }
			catch (SocketException e) when (stop.IsCancellationRequested || e.SocketErrorCode == SocketError.OperationAborted) { return; }
			catch (Exception e) { log.LogWarning(e, "A DHCP request could not be answered"); }
		}
	}

	/// <summary>Where an answer goes (RFC 2131, 4.1): to the sender in the tests; a renewing client (it has an address) gets it directly, everyone else, and every
	/// refusal, a broadcast.</summary>
	private static IPEndPoint Destination(DhcpMessage request, DhcpType type, IPEndPoint sender) =>
		ReplyToSender ? sender
		: type != DhcpType.Nak && !request.CiAddr.Equals(IPAddress.Any) && !request.Broadcast ? new IPEndPoint(request.CiAddr, ClientPort)
		: new IPEndPoint(IPAddress.Broadcast, ClientPort);
}
