using System.Diagnostics;
using System.Net;
using System.Net.Http.Headers;
using System.Text.Json;

namespace LabOrchestra.Tray.Core;

/// <summary>What a running server says about itself (GET /api/status).</summary>
public sealed record ServerStatus(string? Version, int Pid, string? Workspace, string? RecordingsDir, string? Recording, int RunsActive, int Devices, string[] DevicesFailing, NetworkStatus? Network = null, string? Update = null)
{
	/// <summary>What stopping the server would interrupt, in words, or null.</summary>
	public string? Busy =>
		Recording is not null && RunsActive > 0 ? $"The recording “{Recording}” and {RunsActive} procedure run(s) are going on."
		: Recording is not null ? $"The recording “{Recording}” is going on."
		: RunsActive > 0 ? $"{RunsActive} procedure run(s) are going on."
		: null;
}

/// <summary>How other computers reach the server.</summary>
public sealed record NetworkStatus(bool Wanted, bool Active, string? Problem, string[] Urls, string? Fingerprint, string? NotAfter, int? DaysLeft, bool ExpiresSoon)
{
	/// <summary>What somebody has to look at, in words, or null.</summary>
	public string? Warning =>
		Wanted && !Active ? "Network access does not work"
		: ExpiresSoon ? DaysLeft < 0 ? "The network certificate has run out" : $"The network certificate runs out in {DaysLeft} days"
		: null;

	internal static NetworkStatus From(JsonElement json)
	{
		bool Flag(string name) => json.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.True;
		string? Text(string name) => json.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;
		var urls = json.TryGetProperty("urls", out var list) && list.ValueKind == JsonValueKind.Array ? list.EnumerateArray().Select(u => u.GetString()!).ToArray() : [];
		int? days = json.TryGetProperty("days_left", out var d) && d.ValueKind == JsonValueKind.Number ? d.GetInt32() : null;
		return new(Flag("wanted"), Flag("active"), Text("problem"), urls, Text("fingerprint"), Text("not_after"), days, Flag("expires_soon"));
	}
}

public enum Probe
{
	/// <summary>Nothing answers at the address.</summary>
	Nothing,
	/// <summary>Our server answers.</summary>
	Running,
	/// <summary>Something answers, but not to our passphrase: another server, or another program on the port.</summary>
	Foreign,
}

/// <summary>Starts, watches and stops the server. It never starts a second one: a server that already answers (started by an earlier run of this
/// app, or by hand) is taken over. The server is not a part of this app: if the app ends or crashes, the server and a recording go on.</summary>
public sealed class ServerController(LauncherConfig config, string serverProgram) : IDisposable
{
	private readonly HttpClient _http = new() { Timeout = TimeSpan.FromSeconds(4) };
	private readonly Queue<string> _output = new();
	private Process? _process;

	/// <summary>The server's program: what is started.</summary>
	public string Program => serverProgram;

	/// <summary>The settings; replaced when they are changed while the server runs.</summary>
	public LauncherConfig Config { get; set; } = config;

	/// <summary>The last lines the server wrote (since this app started it): what to show when it does not start.</summary>
	public string Output { get { lock (_output) return string.Join('\n', _output); } }

	/// <summary>Whether the process this app started has ended; null: this app did not start the server.</summary>
	public bool? OwnProcessEnded => _process?.HasExited;

	private async Task<HttpResponseMessage> SendAsync(HttpMethod method, string path, string? json = null)
	{
		using var request = new HttpRequestMessage(method, Config.BaseUrl + path);
		if (json is not null) request.Content = new StringContent(json, System.Text.Encoding.UTF8, "application/json");
		if (Config.Passphrase is { } passphrase) request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", passphrase);
		return await _http.SendAsync(request);
	}

	private static async Task<JsonElement> ReadJsonAsync(HttpResponseMessage response)
	{
		using var document = JsonDocument.Parse(await response.Content.ReadAsStringAsync());
		return document.RootElement.Clone();
	}

