using System.Globalization;
using System.Reflection;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Text.RegularExpressions;
using System.Threading.Channels;
using LabOrchestra.Server.Devices;
using LabOrchestra.Server.Events;
using LabOrchestra.Server.Hubs;
using Microsoft.AspNetCore.SignalR;
using YamlDotNet.Core;
using YamlDotNet.Core.Events;
using YamlDotNet.Serialization;

namespace LabOrchestra.Server.Recording;

/// <summary>
/// Recordings and snapshots in one directory:
/// <code>
/// name.yaml           header: format version, start/end, tags, the state of all devices at the start (and the end)
/// name/events.json    JSON array, one event per line: every change of any device with its time and its cause
/// name/device_C1.npy  data streams of devices (written by the devices that have them)
/// </code>
/// The events file is written so that a crash loses at most the last line and the file can be repaired by closing the array.
/// </summary>
public sealed partial class RecordingService(RecordingDirectory folders, DeviceRegistry registry, IHubContext<ControlHub> control, ILogger<RecordingService> log)
{
	public const int FormatVersion = 1;
	private static readonly JsonSerializerOptions Json = new() { NumberHandling = JsonNumberHandling.AllowNamedFloatingPointLiterals };
	private static readonly ISerializer Yaml = new SerializerBuilder().DisableAliases().WithTypeConverter(new FloatConverter()).Build();
	private static readonly string ServerVersion = Assembly.GetExecutingAssembly().GetName().Version?.ToString(3) ?? "0";

	private sealed class Active
	{
		public required string Name { get; init; }
		public string Id { get; } = Guid.NewGuid().ToString("N");
		public required string Base { get; init; }
		public required DateTimeOffset Start { get; init; }
		public required string By { get; init; }
		public required Dictionary<string, object?> Tags { get; init; }
		/// <summary>The units of tags typed with one ("833 kHz": tag 833, unit kHz), see <see cref="TagValues"/>.</summary>
		public Dictionary<string, object?> TagUnits { get; init; } = new();
		public Dictionary<string, Dictionary<string, object?>> Initial { get; set; } = new();
		public Channel<DeviceEvent> Queue { get; } = Channel.CreateUnbounded<DeviceEvent>(new UnboundedChannelOptions { SingleReader = true });
		public Action<DeviceEvent> Listener { get; set; } = _ => { };
		public Session Files { get; set; } = null!;
		public List<(LabOrchestra.Sdk.Device Device, Func<Task> Flush)> Devices { get; } = [];
		public StreamWriter Events { get; set; } = null!;
		public Task Writer { get; set; } = Task.CompletedTask;
		public long Count;
	}

	/// <summary>The folder of a recording, for devices that write data of their own (an oscilloscope's channels).</summary>
	public sealed class Session(string name, string folder) : LabOrchestra.Sdk.IRecordingSession
	{
		public string Name => name;

		public Stream CreateFile(string fileName)
		{
			if (fileName != Path.GetFileName(fileName) || fileName.StartsWith('.')) throw new ArgumentException($"'{fileName}' is not a file name");
			return new FileStream(Path.Combine(folder, fileName), FileMode.CreateNew, FileAccess.ReadWrite, FileShare.Read);
		}
	}

	private readonly object _gate = new();
	private Active? _active;

	[GeneratedRegex(@"^[A-Za-z0-9][A-Za-z0-9 _.+\-]{0,100}$")]
	private static partial Regex ValidName();

	public Dictionary<string, object?> Status()
	{
		lock (_gate)
			return _active is null
				? new() { ["active"] = false, ["numbering"] = folders.Numbering }
				: new() { ["active"] = true, ["numbering"] = folders.Numbering, ["started_by"] = _active.By, ["name"] = _active.Name, ["start_time"] = Iso(_active.Start), ["elapsed_s"] = Math.Round((DateTimeOffset.UtcNow - _active.Start).TotalSeconds, 1), ["events"] = Interlocked.Read(ref _active.Count), ["tags"] = _active.Tags, ["tag_units"] = _active.TagUnits };
	}

