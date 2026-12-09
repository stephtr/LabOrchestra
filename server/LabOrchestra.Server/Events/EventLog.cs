using System.Collections.Concurrent;
using System.Globalization;
using System.Text.Json;
using Microsoft.Data.Sqlite;

namespace LabOrchestra.Server.Events;

/// <summary>
/// The persistent memory of the server, outside the recordings (SQLite, one file in the data folder): what happened to devices (actions
/// with their caller, status changes), a low-rate history of the numeric fields of every device's state (one value per field per
/// <c>historyInterval</c>, so that a pressure curve of last week exists even when nothing was recording), and notes. Events are queued by the
/// bus listener and written by one thread in batches, so that a slow disk never delays a device.
/// </summary>
public sealed class EventLog : IHostedService, IDisposable
{
	public static readonly TimeSpan KeepEvents = TimeSpan.FromDays(90);
	public const double DefaultHistoryDays = 30, LeastHistoryDays = 1, MostHistoryDays = 3650;
	private double _historyDays = DefaultHistoryDays; // how long the history of numeric fields is kept
	/// <summary>Why the number of days cannot be changed here (it was set when the server was started), or null.</summary>
	public string? HistoryDaysFixed { get; }

	private readonly string _path;
	private readonly EventBus _bus;
	private readonly TimeSpan _historyInterval;
	private long _maxBytes; // 0: no limit
	private readonly Action<string, string>? _save; // (setting, value): the limit is kept in config.json
	private readonly SemaphoreSlim _enforcing = new(1, 1);
	/// <summary>The unit of the limit: 1 MB is 2^20 bytes, so that 1024 MB is a GB as the page shows it (1 GB = 1024 MB).</summary>
	public const long BytesPerMb = 1024 * 1024;
	public const double DefaultMaxMb = 1024, LeastMaxMb = 100;

	/// <summary>Why the limit cannot be changed here (it was set when the server was started), or null.</summary>
	public string? Fixed { get; }
	private DateTimeOffset _lastCapWarning = DateTimeOffset.MinValue;
	private readonly ILogger<EventLog> _log;
	private readonly BlockingCollection<Action<SqliteConnection>> _work = new(boundedCapacity: 100_000);
	private readonly Dictionary<(string, string), DateTimeOffset> _lastSampled = new();
	private Thread? _writer;
	private Task? _pruner;
	private readonly CancellationTokenSource _stopPrune = new();
	private Action<DeviceEvent>? _listener;

	public EventLog(string dataDir, EventBus bus, double historyIntervalSeconds, ILogger<EventLog> log, long maxBytes = 0, string? fixedBecause = null, Action<string, string>? save = null, double historyDays = DefaultHistoryDays, string? historyDaysFixed = null)
	{
		(_maxBytes, Fixed, _save, _historyDays, HistoryDaysFixed) = (maxBytes, fixedBecause, save, historyDays, historyDaysFixed);
		Directory.CreateDirectory(dataDir);
		(_path, _bus, _historyInterval, _log) = (Path.Combine(dataDir, "events.db"), bus, TimeSpan.FromSeconds(historyIntervalSeconds), log);
		using var db = Open();
		Execute(db, """
			PRAGMA journal_mode = WAL;
			CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL NOT NULL, device TEXT NOT NULL, kind TEXT NOT NULL, by TEXT NOT NULL, data TEXT NOT NULL);
			CREATE INDEX IF NOT EXISTS events_time ON events (time);
			CREATE INDEX IF NOT EXISTS events_device ON events (device, time);
			CREATE TABLE IF NOT EXISTS history (time REAL NOT NULL, device TEXT NOT NULL, path TEXT NOT NULL, value REAL NOT NULL);
			CREATE INDEX IF NOT EXISTS history_series ON history (device, path, time);
			CREATE TABLE IF NOT EXISTS notes (id TEXT PRIMARY KEY, time REAL NOT NULL, author TEXT NOT NULL, text TEXT NOT NULL, refs TEXT NOT NULL);
			""");
	}

	public Task StartAsync(CancellationToken cancel)
	{
		_listener = Enqueue;
		_bus.Published += _listener;
		_writer = new Thread(WriteLoop) { Name = "event-log", IsBackground = true };
		_writer.Start();
		_pruner = Task.Run(() => PruneLoopAsync(_stopPrune.Token));
		return Task.CompletedTask;
	}

