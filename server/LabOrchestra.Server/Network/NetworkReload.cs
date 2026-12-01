using System.Net.Sockets;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.Logging;

namespace LabOrchestra.Server.Network;

/// <summary>Applies changed network settings to the running server.</summary>
public sealed class NetworkReload(NetworkAccess network, Listeners listeners, Func<IConfiguration> settings)
{
	private readonly SemaphoreSlim _one = new(1, 1);

	/// <summary>Returns when the web server listens (or no longer does) as the settings say.</summary>
	public async Task<Dictionary<string, object?>> ApplyAsync(ILogger log)
	{
		await _one.WaitAsync();
		try
		{
			var before = network.ListeningPort;
			network.Apply(settings());
			var after = network.ListeningPort;
			listeners.SetNetwork(after);
			if (before != after)
			{
				if (before is { } old) await WaitAsync(old, listening: false);
				if (after is { } port) await WaitAsync(port, listening: true);
			}
			Report(network, log);
			if (!network.Wanted) log.LogInformation("Network access is off");
			else if (network.Active) log.LogInformation("Network access: {Urls}", string.Join(", ", network.Names.Select(n => NetworkNames.Url(n, network.Port))));
			return network.Describe();
		}
		finally { _one.Release(); }
	}

	public static void Report(NetworkAccess network, ILogger log)
	{
		if (network.Problem is { } problem) log.LogError("Network access does not work, so this computer only: {Problem}", problem);
		if (network.NewCertificate is { } why) log.LogWarning("A new certificate for the network was made ({Why}). Other computers have to trust it again. Fingerprint: {Fingerprint}", why, ServerCertificate.Fingerprint(network.Certificate!));
		if (network.Describe()["expires_soon"] is true) log.LogWarning("The certificate for the network runs out on {Date}: renew it and trust the new one on the other computers", network.Certificate!.NotAfter.ToString("yyyy-MM-dd"));
	}

	/// <summary>The web server follows its settings on its own: watched here until it has, for a few seconds at most.</summary>
	private static async Task WaitAsync(int port, bool listening)
	{
		for (var i = 0; i < 50; i++)
		{
			bool open;
			try
			{
				using var client = new TcpClient();
				await client.ConnectAsync("localhost", port).WaitAsync(TimeSpan.FromSeconds(1));
				open = true;
			}
			catch (Exception e) when (e is SocketException or TimeoutException) { open = false; }
			if (open == listening) return;
			await Task.Delay(100);
		}
	}
}