	private TagUsage? _tagUsage;
	/// <summary>Which tags recordings and snapshots had, for the suggestions of the record bar.</summary>
	public TagUsage TagUsage => _tagUsage ??= new TagUsage(Path.Combine(folders.DataDir, "recording_tags.json"), log);

	public Dictionary<string, object?> Start(string name, Dictionary<string, object?>? tags, string by)
	{
		var (tagValues, tagUnits) = TagValues.Split(tags);
		lock (_gate)
		{
			if (_active is not null) throw new InvalidOperationException($"Already recording '{_active.Name}'");
			var (directory, missing) = folders.Resolve();
			if (missing.Count > 0) log.LogWarning("The recording folder uses {Missing}, which has no value now: the name stands for it", string.Join(", ", missing));
			name = FileName(directory, name);
			var basePath = Path.Combine(directory, name);
			if (File.Exists(basePath + ".yaml") || Directory.Exists(basePath)) throw new InvalidOperationException($"'{name}' already exists");
			Directory.CreateDirectory(basePath);
			folders.Remember(directory);
			var active = new Active { Name = name, Base = basePath, Start = DateTimeOffset.UtcNow, By = by, Tags = tagValues, TagUnits = tagUnits };
			active.Events = new StreamWriter(new FileStream(Path.Combine(basePath, "events.json"), FileMode.CreateNew, FileAccess.Write, FileShare.Read), new UTF8Encoding(false)) { NewLine = "\n" };
			active.Events.Write("[\n");
			active.Events.Flush();
			active.Listener = e => active.Queue.Writer.TryWrite(e);
			active.Initial = registry.SnapshotAndSubscribe(active.Listener); // states and events join up without a gap
			WriteHeader(active, null);
			active.Writer = Task.Run(() => WriteEvents(active));
			active.Files = new Session(name, basePath);
			foreach (var (deviceId, device, flush) in registry.LocalDevices())
			{
				try
				{
					device.OnRecordingStartAsync(active.Files).GetAwaiter().GetResult();
					active.Devices.Add((device, flush));
				}
				catch (Exception e) { log.LogError(e, "The device {Device} could not join the recording '{Name}'", deviceId, name); }
			}
			_active = active;
			log.LogInformation("Recording '{Name}' started", name);
		}
		TagUsage.Add(tagValues, tagUnits);
		Notify();
		return Status();
	}

	/// <summary>Who may describe a recording's run in its header (the procedure, its source and parameters): set by the procedure service.</summary>
	public Func<string, Dictionary<string, object?>?>? RunInfo { get; set; }

	/// <summary>Where "recording.finished", "recording.discarded" and "snapshot.saved" are announced (after the files are closed).</summary>
	public ServerEvents? Events { get; set; }

	/// <summary>Stops the recording if <paramref name="by"/> started it (a procedure that ended or died must not leave one open); the header says why.</summary>
	public bool StopOwnedBy(string by, string reason)
	{
		lock (_gate)
			if (_active is null || _active.By != by) return false;
		try { Finish(discard: false, reason); return true; }
		catch (InvalidOperationException) { return false; } // stopped by someone else in the meantime
	}

	/// <summary>Ends the recording and keeps it; with <paramref name="onlyBy"/> only if that caller started it.</summary>
	public Dictionary<string, object?> Stop(string? onlyBy = null) => Finish(discard: false, onlyBy: onlyBy);

	/// <summary>Closes the recording that is going on because the server stops; its header says so.</summary>
	public void StopForShutdown()
	{
		try { Finish(discard: false, "the server was stopped"); }
		catch (InvalidOperationException) { } // ended in the meantime
	}

	/// <summary>Ends the recording and deletes its files; with <paramref name="onlyBy"/> only if that caller started it.</summary>
	public Dictionary<string, object?> Discard(string? onlyBy = null) => Finish(discard: true, onlyBy: onlyBy);

