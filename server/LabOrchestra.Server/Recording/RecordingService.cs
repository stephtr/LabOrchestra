using System.Diagnostics;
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
/// name/events.jsonl   JSON lines, one per changed field, action and status: {"t", "kind", "device", "field", "value", "by"}
/// name/device_C0.npy  data streams of devices (written by the devices that have them)
/// </code>
/// A change is written as the fields (dotted paths to plain values) that differ from the state the file has so far, so that the file is a long
/// table (time, device, field, value) that pandas and other tools read without LabOrchestra. A crash loses at most the last line.
/// Format 1 wrote events.json, a JSON array of patches; <c>load_recording</c> reads both.
/// </summary>
public sealed partial class RecordingService(RecordingDirectory folders, DeviceRegistry registry, IHubContext<ControlHub> control, ILogger<RecordingService> log)
{
	public const int FormatVersion = 2;
	// text is written as it is (µm, Kühlung), not as \u escapes: the file is UTF-8 and meant to be read
	private static readonly JsonSerializerOptions Json = new() { Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping, Converters = { new EventFloat(), new EventSingle() } };
	private static readonly ISerializer Yaml = new SerializerBuilder().DisableAliases().WithTypeConverter(new FloatConverter()).WithTypeConverter(new StringConverter()).Build();
	private static readonly string ServerVersion = Assembly.GetExecutingAssembly().GetName().Version?.ToString(3) ?? "0";