	public async Task<(Probe Probe, ServerStatus? Status)> ProbeAsync()
	{
		try
		{
			using var response = await SendAsync(HttpMethod.Get, "/api/status");
			if (!response.IsSuccessStatusCode) return (Probe.Foreign, null);
			var json = await ReadJsonAsync(response);
			if (!json.TryGetProperty("protocol", out _)) return (Probe.Foreign, null);
			string? Text(string name) => json.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;
			int Number(string name) => json.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.Number ? v.GetInt32() : 0;
			var failing = json.TryGetProperty("devices_failing", out var f) ? f.EnumerateArray().Select(x => x.GetString()!).ToArray() : [];
			return (Probe.Running, new ServerStatus(Text("version"), Number("pid"), Text("workspace"), Text("recordings_dir"), Text("recording"), Number("runs_active"), Number("devices"), failing,
				json.TryGetProperty("network", out var network) && network.ValueKind == JsonValueKind.Object ? NetworkStatus.From(network) : null, Text("update")));
		}
		catch (JsonException) { return (Probe.Foreign, null); }
		catch (Exception e) when (e is HttpRequestException or TaskCanceledException or UriFormatException or InvalidOperationException) { return (Probe.Nothing, null); }
	}

	/// <summary>Makes sure the server runs: takes over one that answers, else starts one and waits until it answers.</summary>
	public async Task<ServerStatus> StartAsync(TimeSpan? timeout = null)
	{
		var (probe, status) = await ProbeAsync();
		if (probe == Probe.Running) return status!;
		if (probe == Probe.Foreign) throw new InvalidOperationException($"Something else answers at {Config.BaseUrl} (another LabOrchestra with another passphrase, or another program). Stop it, or set another address (urls) in {Config.File}.");
		if (!File.Exists(serverProgram)) throw new InvalidOperationException($"The LabOrchestra server was not found: {serverProgram}");
		if (_process is not { HasExited: false })
		{
			var dll = serverProgram.EndsWith(".dll", StringComparison.OrdinalIgnoreCase); // a development build, run with the installed .NET
			var info = new ProcessStartInfo(dll ? "dotnet" : serverProgram)
			{
				UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true,
				WorkingDirectory = Path.GetDirectoryName(Path.GetFullPath(serverProgram))!,
			};
			if (dll) info.ArgumentList.Add(serverProgram);
			info.ArgumentList.Add("--config_file");
			info.ArgumentList.Add(Config.File);
			lock (_output) _output.Clear();
			KeepOwnHandles();
			var process = new Process { StartInfo = info };
			process.OutputDataReceived += (_, e) => Keep(e.Data);
			process.ErrorDataReceived += (_, e) => Keep(e.Data);
			process.Start();
			process.BeginOutputReadLine();
			process.BeginErrorReadLine();
			_process = process;
		}
		var end = DateTime.UtcNow + (timeout ?? TimeSpan.FromSeconds(60));
		while (DateTime.UtcNow < end)
		{
			(probe, status) = await ProbeAsync();
			if (probe == Probe.Running) return status!;
			if (_process.HasExited)
			{
				_process.WaitForExit(); // the last lines arrive
				throw new InvalidOperationException($"The server ended at once (code {_process.ExitCode}):\n{Output}");
			}
			await Task.Delay(250);
		}
		var said = Output;
		throw new InvalidOperationException($"The server did not answer in time:\n{(said.Length > 0 ? said : "(it printed nothing: it was busy starting, for example loading a plugin or a very large database; its log is in " + Path.Combine(Config.DataDir, "logs") + ")")}");
	}

	/// <summary>Windows hands every inheritable handle to a new process. The server must not get this app's own console pipes: a script that
	/// reads what <c>--command start</c> writes would then wait until the server ends.</summary>
	internal static void KeepOwnHandles()
	{
		if (!OperatingSystem.IsWindows()) return;
		foreach (var which in new[] { -10, -11, -12 }) // input, output, errors
		{
			var handle = GetStdHandle(which);
			if (handle != 0 && handle != -1) SetHandleInformation(handle, 1 /* HANDLE_FLAG_INHERIT */, 0);
		}
	}

	[System.Runtime.InteropServices.DllImport("kernel32.dll")] private static extern nint GetStdHandle(int which);
	[System.Runtime.InteropServices.DllImport("kernel32.dll")] private static extern bool SetHandleInformation(nint handle, int mask, int flags);