	private Dictionary<string, object?> Finish(bool discard, string? endReason = null, string? onlyBy = null)
	{
		Active active;
		lock (_gate)
		{
			active = _active ?? throw new InvalidOperationException("Nothing is being recorded");
			if (onlyBy is not null && active.By != onlyBy)
				throw new InvalidOperationException($"The recording '{active.Name}' was started by {active.By}: {onlyBy} may stop or discard only a recording it started");
			_active = null;
		}
		foreach (var (device, flush) in active.Devices)
		{
			// what the device set when its data ended (frames written, the mean frame rate) belongs to the end state of the header
			try { device.OnRecordingStopAsync(active.Files).GetAwaiter().GetResult(); flush().GetAwaiter().GetResult(); }
			catch (Exception e) { log.LogError(e, "The device {Device} could not finish its data of the recording '{Name}'", device.Id, active.Name); }
		}
		registry.Unsubscribe(active.Listener);
		active.Queue.Writer.Complete();
		active.Writer.Wait();
		active.Events.Write("]\n");
		active.Events.Dispose();
		if (discard)
		{
			Directory.Delete(active.Base, recursive: true);
			File.Delete(active.Base + ".yaml");
			log.LogInformation("Recording '{Name}' discarded", active.Name);
		}
		else
		{
			WriteHeader(active, DateTimeOffset.UtcNow, endReason);
			log.LogInformation("Recording '{Name}' finished ({Count} events){Reason}", active.Name, active.Count, endReason is null ? "" : ": " + endReason);
		}
		Notify();
		Events?.Publish(discard ? "recording.discarded" : "recording.finished", new()
		{
			["name"] = active.Name, ["path"] = active.Base, ["header"] = active.Base + ".yaml", ["tags"] = active.Tags, ["tag_units"] = active.TagUnits, ["started_by"] = active.By,
			["events"] = active.Count, ["end_reason"] = endReason,
			["run"] = RunInfo?.Invoke(active.By), // the run that made it (procedure, preset): what when= of a triggered procedure may ask for
		});
		return new() { ["name"] = active.Name, ["events"] = active.Count, ["discarded"] = discard };
	}

	/// <summary>A snapshot: the state of all devices now, in one file.</summary>
	public Dictionary<string, object?> Snapshot(string name, Dictionary<string, object?>? rawTags, string by)
	{
		var (tags, tagUnits) = TagValues.Split(rawTags);
		string saved;
		lock (_gate)
		{
			var (directory, _) = folders.Resolve();
			name = FileName(directory, name);
			var file = Path.Combine(directory, name + ".yaml");
			if (File.Exists(file) || Directory.Exists(Path.Combine(directory, name))) throw new InvalidOperationException($"'{name}' already exists");
			Directory.CreateDirectory(directory);
			folders.Remember(directory);
			var now = DateTimeOffset.UtcNow;
			var header = new Dictionary<string, object?>
			{
				["format"] = FormatVersion,
				["kind"] = "snapshot",
				["name"] = name,
				["time"] = Iso(now),
				["taken_by"] = by,
				["tags"] = tags,
				["software"] = new Dictionary<string, object?> { ["server"] = ServerVersion },
				["devices"] = Describe(registry.All()),
			};
			if (tagUnits.Count > 0) header["tag_units"] = tagUnits;
			WriteYaml(file, header);
			saved = file;
		}
		log.LogInformation("Snapshot '{Name}' saved to {File}", name, saved);
		TagUsage.Add(tags, tagUnits);
		Events?.Publish("snapshot.saved", new() { ["name"] = name, ["header"] = saved, ["tags"] = tags, ["tag_units"] = tagUnits, ["taken_by"] = by });
		return new() { ["name"] = name };
	}