	public Task StopAsync(CancellationToken cancel)
	{
		if (_listener is not null) _bus.Published -= _listener;
		_stopPrune.Cancel();
		_work.CompleteAdding();
		_writer?.Join(TimeSpan.FromSeconds(5)); // what is queued gets written
		return Task.CompletedTask;
	}

	public void Dispose() => _work.Dispose();

	private SqliteConnection Open()
	{
		var db = new SqliteConnection($"Data Source={_path};Pooling=False");
		db.Open();
		return db;
	}

	// --- writing ---------------------------------------------------------------------------------------------------
	private void Enqueue(DeviceEvent e)
	{
		var time = e.Time.ToUnixTimeMilliseconds() / 1000.0;
		switch (e.Kind)
		{
			case "action" or "status":
				var json = JsonSerializer.Serialize(e.Data);
				Add(db => Run(db, "INSERT INTO events (time, device, kind, by, data) VALUES ($t, $d, $k, $b, $x)", ("$t", time), ("$d", e.Device), ("$k", e.Kind), ("$b", e.By), ("$x", json)));
				break;
			case "patch" when e.Data.TryGetValue("set", out var set) && set is Dictionary<string, object?> values:
				Sample(e, time, values);
				break;
			case "replace" when e.Data.TryGetValue("state", out var state) && state is Dictionary<string, object?> whole:
				Sample(e, time, Flatten(whole));
				break;
		}
	}

	private void Sample(DeviceEvent e, double time, Dictionary<string, object?> values)
	{
		List<(string Path, double Value)>? due = null;
		lock (_lastSampled) // the bus calls from many threads
			foreach (var (path, value) in values)
			{
				if (value is null or bool or string || !IsNumber(value)) continue;
				var number = Convert.ToDouble(value, CultureInfo.InvariantCulture);
				if (double.IsNaN(number) || double.IsInfinity(number)) continue;
				if (_lastSampled.TryGetValue((e.Device, path), out var last) && e.Time - last < _historyInterval) continue;
				_lastSampled[(e.Device, path)] = e.Time;
				(due ??= []).Add((path, number));
			}
		if (due is null) return;
		Add(db =>
		{
			using var transaction = db.BeginTransaction();
			foreach (var (path, value) in due)
				Run(db, "INSERT INTO history (time, device, path, value) VALUES ($t, $d, $p, $v)", ("$t", time), ("$d", e.Device), ("$p", path), ("$v", value));
			transaction.Commit();
		});
	}

	private const int MaxPathsPerDevice = 500, MaxListIndex = 16;
	private readonly Dictionary<string, int> _pathCount = [];

	/// <summary>True for an element of a long list (<c>sensors.0.history.350.1</c>): curves, spectra and point lists are data, not
	/// values to follow, and each element would be a series of its own.</summary>
	private static bool InLongList(string path)
	{
		foreach (var part in path.Split('.'))
			if (int.TryParse(part, out var index) && index >= MaxListIndex) return true;
		return false;
	}

	private static bool IsNumber(object v) => v is byte or sbyte or short or ushort or int or uint or long or ulong or float or double or decimal;

	/// <summary>{"a": {"b": [1, 2]}} -> {"a.b.0": 1, "a.b.1": 2}: the same paths as in state patches.</summary>
	private static Dictionary<string, object?> Flatten(Dictionary<string, object?> state)
	{
		var result = new Dictionary<string, object?>();
		void Walk(string prefix, object? value)
		{
			switch (value)
			{
				case Dictionary<string, object?> map: foreach (var (k, v) in map) Walk(prefix.Length == 0 ? k : $"{prefix}.{k}", v); break;
				case System.Collections.IList list: for (var i = 0; i < list.Count; i++) Walk($"{prefix}.{i}", list[i]); break;
				default: result[prefix] = value; break;
			}
		}
		Walk("", state);
		return result;
	}

	private void Add(Action<SqliteConnection> work)
	{
		if (!_work.IsAddingCompleted && !_work.TryAdd(work)) _log.LogWarning("The event log cannot keep up; an entry was dropped");
	}

	private void WriteLoop()
	{
		using var db = Open();
		foreach (var work in _work.GetConsumingEnumerable())
		{
			try { work(db); }
			catch (Exception e) when (e is SqliteException or IOException) { _log.LogWarning("Could not write to the event log: {Message}", e.Message); }
		}
	}

