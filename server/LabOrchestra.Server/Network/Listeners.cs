using Microsoft.Extensions.Configuration;

namespace LabOrchestra.Server.Network;

/// <summary>
/// The addresses that the web server listens on, as its own configuration (<c>Kestrel:Endpoints</c>), which it watches: when they change while
/// it runs, it opens and closes exactly the ones that changed. The local ones never change, so the network can be switched on and off without
/// disturbing a connection, a device or a recording. (Addresses given with UseUrls cannot be changed like this.)
/// </summary>
public sealed class Listeners : ConfigurationProvider, IConfigurationSource
{
	private readonly string[] _local;
	private int? _network;

	public Listeners(string localUrls, int? networkPort)
	{
		_local = localUrls.Split(';', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
		_network = networkPort;
		Fill();
	}

	public IConfigurationProvider Build(IConfigurationBuilder builder) => this;

	/// <summary>Opens the network address on this port, or closes it (null). The web server follows a moment later.</summary>
	public void SetNetwork(int? port)
	{
		if (port == _network) return;
		_network = port;
		Fill();
		OnReload();
	}

	private void Fill()
	{
		var data = new Dictionary<string, string?>(StringComparer.OrdinalIgnoreCase);
		for (var i = 0; i < _local.Length; i++) data[$"Kestrel:Endpoints:Local{i}:Url"] = _local[i];
		if (_network is { } network) data["Kestrel:Endpoints:LabNetwork:Url"] = $"https://*:{network}";
		Data = data;
	}
}