	public List<Dictionary<string, object?>> List(int limit)
	{
		var result = new List<Dictionary<string, object?>>();
		foreach (var file in folders.KnownFolders().SelectMany(f => new DirectoryInfo(f).GetFiles("*.yaml").Where(i => Workspace.IsVisible(i.Name))).OrderByDescending(f => f.LastWriteTimeUtc).Take(limit))
		{
			var text = File.ReadAllText(file.FullName);
			string? Field(string key) => Regex.Match(text, $@"^{key}: *(.*)$", RegexOptions.Multiline) is { Success: true } m ? m.Groups[1].Value.Trim().Trim('\'', '"') : null;
			result.Add(new()
			{
				["name"] = Path.GetFileNameWithoutExtension(file.Name),
				["folder"] = file.DirectoryName,
				["kind"] = Field("kind"),
				["start_time"] = Field("start_time") ?? Field("time"),
				["end_time"] = Field("end_time"),
				["interrupted"] = Field("interrupted") == "true",
				["tags"] = Block(text, "tags"),
				["tag_units"] = Block(text, "tag_units"),
			});
		}
		return result;
	}

	/// <summary>A small top-level mapping of a header (tags, tag_units), read without parsing the whole file, which holds every device's state.</summary>
	private static Dictionary<string, object?>? Block(string text, string key)
	{
		var m = Regex.Match(text, $@"^{key}:[^\n]*\n?((?:[ \t]+[^\n]*\n?)*)", RegexOptions.Multiline);
		if (!m.Success) return null;
		try
		{
			var parsed = new DeserializerBuilder().Build().Deserialize<Dictionary<string, object?>>(m.Value);
			if (parsed?.GetValueOrDefault(key) is not Dictionary<object, object?> map) return new();
			return map.ToDictionary(e => e.Key.ToString() ?? "", e => Scalar(e.Value));
		}
		catch (YamlException) { return null; }
	}

	private static object? Scalar(object? value) => value switch
	{
		"true" => true,
		"false" => false,
		"null" or "~" => null,
		string s when long.TryParse(s, System.Globalization.NumberStyles.Integer, System.Globalization.CultureInfo.InvariantCulture, out var l) => l,
		string s when double.TryParse(s, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out var d) => d,
		_ => value,
	};

	/// <summary>Recordings that were open when the server died: close their events file and mark them as interrupted.</summary>
	public void RepairInterrupted()
	{
		foreach (var file in folders.KnownFolders().SelectMany(f => Directory.GetFiles(f, "*.yaml").Where(Workspace.IsVisible)))
		{
			var text = File.ReadAllText(file);
			if (!text.Contains("\nkind: recording") || text.Contains("\nend_time:") || text.Contains("\ninterrupted:")) continue;
			var events = Path.Combine(Path.ChangeExtension(file, null), "events.json");
			double? last = null;
			if (File.Exists(events))
			{
				var content = File.ReadAllText(events);
				var cut = content.LastIndexOf('\n'); // everything after the last newline is an incomplete line
				content = cut >= 0 ? content[..(cut + 1)] : "[\n";
				if (!content.TrimEnd().EndsWith(']'))
				{
					File.WriteAllText(events, content + "]\n");
					content += "]\n";
				}
				var match = Regex.Matches(content, "\"t\":([0-9.eE+-]+)").LastOrDefault();
				if (match is not null) last = double.Parse(match.Groups[1].Value, CultureInfo.InvariantCulture);
			}
			foreach (var npy in Directory.Exists(Path.ChangeExtension(file, null)) ? Directory.GetFiles(Path.ChangeExtension(file, null), "*.npy") : [])
				LabOrchestra.Sdk.NpyFile.RepairAny(npy); // the length in the header is only written when a writer finishes
			File.AppendAllText(file, (text.EndsWith('\n') ? "" : "\n") + "interrupted: true\n" + (last is { } t ? $"duration_s: {t.ToString("R", CultureInfo.InvariantCulture)}\n" : ""));
			log.LogWarning("The recording '{Name}' was interrupted (the server stopped); repaired", Path.GetFileNameWithoutExtension(file));
		}
	}

	// -------------------------------------------------------------------------------------
	/// <summary>How often a continuously changing number (a position, a pressure: a floating-point value) is written to the events file, per field:
	/// the first change at once, later ones only the latest value once the interval is over. A reading that changes in its last digit ten times a
	/// second would otherwise fill the file. Whole numbers, booleans, text and everything else are always written at once. Zero writes every change.</summary>
	public TimeSpan ContinuousInterval { get; set; } = TimeSpan.FromSeconds(1);