	/// <summary>Removes old rows in the background, in small steps with a pause between them: a database that grew large (gigabytes)
	/// must neither hold up the start of the server nor block the writer for minutes. The file keeps its size (SQLite reuses the space),
	/// so the size limit counts the pages in use, not the file. The age limits are checked every 6 hours, the size limit every 10 minutes.</summary>
	private async Task PruneLoopAsync(CancellationToken cancel)
	{
		try
		{
			var lastAgePrune = DateTimeOffset.MinValue;
			while (!cancel.IsCancellationRequested)
			{
				using (var db = Open())
				{
					if (DateTimeOffset.UtcNow - lastAgePrune >= TimeSpan.FromHours(6))
					{
						await PruneAsync(db, cancel);
						lastAgePrune = DateTimeOffset.UtcNow;
					}
					await EnforceSizeLimitAsync(db, cancel);
				}
				await Task.Delay(TimeSpan.FromMinutes(10), cancel);
			}
		}
		catch (OperationCanceledException) { }
		catch (Exception e) when (e is SqliteException or IOException) { _log.LogWarning("Could not clean up the event log: {Message}", e.Message); }
	}

	/// <summary>The bytes of the pages that hold data (the file may be larger: freed pages are reused, not given back).</summary>
	private static long UsedBytes(SqliteConnection db)
	{
		long Pragma(string name)
		{
			using var command = db.CreateCommand();
			command.CommandText = $"PRAGMA {name}";
			return Convert.ToInt64(command.ExecuteScalar(), CultureInfo.InvariantCulture);
		}
		return (Pragma("page_count") - Pragma("freelist_count")) * Pragma("page_size");
	}

	/// <summary>The limit and what the log holds now, for the settings page (tab Data).</summary>
	public Dictionary<string, object?> Describe()
	{
		long used = 0, file = 0;
		try
		{
			using var db = Open();
			used = UsedBytes(db);
			foreach (var path in new[] { _path, _path + "-wal" }) if (File.Exists(path)) file += new FileInfo(path).Length;
		}
		catch (Exception e) when (e is SqliteException or IOException) { _log.LogWarning("Could not measure the event log: {Message}", e.Message); }
		return new() { ["max_mb"] = Interlocked.Read(ref _maxBytes) / (double)BytesPerMb, ["default_mb"] = DefaultMaxMb, ["least_mb"] = LeastMaxMb, ["used_bytes"] = used, ["file_bytes"] = file, ["events_days"] = (int)KeepEvents.TotalDays, ["history_days"] = Volatile.Read(ref _historyDays), ["default_history_days"] = DefaultHistoryDays, ["history_days_fixed"] = HistoryDaysFixed, ["fixed"] = Fixed };
	}

	/// <summary>Uses another limit from now on (0: none), saves it, and applies it at once.</summary>
	public void SetLimit(double megabytes)
	{
		if (Fixed is not null) throw new InvalidOperationException($"The size of the event log cannot be changed here: it is {Fixed}");
		if (double.IsNaN(megabytes) || megabytes < 0 || (megabytes > 0 && megabytes < LeastMaxMb)) throw new ArgumentException($"Give 0 (no limit) or at least {LeastMaxMb:0} MB.");
		_save?.Invoke("event_log_max_mb", megabytes.ToString("0.###", CultureInfo.InvariantCulture));
		Interlocked.Exchange(ref _maxBytes, (long)(megabytes * BytesPerMb));
		_log.LogInformation("The event log is limited to {Limit} from now on", megabytes == 0 ? "no size" : $"{megabytes:0.###} MB");
		_ = Task.Run(async () =>
		{
			try { using var db = Open(); await EnforceSizeLimitAsync(db, _stopPrune.Token); }
			catch (Exception e) when (e is SqliteException or IOException or OperationCanceledException) { }
		});
	}

	/// <summary>Keeps the history of numeric fields for another number of days from now on, saves it, and deletes what is older at once.</summary>
	public void SetHistoryDays(double days)
	{
		if (HistoryDaysFixed is not null) throw new InvalidOperationException($"The time the history is kept cannot be changed here: it is {HistoryDaysFixed}");
		if (double.IsNaN(days) || days < LeastHistoryDays || days > MostHistoryDays) throw new ArgumentException($"Give a number of days from {LeastHistoryDays:0} to {MostHistoryDays:0}.");
		_save?.Invoke("history_days", days.ToString("0.###", CultureInfo.InvariantCulture));
		Volatile.Write(ref _historyDays, days);
		_log.LogInformation("The history of numeric fields is kept for {Days} days from now on", days);
		_ = Task.Run(async () =>
		{
			try { using var db = Open(); await PruneAsync(db, _stopPrune.Token); }
			catch (Exception e) when (e is SqliteException or IOException or OperationCanceledException) { }
		});
	}