	private void Keep(string? line)
	{
		if (line is null || line.Contains("#token=", StringComparison.Ordinal)) return; // the login line holds the passphrase: not kept
		lock (_output)
		{
			_output.Enqueue(line);
			while (_output.Count > 40) _output.Dequeue();
		}
	}

	/// <summary>Ends the server in an orderly way (runs clean up, recordings are closed); kills it only if that does not happen in time.</summary>
	public async Task StopAsync(TimeSpan? timeout = null)
	{
		var (probe, status) = await ProbeAsync();
		Process? running = null;
		if (probe == Probe.Running)
		{
			try { running = Process.GetProcessById(status!.Pid); }
			catch (ArgumentException) { }
			try { using var _ = await SendAsync(HttpMethod.Post, "/api/shutdown"); }
			catch (Exception e) when (e is HttpRequestException or TaskCanceledException) { }
		}
		running ??= _process is { HasExited: false } ? _process : null;
		if (running is null) { _process = null; return; }
		using var wait = new CancellationTokenSource(timeout ?? TimeSpan.FromSeconds(45)); // longer than the time a procedure gets to clean up
		try { await running.WaitForExitAsync(wait.Token); }
		catch (OperationCanceledException)
		{
			try { running.Kill(entireProcessTree: true); }
			catch (Exception e) when (e is InvalidOperationException or System.ComponentModel.Win32Exception) { }
		}
		_process = null;
	}

	/// <summary>The public part of the network certificate (PEM).</summary>
	public async Task<byte[]> CertificateAsync()
	{
		using var response = await SendAsync(HttpMethod.Get, "/api/certificate");
		if (!response.IsSuccessStatusCode) throw new InvalidOperationException("The server has no certificate: network access is not running.");
		return await response.Content.ReadAsByteArrayAsync();
	}

	public async Task<NetworkStatus> RenewCertificateAsync() => NetworkStatus.From(await PostAsync("/api/certificate/renew"));

	/// <summary>Has the running server read the network settings again: no restart.</summary>
	public async Task<NetworkStatus> ReloadNetworkAsync() => NetworkStatus.From(await PostAsync("/api/network/reload"));

	public async Task SetRecordingsFolderAsync(string pattern)
	{
		using var body = new MemoryStream();
		using (var writer = new Utf8JsonWriter(body))
		{
			writer.WriteStartObject();
			writer.WriteString("pattern", pattern);
			writer.WriteEndObject();
		}
		await PostAsync("/api/recordings-folder", System.Text.Encoding.UTF8.GetString(body.ToArray()));
	}

	/// <summary>Tells the server about a newer version (null: there is none), so that the dashboard can say it.</summary>
	public async Task SetUpdateNoticeAsync(string? version, string? notes)
	{
		using var body = new MemoryStream();
		using (var writer = new Utf8JsonWriter(body))
		{
			writer.WriteStartObject();
			writer.WriteString("version", version);
			writer.WriteString("notes", notes);
			writer.WriteEndObject();
		}
		await PostAsync("/api/update-notice", System.Text.Encoding.UTF8.GetString(body.ToArray()));
	}

	private async Task<JsonElement> PostAsync(string path, string? body = null)
	{
		using var response = await SendAsync(HttpMethod.Post, path, body);
		JsonElement json = default;
		try { json = await ReadJsonAsync(response); }
		catch (JsonException) { }
		if (!response.IsSuccessStatusCode) throw new InvalidOperationException(json.ValueKind == JsonValueKind.Object && json.TryGetProperty("error", out var error) ? error.GetString() : $"The server refused ({(int)response.StatusCode}).");
		return json;
	}

	/// <summary>An address that signs the browser in once, without the passphrase in it.</summary>
	public async Task<string> LoginUrlAsync()
	{
		using var response = await SendAsync(HttpMethod.Post, "/api/login-code");
		if (response.StatusCode != HttpStatusCode.OK) return Config.BaseUrl; // the page then asks for the passphrase
		var json = await ReadJsonAsync(response);
		return $"{Config.BaseUrl}/#login={json.GetProperty("code").GetString()}";
	}

	public void Dispose() => _http.Dispose(); // the server keeps running: stopping it is a decision of its own
}