	private async Task WriteEvents(Active active)
	{
		var reader = active.Queue.Reader;
		var last = new Dictionary<(string Device, string Key), DateTimeOffset>();
		var pending = new Dictionary<(string Device, string Key), (object? Value, string By)>();
		void Write(DateTimeOffset time, string device, string by, Dictionary<string, object?> data)
		{
			var line = new Dictionary<string, object?>
			{
				["t"] = Math.Round((time - active.Start).TotalSeconds, 6),
				["device"] = device,
				["by"] = by,
			};
			foreach (var (key, value) in data) line[key] = value;
			active.Events.Write((Interlocked.Read(ref active.Count) == 0 ? "" : ",") + JsonSerializer.Serialize(line, Json) + "\n");
			Interlocked.Increment(ref active.Count);
		}
		void FlushPending(bool all)
		{
			var now = DateTimeOffset.UtcNow;
			foreach (var group in pending.Where(p => all || now - last[p.Key] >= ContinuousInterval).GroupBy(p => (p.Key.Device, p.Value.By)).ToList())
			{
				Write(now, group.Key.Device, group.Key.By, new() { ["set"] = group.ToDictionary(p => p.Key.Key, p => p.Value.Value) });
				foreach (var p in group) { pending.Remove(p.Key); last[p.Key] = now; }
			}
		}
		try
		{
			var wait = reader.WaitToReadAsync().AsTask();
			while (true)
			{
				if (pending.Count > 0)
				{
					var due = pending.Keys.Min(k => last[k]) + ContinuousInterval - DateTimeOffset.UtcNow;
					if (await Task.WhenAny(wait, Task.Delay(due > TimeSpan.Zero ? due : TimeSpan.Zero)) != wait) { FlushPending(false); active.Events.Flush(); continue; }
				}
				if (!await wait) break;
				while (reader.TryRead(out var e))
				{
					var data = e.Data;
					if (ContinuousInterval > TimeSpan.Zero && e.Kind == "patch" && data.TryGetValue("set", out var set) && set is Dictionary<string, object?> values)
					{
						var now = new Dictionary<string, object?>();
						foreach (var (key, value) in values)
						{
							if (value is not (double or float) || !double.IsFinite(Convert.ToDouble(value, CultureInfo.InvariantCulture))) { now[key] = value; pending.Remove((e.Device, key)); continue; }
							var id = (e.Device, key);
							if (!last.TryGetValue(id, out var when) || e.Time - when >= ContinuousInterval) { now[key] = value; last[id] = e.Time; pending.Remove(id); }
							else pending[id] = (value, e.By);
						}
						data = new Dictionary<string, object?>(data) { ["set"] = now };
						if (now.Count == 0 && !data.ContainsKey("del")) continue;
						if (now.Count == 0) data.Remove("set");
					}
					Write(e.Time, e.Device, e.By, data);
				}
				active.Events.Flush(); // to the operating system: survives a crash of the server
				wait = reader.WaitToReadAsync().AsTask();
			}
			FlushPending(true);
			active.Events.Flush();
		}
		catch (Exception e)
		{
			log.LogError(e, "Writing the events of '{Name}' failed", active.Name);
		}
	}