	private static long Count(SqliteConnection db, string table)
	{
		using var command = db.CreateCommand();
		command.CommandText = $"SELECT count(*) FROM {table}";
		return Convert.ToInt64(command.ExecuteScalar(), CultureInfo.InvariantCulture);
	}

	/// <summary>When the data is over the limit, the oldest rows go until it is at 90 % of it: from the table with more rows (a flood
	/// is in one of them; deleting from the other would lose what is still useful). Rows are numbered in the order they were written,
	/// so the lowest numbers are the oldest. Said once a day in the log, with what was deleted.</summary>
	private async Task EnforceSizeLimitAsync(SqliteConnection db, CancellationToken cancel)
	{
		var limit = Interlocked.Read(ref _maxBytes);
		if (limit <= 0 || UsedBytes(db) <= limit) return;
		if (!await _enforcing.WaitAsync(0, cancel)) return; // another check is at it
		try { await DeleteOldestAsync(db, limit, cancel); }
		finally { _enforcing.Release(); }
	}

	private async Task DeleteOldestAsync(SqliteConnection db, long limit, CancellationToken cancel)
	{
		var target = limit / 10 * 9;
		long events = Count(db, "events"), history = Count(db, "history"), deletedEvents = 0, deletedHistory = 0;
		while (UsedBytes(db) > target && events + history > 0)
		{
			var table = history >= events ? "history" : "events";
			using var command = db.CreateCommand();
			command.CommandText = $"DELETE FROM {table} WHERE rowid IN (SELECT rowid FROM {table} ORDER BY rowid LIMIT 5000)";
			var deleted = command.ExecuteNonQuery();
			if (deleted == 0) break;
			if (table == "history") (history, deletedHistory) = (history - deleted, deletedHistory + deleted);
			else (events, deletedEvents) = (events - deleted, deletedEvents + deleted);
			await Task.Delay(20, cancel);
		}
		if (DateTimeOffset.UtcNow - _lastCapWarning > TimeSpan.FromHours(24))
		{
			_lastCapWarning = DateTimeOffset.UtcNow;
			_log.LogWarning("The event log is over its limit of {Max} MB (event_log_max_mb): the oldest rows were deleted ({History:N0} of the history, {Events:N0} events). Something writes far more than usual: see the state of devices with long lists, and actions called in a loop", limit / BytesPerMb, deletedHistory, deletedEvents);
		}
	}

	private async Task PruneAsync(SqliteConnection db, CancellationToken cancel)
	{
		var now = DateTimeOffset.UtcNow;
		foreach (var (table, keep) in new[] { ("events", KeepEvents), ("history", TimeSpan.FromDays(Volatile.Read(ref _historyDays))) })
		{
			var limit = (now - keep).ToUnixTimeSeconds();
			while (true)
			{
				using var command = db.CreateCommand();
				command.CommandText = $"DELETE FROM {table} WHERE rowid IN (SELECT rowid FROM {table} WHERE time < $t LIMIT 5000)";
				Bind(command, ("$t", limit));
				if (command.ExecuteNonQuery() == 0) break;
				await Task.Delay(20, cancel);
			}
		}
	}

	// --- reading ---------------------------------------------------------------------------------------------------
	/// <summary>Waits until everything queued so far is written (for tests and for a reader that wants to see its own events).</summary>
	public void Flush()
	{
		using var done = new ManualResetEventSlim();
		Add(_ => done.Set());
		done.Wait(TimeSpan.FromSeconds(10));
	}

	public List<Dictionary<string, object?>> Events(string? device, string? kind, double since, double until, int limit)
	{
		Flush();
		using var db = Open();
		using var command = db.CreateCommand();
		command.CommandText = "SELECT id, time, device, kind, by, data FROM events WHERE time >= $s AND time <= $u AND ($d IS NULL OR device = $d) AND ($k IS NULL OR kind = $k) ORDER BY id DESC LIMIT $l";
		Bind(command, ("$s", since), ("$u", until <= 0 ? double.MaxValue : until), ("$d", device), ("$k", kind), ("$l", limit));
		var rows = new List<Dictionary<string, object?>>();
		using var reader = command.ExecuteReader();
		while (reader.Read())
			rows.Add(new() { ["id"] = reader.GetInt64(0), ["time"] = reader.GetDouble(1), ["device"] = reader.GetString(2), ["kind"] = reader.GetString(3), ["by"] = reader.GetString(4), ["data"] = Plain.FromJson(JsonDocument.Parse(reader.GetString(5)).RootElement) });
		rows.Reverse(); // oldest first
		return rows;
	}