	private sealed class Active
	{
		public required string Name { get; init; }
		public string Id { get; } = Guid.NewGuid().ToString("N");
		public required string Base { get; init; }
		public required DateTimeOffset Start { get; init; }
		/// <summary>The monotonic clock at the start: the times in the events file count from it.</summary>
		public long StartTimestamp { get; } = Stopwatch.GetTimestamp();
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
				: new() { ["active"] = true, ["numbering"] = folders.Numbering, ["started_by"] = _active.By, ["name"] = _active.Name, ["start_time"] = Iso(_active.Start), ["elapsed_s"] = Math.Round(Stopwatch.GetElapsedTime(_active.StartTimestamp).TotalSeconds, 1), ["events"] = Interlocked.Read(ref _active.Count), ["tags"] = _active.Tags, ["tag_units"] = _active.TagUnits };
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
			active.Events = new StreamWriter(new FileStream(Path.Combine(basePath, "events.jsonl"), FileMode.CreateNew, FileAccess.Write, FileShare.Read), new UTF8Encoding(false)) { NewLine = "\n" };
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
			var stream = new YamlDotNet.RepresentationModel.YamlStream();
			stream.Load(new StringReader(m.Value));
			if (stream.Documents.FirstOrDefault()?.RootNode is not YamlDotNet.RepresentationModel.YamlMappingNode root) return new();
			if (root.Children.FirstOrDefault().Value is not YamlDotNet.RepresentationModel.YamlMappingNode map) return new();
			return map.Children.ToDictionary(e => (e.Key as YamlDotNet.RepresentationModel.YamlScalarNode)?.Value ?? "", e => Scalar(e.Value));
		}
		catch (YamlException) { return null; }
	}

	/// <summary>A value of a tag: a quoted scalar is text ("on", "0123" stay text), a plain one is read as YAML reads it.</summary>
	private static object? Scalar(YamlDotNet.RepresentationModel.YamlNode node)
	{
		if (node is not YamlDotNet.RepresentationModel.YamlScalarNode { Value: var value } scalar) return node.ToString();
		if (scalar.Style is ScalarStyle.SingleQuoted or ScalarStyle.DoubleQuoted) return value;
		return value switch
		{
			"true" => true,
			"false" => false,
			null or "" or "null" or "~" => null,
			_ when long.TryParse(value, NumberStyles.Integer, CultureInfo.InvariantCulture, out var l) => l,
			_ when double.TryParse(value, NumberStyles.Float, CultureInfo.InvariantCulture, out var d) => d,
			_ => value,
		};
	}

	/// <summary>Recordings that were open when the server died: close their events file and mark them as interrupted.</summary>
	public void RepairInterrupted()
	{
		foreach (var file in folders.KnownFolders().SelectMany(f => Directory.GetFiles(f, "*.yaml").Where(Workspace.IsVisible)))
		{
			var text = File.ReadAllText(file);
			if (!text.Contains("\nkind: recording") || text.Contains("\nend_time:") || text.Contains("\ninterrupted:")) continue;
			var folder = Path.ChangeExtension(file, null);
			double? last = null;
			var lines = Path.Combine(folder, "events.jsonl");
			var array = Path.Combine(folder, "events.json"); // format 1
			if (File.Exists(lines))
			{
				// an incomplete last line is cut off; the time of the last complete one is the duration
				using (var stream = new FileStream(lines, FileMode.Open, FileAccess.ReadWrite))
				{
					var length = stream.Length;
					var tail = new byte[Math.Min(length, 1 << 16)];
					stream.Seek(length - tail.Length, SeekOrigin.Begin);
					stream.ReadExactly(tail);
					var cut = Array.LastIndexOf(tail, (byte)'\n');
					var keep = cut >= 0 ? length - tail.Length + cut + 1 : length > tail.Length ? length : 0;
					if (keep < length) stream.SetLength(keep);
					var complete = Encoding.UTF8.GetString(tail, 0, Math.Max(0, cut + 1));
					var match = Regex.Matches(complete, "^\\{\"t\":([0-9.eE+-]+)", RegexOptions.Multiline).LastOrDefault();
					if (match is not null) last = double.Parse(match.Groups[1].Value, CultureInfo.InvariantCulture);
				}
			}
			else if (File.Exists(array))
			{
				var content = File.ReadAllText(array);
				var cut = content.LastIndexOf('\n'); // everything after the last newline is an incomplete line
				content = cut >= 0 ? content[..(cut + 1)] : "[\n";
				if (!content.TrimEnd().EndsWith(']'))
				{
					File.WriteAllText(array, content + "]\n");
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
	/// a change at once if the field was not written within the interval (the line at the start counts), else only the latest value once the
	/// interval is over, and before any other change of the same device. A reading that changes in its last digit ten times a second would
	/// otherwise fill the file. Whole numbers, booleans, text and everything else are always written at once. Zero writes every change.</summary>
	public TimeSpan ContinuousInterval { get; set; } = TimeSpan.FromSeconds(1);

	private async Task WriteEvents(Active active)
	{
		var reader = active.Queue.Reader;
		// the state of each device as the file has it so far: a change is written as the fields that differ from it
		var states = active.Initial.ToDictionary(kv => kv.Key, kv => kv.Value.GetValueOrDefault("state") is Dictionary<string, object?> s
			? (Dictionary<string, object?>)Plain.Clone(s)! : new Dictionary<string, object?>());
		var interval = (long)(ContinuousInterval.TotalSeconds * Stopwatch.Frequency);
		var last = new Dictionary<(string Device, string Field), long>(); // when a value of the field was last written
		var pending = new Dictionary<(string Device, string Field), (object? Value, string By)>(); // a newer value, written when its interval is over

		var written = active.StartTimestamp; // the times in the file never go back (a value flushed by the clock, then an event made before it)
		void Write(long timestamp, string kind, string device, string by, params (string Key, object? Value)[] fields)
		{
			timestamp = written = Math.Max(written, timestamp);
			var line = new Dictionary<string, object?>
			{
				["t"] = Math.Round(Stopwatch.GetElapsedTime(active.StartTimestamp, timestamp).TotalSeconds, 6),
				["kind"] = kind,
				["device"] = device,
			};
			foreach (var (key, value) in fields) line[key] = value;
			line["by"] = by;
			active.Events.Write(JsonSerializer.Serialize(line, Json) + "\n");
			Interlocked.Increment(ref active.Count);
		}
		void WritePending(long timestamp, Func<(string Device, string Field), bool> which)
		{
			foreach (var key in pending.Keys.Where(which).ToList())
			{
				var (value, by) = pending[key];
				Write(timestamp, "value", key.Device, by, ("field", key.Field), ("value", value));
				pending.Remove(key);
				last[key] = timestamp;
			}
		}
		static bool Finite(object? value) => value is double or float && double.IsFinite(Convert.ToDouble(value, CultureInfo.InvariantCulture));
		static bool Integer(object? value) => value is int or long or short or byte or sbyte or uint or ulong or ushort;
		// a reading, or a list of readings (positions: [1.2, 3.4]), which is written whole
		bool Continuous(object? value) => interval > 0 && (Finite(value)
			|| value is List<object?> { Count: > 0 } list && list.All(v => v is null || Finite(v) || Integer(v)) && list.Any(Finite));
		static bool WholeNumbers(object? value) => Integer(value) || value is List<object?> { Count: > 0 } list && list.All(Integer);

		void Handle(DeviceEvent e)
		{
			switch (e.Kind)
			{
				case "patch" or "replace":
				{
					if (!states.TryGetValue(e.Device, out var state)) states[e.Device] = state = new();
					var lines = e.Kind == "patch" ? EventLines.Patch(state, e.Data)
						: e.Data.GetValueOrDefault("state") is Dictionary<string, object?> whole ? EventLines.Replace(state, whole) : [];
					// a change that is not a number (is_moving false, a status text, a field removed): the readings that wait for their interval
					// are written first, so that the position is in the file before the move is over
					if (lines.Any(l => l.Removed || !(Continuous(l.Value) || WholeNumbers(l.Value))))
					{
						foreach (var l in lines) pending.Remove((e.Device, l.Field));
						WritePending(e.Timestamp, key => key.Device == e.Device);
					}
					foreach (var l in lines)
					{
						var key = (e.Device, l.Field);
						if (l.Removed) { pending.Remove(key); Write(e.Timestamp, "removed", e.Device, e.By, ("field", l.Field)); continue; }
						if (Continuous(l.Value) && last.TryGetValue(key, out var when) && e.Timestamp - when < interval) { pending[key] = (l.Value, e.By); continue; }
						pending.Remove(key);
						if (Continuous(l.Value)) last[key] = e.Timestamp;
						else last.Remove(key); // after "no reading" (null) the next reading is written at once, not an interval later
						Write(e.Timestamp, "value", e.Device, e.By, ("field", l.Field), ("value", l.Value));
					}
					break;
				}
				case "action":
					WritePending(e.Timestamp, key => key.Device == e.Device);
					Write(e.Timestamp, "action", e.Device, e.By, ("action", e.Data.GetValueOrDefault("action")), ("args", e.Data.GetValueOrDefault("args")));
					break;
				case "status":
					WritePending(e.Timestamp, key => key.Device == e.Device);
					Write(e.Timestamp, "status", e.Device, e.By, ("status", e.Data.GetValueOrDefault("status")), ("error", e.Data.GetValueOrDefault("error")));
					break;
			}
		}

		try
		{
			// the state at the start, field by field, so that the file is complete without the header; a reading counts as written now
			foreach (var (device, info) in active.Initial)
			{
				Write(active.StartTimestamp, "status", device, "start", ("status", info.GetValueOrDefault("status")), ("error", info.GetValueOrDefault("error")));
				foreach (var l in EventLines.Whole(states[device]))
				{
					if (Continuous(l.Value)) last[(device, l.Field)] = active.StartTimestamp;
					Write(active.StartTimestamp, "value", device, "start", ("field", l.Field), ("value", l.Value));
				}
			}
			active.Events.Flush();
			var wait = reader.WaitToReadAsync().AsTask();
			while (true)
			{
				if (pending.Count > 0)
				{
					var due = Stopwatch.GetElapsedTime(Stopwatch.GetTimestamp(), pending.Keys.Min(k => last[k]) + interval);
					if (await Task.WhenAny(wait, Task.Delay(due > TimeSpan.Zero ? due : TimeSpan.Zero)) != wait)
					{
						var now = Stopwatch.GetTimestamp();
						WritePending(now, key => now - last[key] >= interval);
						active.Events.Flush();
						continue;
					}
				}
				if (!await wait) break;
				while (reader.TryRead(out var e)) Handle(e);
				active.Events.Flush(); // to the operating system: survives a crash of the server
				wait = reader.WaitToReadAsync().AsTask();
			}
			WritePending(Stopwatch.GetTimestamp(), _ => true);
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
			["events"] = new Dictionary<string, object?> { ["file"] = $"{active.Name}/events.jsonl" },
		};
		if (active.TagUnits.Count > 0) header["tag_units"] = active.TagUnits;
		if (RunInfo?.Invoke(active.By) is { } run) header["run"] = run;
		if (end is { } e)
		{
			if (endReason is not null) { header["interrupted"] = true; header["end_reason"] = endReason; }
			header["end_time"] = Iso(e);
			header["duration_s"] = Math.Round(Stopwatch.GetElapsedTime(active.StartTimestamp).TotalSeconds, 3); // the clock of the events' times, not the wall clock
			header["events"] = new Dictionary<string, object?> { ["file"] = $"{active.Name}/events.jsonl", ["count"] = active.Count };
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

	/// <summary>Writes text plain only when no YAML reader can take it for anything else (a number, a date, true, on, null): a tag "on" or a
	/// serial number "0123" stays text in PyYAML (YAML 1.1) and in YAML 1.2 readers alike.</summary>
	private sealed partial class StringConverter : IYamlTypeConverter
	{
		[GeneratedRegex(@"^[\p{L}_]([\p{L}\p{Nd}_ .\-]*[\p{L}\p{Nd}_.\-])?$")]
		private static partial Regex Safe();

		private static readonly HashSet<string> Words = new(StringComparer.OrdinalIgnoreCase) { "y", "n", "yes", "no", "true", "false", "on", "off", "null" };

		public bool Accepts(Type type) => type == typeof(string);

		public object? ReadYaml(IParser parser, Type type, ObjectDeserializer rootDeserializer) => throw new NotSupportedException();

		public void WriteYaml(IEmitter emitter, object? value, Type type, ObjectSerializer serializer)
		{
			var text = (string?)value ?? "";
			var plain = Safe().IsMatch(text) && !Words.Contains(text);
			emitter.Emit(new Scalar(null, null, text, plain ? ScalarStyle.Plain : ScalarStyle.DoubleQuoted, plain, !plain));
		}
	}

	/// <summary>A float in the events file: always with a decimal point or exponent (20.0, not 20), so that a reader keeps it a float; NaN and
	/// infinity, which JSON lacks, are null (an invalid reading).</summary>
	private sealed class EventFloat : JsonConverter<double>
	{
		public override double Read(ref Utf8JsonReader reader, Type typeToConvert, JsonSerializerOptions options) => reader.GetDouble();

		public override void Write(Utf8JsonWriter writer, double value, JsonSerializerOptions options) => Raw(writer, value, value.ToString("R", CultureInfo.InvariantCulture));

		internal static void Raw(Utf8JsonWriter writer, double value, string text)
		{
			if (!double.IsFinite(value)) writer.WriteNullValue();
			else writer.WriteRawValue(text.Contains('.') || text.Contains('E') ? text : text + ".0");
		}
	}

	private sealed class EventSingle : JsonConverter<float>
	{
		public override float Read(ref Utf8JsonReader reader, Type typeToConvert, JsonSerializerOptions options) => reader.GetSingle();

		public override void Write(Utf8JsonWriter writer, float value, JsonSerializerOptions options) => EventFloat.Raw(writer, value, value.ToString("R", CultureInfo.InvariantCulture));
	}
}