	private void WriteHeader(Active active, DateTimeOffset? end, string? endReason = null)
	{
		var header = new Dictionary<string, object?>
		{
			["format"] = FormatVersion,
			["kind"] = "recording",
			["id"] = active.Id, // stable and unique, for notes, runs and the lab notebook to point at
			["name"] = active.Name,
			["start_time"] = Iso(active.Start),
			["started_by"] = active.By,
			["tags"] = active.Tags,
			["software"] = new Dictionary<string, object?> { ["server"] = ServerVersion },
			["devices"] = Describe(active.Initial),
			["events"] = new Dictionary<string, object?> { ["file"] = $"{active.Name}/events.json" },
		};
		if (active.TagUnits.Count > 0) header["tag_units"] = active.TagUnits;
		if (RunInfo?.Invoke(active.By) is { } run) header["run"] = run;
		if (end is { } e)
		{
			if (endReason is not null) { header["interrupted"] = true; header["end_reason"] = endReason; }
			header["end_time"] = Iso(e);
			header["duration_s"] = Math.Round((e - active.Start).TotalSeconds, 3);
			header["events"] = new Dictionary<string, object?> { ["file"] = $"{active.Name}/events.json", ["count"] = active.Count };
			header["final_state"] = registry.All().ToDictionary(kv => kv.Key, kv => (object?)new Dictionary<string, object?> { ["status"] = kv.Value["status"], ["state"] = kv.Value["state"] });
		}
		WriteYaml(active.Base + ".yaml", header);
	}

	private static Dictionary<string, object?> Describe(Dictionary<string, Dictionary<string, object?>> devices) =>
		devices.ToDictionary(kv => kv.Key, kv => (object?)new Dictionary<string, object?>
		{
			["class"] = (kv.Value["schema"] as Dictionary<string, object?>)?.GetValueOrDefault("class"),
			["laborchestra_version"] = (kv.Value["schema"] as Dictionary<string, object?>)?.GetValueOrDefault("laborchestra_version"),
			["status"] = kv.Value["status"],
			["state"] = kv.Value["state"],
		});

	private static void WriteYaml(string file, Dictionary<string, object?> header)
	{
		var temporary = file + ".tmp";
		File.WriteAllText(temporary, Yaml.Serialize(header));
		File.Move(temporary, file, overwrite: true); // a crash never leaves half a header
	}

	private static string Iso(DateTimeOffset time) => time.UtcDateTime.ToString("yyyy-MM-dd'T'HH:mm:ss.fff'Z'", CultureInfo.InvariantCulture);

	/// <summary>The name a recording or snapshot gets in a folder: placeholders filled in, and with numbering the next number in front (then the
	/// name may be empty).</summary>
	private string FileName(string directory, string name)
	{
		name = folders.ResolveName(name.Trim());
		if (name.Length > 0 || !folders.Numbering) CheckName(name);
		if (!folders.Numbering) return name;
		var number = RecordingDirectory.NextNumber(directory);
		var numbered = name.Length > 0 ? $"{number} {name}" : $"{number}";
		CheckName(numbered);
		return numbered;
	}

	/// <summary>Tells the clients that a setting of recording changed.</summary>
	public void SettingsChanged() => Notify();

	private static void CheckName(string name)
	{
		if (!ValidName().IsMatch(name))
			throw new ArgumentException("A name consists of letters, digits, space and _ . + - (not starting with a space), at most 101 characters");
	}

	private void Notify() => _ = control.Clients.All.SendAsync("recording", Status());

	/// <summary>Writes floats with a decimal point (1.0E-08, not 1E-08) so that YAML 1.1 readers such as PyYAML see numbers.</summary>
	private sealed class FloatConverter : IYamlTypeConverter
	{
		public bool Accepts(Type type) => type == typeof(double) || type == typeof(float);

		public object? ReadYaml(IParser parser, Type type, ObjectDeserializer rootDeserializer) => throw new NotSupportedException();

		public void WriteYaml(IEmitter emitter, object? value, Type type, ObjectSerializer serializer)
		{
			var d = Convert.ToDouble(value, CultureInfo.InvariantCulture);
			string text;
			if (double.IsNaN(d)) text = ".nan";
			else if (double.IsInfinity(d)) text = d > 0 ? ".inf" : "-.inf";
			else
			{
				text = (type == typeof(float) ? ((float)d).ToString("R", CultureInfo.InvariantCulture) : d.ToString("R", CultureInfo.InvariantCulture));
				if (!text.Contains('.')) text = text.Contains('E') ? text.Replace("E", ".0E") : text + ".0";
			}
			emitter.Emit(new Scalar(null, null, text, ScalarStyle.Plain, true, false));
		}
	}
}