	public const int MostUnthinnedPoints = 1_000_000;

	/// <summary>The history of one field as [time, value] pairs, at most <paramref name="maxPoints"/> (0: every value, up to <see cref="MostUnthinnedPoints"/>; more is an <see cref="ArgumentException"/>): buckets of equal length, each giving its mean.</summary>
	public List<double[]> History(string device, string path, double since, double until, int maxPoints)
	{
		Flush();
		using var db = Open();
		using var command = db.CreateCommand();
		command.CommandText = "SELECT time, value FROM history WHERE device = $d AND path = $p AND time >= $s AND time <= $u ORDER BY time";
		Bind(command, ("$d", device), ("$p", path), ("$s", since), ("$u", until <= 0 ? double.MaxValue : until));
		var points = new List<double[]>();
		using (var reader = command.ExecuteReader())
			while (reader.Read())
			{
				points.Add([reader.GetDouble(0), reader.GetDouble(1)]);
				// no max_points: every value, but not without end. Said as an error, not by thinning quietly (a script expects the real values).
				if (maxPoints <= 0 && points.Count > MostUnthinnedPoints)
					throw new ArgumentException($"That is more than {MostUnthinnedPoints.ToString("N0", CultureInfo.InvariantCulture)} points: give a shorter range (since / until) or max_points, which averages the series down to that many points.");
			}
		if (maxPoints <= 0 || points.Count <= maxPoints) return points;
		var size = (double)points.Count / maxPoints;
		return Enumerable.Range(0, maxPoints).Select(i =>
		{
			var bucket = points.Skip((int)(i * size)).Take(Math.Max(1, (int)((i + 1) * size) - (int)(i * size))).ToList();
			return new[] { bucket.Average(p => p[0]), bucket.Average(p => p[1]) };
		}).ToList();
	}

	public string AddNote(string text, IEnumerable<string>? refs, string author)
	{
		if (string.IsNullOrWhiteSpace(text)) throw new ArgumentException("A note needs text");
		var id = Guid.NewGuid().ToString("N");
		var time = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;
		var json = JsonSerializer.Serialize(refs ?? []);
		Add(db => Run(db, "INSERT INTO notes (id, time, author, text, refs) VALUES ($i, $t, $a, $x, $r)", ("$i", id), ("$t", time), ("$a", author), ("$x", text), ("$r", json)));
		return id;
	}

	/// <summary>Notes, newest last; with <paramref name="reference"/> only those that point at it (a device id, a recording id, ...).</summary>
	public List<Dictionary<string, object?>> Notes(string? reference, double since, int limit)
	{
		Flush();
		using var db = Open();
		using var command = db.CreateCommand();
		command.CommandText = "SELECT id, time, author, text, refs FROM notes WHERE time >= $s ORDER BY time DESC";
		Bind(command, ("$s", since));
		var rows = new List<Dictionary<string, object?>>();
		using var reader = command.ExecuteReader();
		while (reader.Read() && rows.Count < limit)
		{
			var refs = JsonSerializer.Deserialize<List<string>>(reader.GetString(4)) ?? [];
			if (reference is not null && !refs.Contains(reference)) continue;
			rows.Add(new() { ["id"] = reader.GetString(0), ["time"] = reader.GetDouble(1), ["author"] = reader.GetString(2), ["text"] = reader.GetString(3), ["refs"] = refs });
		}
		rows.Reverse();
		return rows;
	}

	private static void Execute(SqliteConnection db, string sql)
	{
		using var command = db.CreateCommand();
		command.CommandText = sql;
		command.ExecuteNonQuery();
	}

	private static void Run(SqliteConnection db, string sql, params (string Name, object? Value)[] parameters)
	{
		using var command = db.CreateCommand();
		command.CommandText = sql;
		Bind(command, parameters);
		command.ExecuteNonQuery();
	}

	private static void Bind(SqliteCommand command, params (string Name, object? Value)[] parameters)
	{
		foreach (var (name, value) in parameters) command.Parameters.AddWithValue(name, value ?? DBNull.Value);
	}
}
