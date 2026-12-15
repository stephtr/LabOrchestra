using LabOrchestra.Sdk;
using LabOrchestra.Sdk.Imaging;

namespace LabOrchestra.Plugins.Demo;

/// <summary>An analysis of another device on a camera's frames, offered by the camera as a view of its own: the mean of the newest N frames minus the
/// mean of the N before (a demonstration of <see cref="CameraLink"/> and <see cref="IFrameView"/>; the camera's own <c>differential</c> view does the same
/// in integers).</summary>
[Driver("demo_difference_view", Title = "Demo difference view", Category = "example", Description = "A view of a camera's frames from another device: newest N frames minus the N before.")]
public sealed class DemoDifferenceView : Device<DemoDifferenceView.Settings, DemoDifferenceView.Data>
{
	public sealed class Settings
	{
		/// <summary>The camera whose frames it analyses.</summary>
		[DeviceRef(Profiles.Camera)] public string Camera { get; set; } = "";
		/// <summary>N: frames in each of the two means.</summary>
		public int Frames { get; set; } = 4;
		/// <summary>Starts the camera when the device starts.</summary>
		public bool StartCamera { get; set; }
		/// <summary>Throws from the analysis after this many frames (to see a failing analysis fail this device, not the camera); 0: never.</summary>
		public int FailAfter { get; set; }
		/// <summary>Sleeps this long per frame (to see an analysis that is slower than its camera skip frames).</summary>
		public double SleepMs { get; set; }
	}

	public sealed class Data
	{
		/// <summary>Frames analysed, over all runs.</summary>
		public long Analysed { get; set; }
		/// <summary>Instances made by the factory (one per run of the camera, or after <c>renew</c>).</summary>
		public int Instances { get; set; }
		/// <summary>Instances completed at the end of their run.</summary>
		public int Completed { get; set; }
		/// <summary>Times the camera stopped while this device waited for it, and how many instances were complete when the wait returned.</summary>
		public int Stops { get; set; }
		public int CompletedAtStop { get; set; }
		public long Skipped { get; set; }
		public double Backlog { get; set; }
		[Unit("Hz")] public double FrameRate { get; set; }
		public string? RateProblem { get; set; }
		/// <summary>The frame rate set of the run the newest instance was made for (null: free running).</summary>
		[Unit("Hz")] public double? FormatRate { get; set; }
	}

	private Attachment? _attachment;
	private long _analysed;
	private int _instances, _completed;

	public override async Task RunAsync(CancellationToken cancel)
	{
		var link = LinkCamera(Options.Camera);
		using var attachment = _attachment = link.Attach(format => new Difference(this, format));
		if (Options.StartCamera) await link.StartAsync(cancel);
		while (!cancel.IsCancellationRequested)
		{
			if (link.IsRunning)
			{
				var waiting = link.WaitStoppedAsync(cancel);
				while (!waiting.IsCompleted) { Publish(); await Task.WhenAny(waiting, Task.Delay(250, cancel)); }
				await waiting;
				var completed = Volatile.Read(ref _completed);
				Update(s => (s.Stops, s.CompletedAtStop) = (s.Stops + 1, completed));
			}
			Publish();
			await Task.Delay(100, cancel);
		}
	}

	private void Publish()
	{
		if (_attachment is not { } a) return;
		var (analysed, instances, completed) = (Interlocked.Read(ref _analysed), Volatile.Read(ref _instances), Volatile.Read(ref _completed));
		Update(s => (s.Analysed, s.Instances, s.Completed, s.Skipped, s.Backlog, s.FrameRate, s.RateProblem) =
			(analysed, instances, completed, a.Skipped, Math.Round(a.Backlog, 2), Math.Round(a.FrameRate, 3), a.RateProblem));
	}

	/// <summary>Makes a new instance at the next frame (the old one is completed).</summary>
	[Action]
	public void Renew() => _attachment?.Renew();

	private sealed class Difference : IFrameView
	{
		private readonly DemoDifferenceView _device;
		private readonly int _n, _size;
		private readonly Queue<ushort[]> _frames = new();
		private readonly long[] _newer, _older; // sums of the newest N and the N before
		private readonly Queue<ushort[]> _spare = new();

		public Difference(DemoDifferenceView device, FrameFormat format)
		{
			(_device, _n, _size) = (device, Math.Max(1, device.Options.Frames), format.Width * format.Height);
			(_newer, _older) = (new long[_size], new long[_size]);
			Interlocked.Increment(ref device._instances);
			device.Update(s => s.FormatRate = format.FrameRate);
		}

		public ViewInfo View => new($"Difference of {_n} frames", "counts", Symmetric: true);

		public void Analyse(Frame frame)
		{
			var count = Interlocked.Increment(ref _device._analysed);
			if (_device.Options.FailAfter > 0 && count >= _device.Options.FailAfter) throw new InvalidOperationException($"told to fail after {_device.Options.FailAfter} frames");
			if (_device.Options.SleepMs > 0) Thread.Sleep(TimeSpan.FromMilliseconds(_device.Options.SleepMs));
			var copy = _spare.Count > 0 ? _spare.Dequeue() : new ushort[_size];
			frame.Pixels.CopyTo(copy);
			_frames.Enqueue(copy);
			Add(_newer, copy, 1);
			if (_frames.Count > _n) // the frame N back moves from the newer sum to the older
			{
				var moving = _frames.ElementAt(_frames.Count - 1 - _n);
				Add(_newer, moving, -1);
				Add(_older, moving, 1);
			}
			if (_frames.Count > 2 * _n)
			{
				var gone = _frames.Dequeue();
				Add(_older, gone, -1);
				_spare.Enqueue(gone);
			}
		}

		private static void Add(long[] sum, ushort[] frame, int sign)
		{
			for (var i = 0; i < sum.Length; i++) sum[i] += sign * frame[i];
		}

		public bool Render(Span<float> into)
		{
			if (_frames.Count < 2 * _n) return false;
			var inverse = 1f / _n;
			for (var i = 0; i < _size; i++) into[i] = (_newer[i] - _older[i]) * inverse;
			return true;
		}

		public void Complete() => Interlocked.Increment(ref _device._completed);
	}
}
