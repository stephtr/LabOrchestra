using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using LabOrchestra.Server.Devices;
using LabOrchestra.Server.Logging;

namespace LabOrchestra.Server.Supervision;

/// <summary>
/// Watches the memory and processor time of every worker of a Python device or service, read from the operating system (the worker is not asked:
/// one stuck in a loop is measured all the same). A worker that holds more than <see cref="MemoryLimitBytes"/>, or keeps most of one core busy for
/// <see cref="CpuWindow"/>, is marked on the Devices page (the registry's <c>resources</c>) and gets one warning in its log; the mark goes when it is
/// over. Nothing is stopped or restarted: a device may need it, and a restart may touch hardware. Workers on other computers and procedure runs
/// (an analysis that maps a recording counts its pages) are not watched.
/// </summary>
public sealed class WorkerResources(DeviceRegistry registry, LogStore logs, ILogger<WorkerResources> log) : BackgroundService
{
	public const long MemoryLimitBytes = 1024L * 1024 * 1024;
	/// <summary>Cores (processor seconds per second) at or above which a worker counts as busy: a loop without a pause keeps one core at 1.0.</summary>
	public const double CpuLimit = 0.9;
	private static readonly TimeSpan CpuWindow = Seconds("LABORCHESTRA_RESOURCE_WINDOW_S", 30);
	private static readonly TimeSpan Interval = Seconds("LABORCHESTRA_RESOURCE_INTERVAL_S", 5);
	/// <summary>While a mark is shown, its numbers are sent again at most this often (every sample would be a device event).</summary>
	private static readonly TimeSpan Refresh = TimeSpan.FromSeconds(30);

	/// <summary>Only for tests, which cannot wait half a minute.</summary>
	private static TimeSpan Seconds(string variable, double fallback) =>
		TimeSpan.FromSeconds(double.TryParse(Environment.GetEnvironmentVariable(variable), System.Globalization.CultureInfo.InvariantCulture, out var s) && s > 0 ? s : fallback);

	private sealed class Watched(Process process)
	{
		public Process Process { get; } = process;
		public Queue<(DateTime Time, double CpuSeconds)> Samples { get; } = new();
		public bool HighMemory, HighCpu;
		public DateTime Sent;
	}

	private readonly Dictionary<string, Watched> _watched = new();

	public void Watch(string id, Process process) { lock (_watched) _watched[id] = new Watched(process); }

	public void Forget(string id, Process process)
	{
		lock (_watched)
		{
			if (!_watched.TryGetValue(id, out var w) || w.Process != process) return;
			_watched.Remove(id);
		}
		registry.SetResources(id, null);
	}

	protected override async Task ExecuteAsync(CancellationToken stop)
	{
		using var timer = new PeriodicTimer(Interval);
		while (await timer.WaitForNextTickAsync(stop))
		{
			List<(string Id, Watched W)> all;
			lock (_watched) all = _watched.Select(kv => (kv.Key, kv.Value)).ToList();
			foreach (var (id, w) in all)
			{
				try { Sample(id, w); }
				catch (Exception e) when (e is InvalidOperationException or Win32Exception or NotSupportedException) { } // it ended meanwhile
				catch (Exception e) { log.LogDebug(e, "Could not measure the worker of {Device}", id); }
			}
		}
	}

	private void Sample(string id, Watched w)
	{
		if (w.Process.HasExited) return;
		var (memory, cpuSeconds) = Measure(w.Process);
		var now = DateTime.UtcNow;
		w.Samples.Enqueue((now, cpuSeconds));
		while (w.Samples.Count > 2 && now - w.Samples.ElementAt(1).Time >= CpuWindow) w.Samples.Dequeue();
		var first = w.Samples.Peek();
		var span = (now - first.Time).TotalSeconds;
		var cores = span > 0 ? (cpuSeconds - first.CpuSeconds) / span : 0;
		// busy only once the samples cover the whole window: a worker that starts up (imports, an environment) is busy for a moment
		var highCpu = span >= CpuWindow.TotalSeconds * 0.95 && cores >= CpuLimit;
		var highMemory = memory > MemoryLimitBytes;
		var memoryMb = Math.Round(memory / 1048576.0);
		var share = cores / Environment.ProcessorCount;

		if (highMemory != w.HighMemory)
			logs.Add($"device:{id}", highMemory ? "WARNING" : "INFO", "supervisor", highMemory
				? $"The worker uses {memoryMb:0} MB of memory (more than {MemoryLimitBytes / 1048576} MB). If it keeps growing, something in the device's code holds on to data (a list that is never emptied, a cache)."
				: $"The worker's memory is below {MemoryLimitBytes / 1048576} MB again ({memoryMb:0} MB)");
		if (highCpu != w.HighCpu)
			logs.Add($"device:{id}", highCpu ? "WARNING" : "INFO", "supervisor", highCpu
				? $"The worker has kept {cores * 100:0} % of a processor core busy for {CpuWindow.TotalSeconds:0} s. A loop in run() without a pause (self.sleep(...)) does that."
				: "The worker no longer keeps a processor core busy");
		var changed = highMemory != w.HighMemory || highCpu != w.HighCpu;
		(w.HighMemory, w.HighCpu) = (highMemory, highCpu);
		if (!highMemory && !highCpu)
		{
			if (changed) registry.SetResources(id, null);
			return;
		}
		if (!changed && now - w.Sent < Refresh) return;
		w.Sent = now;
		registry.SetResources(id, new Dictionary<string, object?>
		{
			["memory_mb"] = memoryMb,
			["cpu_cores"] = Math.Round(cores, 2),
			["cpu_share"] = Math.Round(share, 3),
			["high_memory"] = highMemory,
			["high_cpu"] = highCpu,
		});
	}

	/// <summary>Resident memory and processor seconds of the worker and, on Windows, of its children: the python.exe of an environment there is a
	/// small launcher that runs the interpreter as a child process.</summary>
	private static (long Memory, double CpuSeconds) Measure(Process process)
	{
		process.Refresh();
		var memory = process.WorkingSet64;
		var cpu = process.TotalProcessorTime.TotalSeconds;
		if (OperatingSystem.IsWindows())
			foreach (var pid in WindowsChildren.Of(process.Id))
			{
				try
				{
					using var child = Process.GetProcessById(pid);
					memory += child.WorkingSet64;
					cpu += child.TotalProcessorTime.TotalSeconds;
				}
				catch (Exception e) when (e is ArgumentException or InvalidOperationException or Win32Exception) { }
			}
		return (memory, cpu);
	}

	private static class WindowsChildren
	{
		[StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
		private struct Entry
		{
			public uint Size, Usage, ProcessId;
			public nuint DefaultHeapId;
			public uint ModuleId, Threads, ParentProcessId;
			public int PriorityClassBase;
			public uint Flags;
			[MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string ExeFile;
		}

		[DllImport("kernel32", SetLastError = true)] private static extern nint CreateToolhelp32Snapshot(uint flags, uint processId);
		[DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)] private static extern bool Process32FirstW(nint snapshot, ref Entry entry);
		[DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)] private static extern bool Process32NextW(nint snapshot, ref Entry entry);
		[DllImport("kernel32")] private static extern bool CloseHandle(nint handle);

		/// <summary>Every process below the given one (children, their children, ...).</summary>
		public static List<int> Of(int root)
		{
			var parents = new List<(int Pid, int Parent)>();
			var snapshot = CreateToolhelp32Snapshot(2, 0); // TH32CS_SNAPPROCESS
			if (snapshot == -1) return [];
			try
			{
				var entry = new Entry { Size = (uint)Marshal.SizeOf<Entry>() };
				for (var ok = Process32FirstW(snapshot, ref entry); ok; ok = Process32NextW(snapshot, ref entry))
					parents.Add(((int)entry.ProcessId, (int)entry.ParentProcessId));
			}
			finally { CloseHandle(snapshot); }
			var found = new List<int>();
			var below = new HashSet<int> { root };
			for (var added = true; added;)
			{
				added = false;
				foreach (var (pid, parent) in parents)
					if (below.Contains(parent) && below.Add(pid)) { found.Add(pid); added = true; }
			}
			return found;
		}
	}
}
