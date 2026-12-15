using System.Diagnostics;
using Microsoft.Extensions.Logging;

namespace LabOrchestra.Sdk.Imaging;

/// <summary>What the frames of one run of a camera are: their size, the significant bits, the frame rate (the rate set; for a camera that runs freely
/// the rate it says it reaches, which a new exposure changes into a new format; null when a free-running camera does not say) and the region of the
/// sensor they show. An analysis is made for one
/// format (<see cref="CameraLink.Attach"/>) and never sees another.</summary>
public sealed record FrameFormat(int Width, int Height, int BitDepth, double? FrameRate, Roi Region);

/// <summary>Works on every frame of a camera (see <see cref="CameraLink.Attach"/>). Everything of it runs on one thread of its own, never two calls at
/// once: the factory that made it, <see cref="Analyse"/>, <see cref="Complete"/>, the <see cref="IFrameView.Render"/> and
/// <see cref="IFrameOverlay.Overlay"/> of a view or overlay, and <c>Dispose</c> (if it is <see cref="IDisposable"/>). An exception from any of them fails
/// the device that attached it (logged, restarted with backoff, as an exception in <see cref="Device.RunAsync"/>); the camera goes on.</summary>
public interface IFrameAnalysis
{
	/// <summary>Every frame of the run, in order. The frame is valid during the call only: copy what you keep. <see cref="Frame.Sequence"/> shows a
	/// gap for frames this analysis did not get (it was too slow, or they were lost before the pipeline); <see cref="Frame.Timestamp"/> is the frame's
	/// time (the camera's own clock when <see cref="Frame.CameraTime"/>).</summary>
	void Analyse(Frame frame);

	/// <summary>After the last frame of the run (the camera stopped, or the run ends for a new region or rate), before the instance is disposed: hand
	/// over what is pending.</summary>
	void Complete() { }
}

/// <summary>An analysis that makes a picture of its own, offered by the camera as a view (state <c>views</c>; the <c>image</c> stream's parameter
/// <c>view</c> = the name of the attaching device).</summary>
public interface IFrameView : IFrameAnalysis
{
	/// <summary>Title and unit of the picture; read when the instance is made.</summary>
	ViewInfo View { get; }

	/// <summary>Writes the picture of the frame analysed last into <paramref name="into"/> (<see cref="FrameFormat.Width"/> x
	/// <see cref="FrameFormat.Height"/> values, row by row), as real values in the view's unit (not scaled for a display: the camera maps them to grey).
	/// False: no picture yet. Called when a client wants a picture, at most at its rate, after the current <see cref="IFrameAnalysis.Analyse"/>.</summary>
	bool Render(Span<float> into);
}

/// <summary>Title and unit of a view. <paramref name="Symmetric"/>: values around zero (a difference), shown with automatic levels symmetric around it.</summary>
public sealed record ViewInfo(string Title, string Unit = "counts", bool Symmetric = false);

/// <summary>An analysis that draws over the camera's picture (state <c>overlays</c>; asked for with the <c>image</c> stream's parameter
/// <c>overlays</c>).</summary>
public interface IFrameOverlay : IFrameAnalysis
{
	string OverlayTitle { get; }

	/// <summary>The shapes for the frame analysed last, in pixels of the frame (0, 0 is the upper left corner of the region the camera reads). Called
	/// when a client shows the overlay, at most every 10 ms, after the current <see cref="IFrameAnalysis.Analyse"/>.</summary>
	IReadOnlyList<Shape> Overlay();
}

/// <summary>The colour of a shape, from the dashboard's colours.</summary>
public enum Tone { Accent, Good, Warn, Bad }

/// <summary>Something drawn over a camera's picture, in pixels of the frame.</summary>
public abstract record Shape
{
	public Tone Tone { get; init; } = Tone.Accent;

	public static Shape Line(double x1, double y1, double x2, double y2) => new LineShape(x1, y1, x2, y2);
	public static Shape Ellipse(double x, double y, double radiusX, double radiusY) => new EllipseShape(x, y, radiusX, radiusY);
	public static Shape Rectangle(double x, double y, double width, double height) => new RectangleShape(x, y, width, height);
	/// <summary>A cross centred on <paramref name="x"/>, <paramref name="y"/>, <paramref name="size"/> pixels from end to end.</summary>
	public static Shape Crosshair(double x, double y, double size) => new CrosshairShape(x, y, size);
	/// <summary>Text whose upper left corner is at <paramref name="x"/>, <paramref name="y"/>.</summary>
	public static Shape Text(double x, double y, string text) => new TextShape(x, y, text);

	/// <summary>As sent in the image stream's meta.</summary>
	internal abstract Dictionary<string, object?> ToMeta();

	private protected Dictionary<string, object?> Meta(string kind) => new() { ["kind"] = kind, ["tone"] = Tone.ToString().ToLowerInvariant() };

	private sealed record LineShape(double X1, double Y1, double X2, double Y2) : Shape
	{
		internal override Dictionary<string, object?> ToMeta() { var m = Meta("line"); (m["x1"], m["y1"], m["x2"], m["y2"]) = (X1, Y1, X2, Y2); return m; }
	}

	private sealed record EllipseShape(double X, double Y, double RadiusX, double RadiusY) : Shape
	{
		internal override Dictionary<string, object?> ToMeta() { var m = Meta("ellipse"); (m["x"], m["y"], m["radius_x"], m["radius_y"]) = (X, Y, RadiusX, RadiusY); return m; }
	}

	private sealed record RectangleShape(double X, double Y, double Width, double Height) : Shape
	{
		internal override Dictionary<string, object?> ToMeta() { var m = Meta("rectangle"); (m["x"], m["y"], m["width"], m["height"]) = (X, Y, Width, Height); return m; }
	}

	private sealed record CrosshairShape(double X, double Y, double Size) : Shape
	{
		internal override Dictionary<string, object?> ToMeta() { var m = Meta("crosshair"); (m["x"], m["y"], m["size"]) = (X, Y, Size); return m; }
	}

	private sealed record TextShape(double X, double Y, string Value) : Shape
	{
		internal override Dictionary<string, object?> ToMeta() { var m = Meta("text"); (m["x"], m["y"], m["text"]) = (X, Y, Value); return m; }
	}
}

/// <summary>What the camera's side of a link is (implemented by <see cref="CameraBase{TOptions, TState}"/>, which is generic).</summary>
internal interface ILinkedCamera
{
	string Id { get; }
	ILogger Log { get; }
	bool IsAcquiring { get; }
	long StopCount { get; }
	long LatestSequence { get; }
	Task StartForLinkAsync();
	void AddAnalysis(Attachment attachment);
	void RemoveAnalysis(Attachment attachment);
	void AnalysesChanged();
}

/// <summary>
/// A link from a device to a camera of the same server, by its id (<see cref="Device.LinkCamera"/>): start it, wait for it to stop, and attach analyses
/// to its frames. The link follows the camera device through restarts (it is looked up again); it ends when the linking device stops.
/// <code>
/// // an analysis that the camera offers as a view of its own
/// public override async Task RunAsync(CancellationToken cancel)
/// {
///     using var attachment = LinkCamera(Options.Camera).Attach(format => new Difference(format, Options.Frames));
///     await Task.Delay(Timeout.Infinite, cancel);
/// }
/// </code>
/// </summary>
public sealed class CameraLink
{
	private readonly Device _owner;
	private readonly List<Attachment> _attachments = [];

	internal CameraLink(Device owner, string cameraId)
	{
		if (string.IsNullOrWhiteSpace(cameraId)) throw new ArgumentException("No camera is chosen: set the option that names the camera (its device id)");
		(_owner, CameraId) = (owner, cameraId);
	}

	/// <summary>The id of the camera device.</summary>
	public string CameraId { get; }

	/// <summary>Whether the camera acquires now.</summary>
	public bool IsRunning => Resolve() is { IsAcquiring: true };

	internal ILinkedCamera? Resolve()
	{
		var device = _owner.FindDevice?.Invoke(CameraId);
		return device as ILinkedCamera;
	}

	/// <summary>Starts the camera if it is stopped and returns once its frames arrive. Waits up to 30 s for the camera device to be ready (devices start
	/// side by side); throws when it is not, when it is not a camera, or when no frame comes within 10 s.</summary>
	public async Task StartAsync(CancellationToken cancel)
	{
		var camera = await WaitForCameraAsync(cancel);
		var before = camera.LatestSequence;
		var wasRunning = camera.IsAcquiring;
		await camera.StartForLinkAsync();
		var deadline = Stopwatch.GetTimestamp() + Stopwatch.Frequency * 10;
		while (camera.LatestSequence == before || (!wasRunning && camera.LatestSequence == 0))
		{
			if (Stopwatch.GetTimestamp() > deadline) throw new TimeoutException($"The camera '{CameraId}' was started but delivered no frame within 10 s");
			await Task.Delay(10, cancel);
		}
	}

	private async Task<ILinkedCamera> WaitForCameraAsync(CancellationToken cancel)
	{
		var deadline = Stopwatch.GetTimestamp() + Stopwatch.Frequency * 30;
		while (true)
		{
			if (Resolve() is { } camera) return camera;
			if (_owner.FindDevice?.Invoke(CameraId) is { } other)
				throw new InvalidOperationException($"The device '{CameraId}' is not a camera (a C# device with the camera profile)");
			if (Stopwatch.GetTimestamp() > deadline)
				throw new InvalidOperationException($"The camera '{CameraId}' is not ready: it is not in devices.json, it is offline or in error, or it runs in another process (only cameras of this server can be linked)");
			await Task.Delay(200, cancel);
		}
	}

	/// <summary>Completes when the camera is stopped (by a person, a script, or the camera device stopping), after the analyses have finished its frames
	/// (<see cref="IFrameAnalysis.Complete"/>); not when it restarts for a new region or rate. Completes at once when it is not running.</summary>
	public async Task WaitStoppedAsync(CancellationToken cancel)
	{
		var camera = Resolve();
		if (camera is null || !camera.IsAcquiring) return;
		var stops = camera.StopCount;
		while (true)
		{
			await Task.Delay(20, cancel);
			if (!ReferenceEquals(Resolve(), camera) || camera.StopCount != stops) return;
		}
	}

	/// <summary>Attaches an analysis to the camera's frames. <paramref name="create"/> is called at the first frame of every run of the camera (also after
	/// a new region or frame rate), on the analysis's own thread, with the format of that run; the instance is disposed (if it is <see cref="IDisposable"/>)
	/// when the run ends. It goes on through stops, starts and restarts of the camera device until the attachment is disposed or the linking device stops.</summary>
	public Attachment Attach(Func<FrameFormat, IFrameAnalysis> create)
	{
		var attachment = new Attachment(this, _owner, create);
		lock (_attachments) _attachments.Add(attachment);
		attachment.Begin();
		return attachment;
	}

	internal void Forget(Attachment attachment)
	{
		lock (_attachments) _attachments.Remove(attachment);
	}

	/// <summary>The linking device stops: every attachment ends.</summary>
	internal void End()
	{
		List<Attachment> all;
		lock (_attachments) all = [.. _attachments];
		foreach (var attachment in all) attachment.Dispose();
	}
}

/// <summary>An analysis attached to a camera (<see cref="CameraLink.Attach"/>), with how it keeps up. Dispose it to detach.</summary>
public sealed class Attachment : IFrameConsumer, IDisposable
{
	private const int DrainMs = 2000;
	private readonly CameraLink _link;
	private readonly Device _owner;
	private readonly Func<FrameFormat, IFrameAnalysis> _create;
	private readonly object _lock = new();
	private Thread? _thread;
	private volatile bool _disposed;
	private Exception? _fault;
	private ILinkedCamera? _camera;
	private long _lastResolve;

	// the run of the camera: its queue and format (set by the camera's thread, taken by the analysis thread)
	private FrameQueue? _queue;
	private FrameFormat? _format;
	private int _formatVersion;
	private TaskCompletionSource? _ending;
	private long _endingSince;
	private long _skippedBefore; // of the runs before this one

	// the instance and what it is
	private IFrameAnalysis? _instance;
	private int _instanceVersion = -1;
	private volatile bool _renew;
	private long _lastSequence;
	private double _lastTimestamp;
	private bool _lastCameraTime;

	// the measured rate of this instance: the first frame and the newest
	private long _rateSequence;
	private double _rateTime, _measured, _rateCheckedAt;
	private bool _rateWarned;

	// pictures and overlays, made on the analysis thread when a client asks
	private volatile bool _viewWanted;
	private long _overlayWantedUntil, _overlayAt;
	private ViewPicture? _picture;
	private readonly List<float[]> _spare = [];
	private OverlayResult? _overlay;

	internal Attachment(CameraLink link, Device owner, Func<FrameFormat, IFrameAnalysis> create) => (_link, _owner, _create) = (link, owner, create);

	/// <summary>The name of its view and overlay in the camera's state and stream: the id of the linking device (with a number when that device attaches several).</summary>
	public string Name { get; internal set; } = "";

	/// <summary>Frames of the camera this analysis did not get because its queue was full (it is slower than the camera), or that were left when a stop
	/// waited too long for it.</summary>
	public long Skipped => _skippedBefore + (Volatile.Read(ref _queue)?.Skipped ?? 0);

	/// <summary>How full its queue is, 0 to 1 (1: frames are being skipped).</summary>
	public double Backlog => Volatile.Read(ref _queue) is { } q ? (double)q.Queued / q.Limit : 0;

	/// <summary>The frame rate the analysis sees, measured over its frames (their numbers over their times, the camera's clock where there is one), in
	/// hertz; 0 until two seconds of frames have been seen.</summary>
	public double FrameRate => Volatile.Read(ref _measured);

	/// <summary>Why the times of the frames do not fit the frame rate set (it differs from the measured one by more than 1 %), or null.</summary>
	public string? RateProblem { get; private set; }

	/// <summary>The title of its view, or null when it is not a view (known once an instance was made).</summary>
	internal ViewInfo? ViewInfo { get; private set; }
	internal string? OverlayTitle { get; private set; }
	internal string DeviceId => _owner.Id;
	internal FrameQueue? Queue => Volatile.Read(ref _queue);

	/// <summary>Makes a new instance from the factory, between two frames (the old one gets <see cref="IFrameAnalysis.Complete"/> and is disposed).</summary>
	public void Renew() => _renew = true;

	internal void Begin()
	{
		_thread = new Thread(Loop) { IsBackground = true, Name = $"analysis {_owner.Id} of {_link.CameraId}" };
		_thread.Start();
	}

	// --- the camera's side ----------------------------------------------------------------------------------------------

	/// <summary>A run of the camera starts (or a new format, such as a new rate, within it): a new queue, and an instance for the format at the next frame.</summary>
	internal void RunStarted(FrameFormat format, int bufferFrames)
	{
		lock (_lock)
		{
			if (_disposed) return;
			if (_queue is null || _queue.IsDone || _queue.Limit != Math.Max(2, bufferFrames / 2) || _format is null || _format.Width != format.Width || _format.Height != format.Height)
			{
				if (_queue is { } old) { _skippedBefore += old.Skipped; old.Dispose(); }
				_queue = new FrameQueue(Name, Math.Max(2, bufferFrames / 2), WhenFull.SkipOldest, format.Width, format.Height);
			}
			_format = format;
			_formatVersion++;
			_ending?.TrySetResult(); // a stop that gave up waiting for the run before
			_ending = null;
			Monitor.PulseAll(_lock);
		}
	}

	/// <summary>The run ended (the acquisition has stopped: no frame comes any more). Completes when the analysis has had the frames that were queued
	/// (2 s at most), rendered the last picture and overlay, and was completed and disposed.</summary>
	internal Task RunEndedAsync()
	{
		lock (_lock)
		{
			if (_queue is null || _disposed) return Task.CompletedTask;
			_ending ??= new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
			_endingSince = Stopwatch.GetTimestamp();
			_queue.Complete();
			Monitor.PulseAll(_lock);
			return _ending.Task;
		}
	}

	void IFrameConsumer.Offer(Frame frame)
	{
		if (_fault is null) Volatile.Read(ref _queue)?.Offer(frame);
	}

	// --- the stream's side ----------------------------------------------------------------------------------------------

	/// <summary>The newest picture of the view (retained for the caller: <see cref="ViewPicture.Release"/>), and asks for a newer one.</summary>
	internal ViewPicture? Picture(long afterSequence)
	{
		lock (_lock)
		{
			if (_picture is null || _picture.Sequence <= afterSequence) _viewWanted = true;
			if (_picture is not { } picture || picture.Sequence <= afterSequence) return null;
			picture.Readers++;
			return picture;
		}
	}

	internal void Return(ViewPicture picture)
	{
		lock (_lock)
		{
			picture.Readers--;
			if (picture.Readers == 0 && !ReferenceEquals(picture, _picture) && _spare.Count < 3) _spare.Add(picture.Values);
		}
	}

	/// <summary>The newest overlay (for the meta of an image), and asks for the overlay to be kept up to date for the next second.</summary>
	internal OverlayResult? Overlay()
	{
		Volatile.Write(ref _overlayWantedUntil, Stopwatch.GetTimestamp() + Stopwatch.Frequency);
		return Volatile.Read(ref _overlay);
	}

	// --- the analysis thread --------------------------------------------------------------------------------------------

	private void Loop()
	{
		try
		{
			while (!_disposed)
			{
				FollowCamera();
				var queue = Volatile.Read(ref _queue);
				if (queue is null)
				{
					lock (_lock) if (!_disposed && _queue is null) Monitor.Wait(_lock, 100);
					continue;
				}
				if (_fault is not null) { queue.Clear(); if (queue.IsDone) FinishRun(queue, false); else Thread.Sleep(20); continue; }
				if (queue.TryTake(20, out var frame, out _))
				{
					try { Handle(frame); }
					catch (Exception e) { Fault(e); }
					finally { frame.Release(); }
					LimitDrain(queue);
				}
				else if (queue.IsDone) FinishRun(queue, true);
				else ServeIdle();
			}
		}
		finally
		{
			EndInstance(complete: false);
			lock (_lock)
			{
				_queue?.Dispose();
				_ending?.TrySetResult();
			}
		}
	}

	/// <summary>Looks the camera device up again (twice a second; ten times while it is not found, so that the first frames after it comes up are
	/// not missed): it may have restarted, as a new object.</summary>
	private void FollowCamera()
	{
		if (Stopwatch.GetElapsedTime(_lastResolve).TotalMilliseconds < (_camera is null ? 100 : 500)) return;
		_lastResolve = Stopwatch.GetTimestamp();
		var camera = _link.Resolve();
		if (ReferenceEquals(camera, _camera)) return;
		_camera?.RemoveAnalysis(this);
		var queue = Volatile.Read(ref _queue);
		if (queue is not null && !queue.IsDone) { queue.Complete(); queue.Clear(); }
		if (queue is not null) FinishRun(queue, false);
		_camera = camera;
		camera?.AddAnalysis(this);
	}

	/// <summary>A stop that waits for this analysis waits 2 s at most: what is left then is skipped (and said).</summary>
	private void LimitDrain(FrameQueue queue)
	{
		if (_ending is null || Stopwatch.GetElapsedTime(_endingSince).TotalMilliseconds < DrainMs || queue.IsDone) return;
		var left = queue.Queued;
		queue.Clear();
		if (left > 0)
		{
			lock (_lock) _skippedBefore += left;
			_owner.Log.LogWarning("The analysis of the camera {Camera} had {Frames} frames left when the camera stopped and did not finish them within {Seconds} s: they were skipped", _link.CameraId, left, DrainMs / 1000);
		}
	}

	private void Handle(Frame frame)
	{
		FrameFormat format;
		int version;
		lock (_lock) (format, version) = (_format!, _formatVersion);
		if (_instance is null || _instanceVersion != version || _renew)
		{
			EndInstance(complete: _instance is not null);
			_renew = false;
			_instance = _create(format);
			_instanceVersion = version;
			(_rateSequence, _rateTime, _rateWarned, _rateCheckedAt) = (frame.Sequence, frame.Timestamp, false, frame.Timestamp);
			Volatile.Write(ref _measured, 0);
			RateProblem = null;
			var (view, overlay) = (_instance is IFrameView v ? v.View : null, _instance is IFrameOverlay o ? o.OverlayTitle : null);
			if (view != ViewInfo || overlay != OverlayTitle)
			{
				(ViewInfo, OverlayTitle) = (view, overlay);
				_camera?.AnalysesChanged();
			}
		}
		_instance.Analyse(frame);
		(_lastSequence, _lastTimestamp, _lastCameraTime) = (frame.Sequence, frame.Timestamp, frame.CameraTime);
		MeasureRate(frame, format);
		ServeRequests();
	}

	/// <summary>The frames' numbers over their times, from the first frame of the instance; checked against the format's rate once two seconds are seen.</summary>
	private void MeasureRate(Frame frame, FrameFormat format)
	{
		var seconds = frame.Timestamp - _rateTime;
		if (seconds < 2 || frame.Timestamp - _rateCheckedAt < 1) return; // over two seconds at least, once a second
		_rateCheckedAt = frame.Timestamp;
		var measured = (frame.Sequence - _rateSequence) / seconds;
		Volatile.Write(ref _measured, measured);
		if (format.FrameRate is not { } set || set <= 0) return;
		if (Math.Abs(measured / set - 1) <= 0.01) { RateProblem = null; return; }
		var clock = frame.CameraTime ? "its own clock" : "the computer's clock (the camera gives no time stamps)";
		RateProblem = $"The camera {_link.CameraId} delivers {measured:0.###} frames per second (by {clock}), but it gives its frame rate as {set:0.###} Hz (the rate set, or the one it says it reaches running freely): times computed from that rate are wrong";
		if (_rateWarned) return;
		_rateWarned = true;
		_owner.Log.LogWarning("{Problem}", RateProblem);
	}

	/// <summary>A picture or an overlay that a client asked for, after the current frame.</summary>
	private void ServeRequests()
	{
		if (_instance is null) return;
		if (_viewWanted && _instance is IFrameView view) MakePicture(view);
		var now = Stopwatch.GetTimestamp();
		if (_instance is IFrameOverlay overlay && now < Volatile.Read(ref _overlayWantedUntil) && Stopwatch.GetElapsedTime(_overlayAt, now).TotalMilliseconds >= 10)
		{
			_overlayAt = now;
			MakeOverlay(overlay);
		}
	}

	private void ServeIdle()
	{
		try { ServeRequests(); }
		catch (Exception e) { Fault(e); }
	}

	private void MakePicture(IFrameView view)
	{
		_viewWanted = false;
		var format = Volatile.Read(ref _format)!;
		var size = format.Width * format.Height;
		float[] values;
		lock (_lock)
		{
			var i = _spare.FindIndex(a => a.Length == size);
			if (i >= 0) { values = _spare[i]; _spare.RemoveAt(i); }
			else values = new float[size];
		}
		if (!view.Render(values))
		{
			lock (_lock) if (_spare.Count < 3) _spare.Add(values);
			return;
		}
		var picture = new ViewPicture(this, values, format.Width, format.Height, _lastSequence, _lastTimestamp, _lastCameraTime, view.View);
		lock (_lock)
		{
			var old = _picture;
			_picture = picture;
			if (old is { Readers: 0 } && _spare.Count < 3) _spare.Add(old.Values);
		}
	}

	private void MakeOverlay(IFrameOverlay overlay)
	{
		var shapes = overlay.Overlay();
		Volatile.Write(ref _overlay, new OverlayResult(_lastSequence, [.. shapes.Select(s => (object?)s.ToMeta())]));
	}

	/// <summary>The run ended: the last picture and overlay, then <see cref="IFrameAnalysis.Complete"/> and the end of the instance.</summary>
	private void FinishRun(FrameQueue queue, bool complete)
	{
		if (complete && _instance is not null && _fault is null)
		{
			try
			{
				if (_instance is IFrameView view) MakePicture(view);
				if (_instance is IFrameOverlay overlay) MakeOverlay(overlay);
			}
			catch (Exception e) { Fault(e); }
		}
		EndInstance(complete: complete && _fault is null);
		lock (_lock)
		{
			if (ReferenceEquals(_queue, queue))
			{
				_skippedBefore += queue.Skipped;
				_queue = null;
			}
			queue.Dispose();
			_ending?.TrySetResult();
			_ending = null;
		}
	}

	private void EndInstance(bool complete)
	{
		var instance = _instance;
		_instance = null;
		if (instance is null) return;
		try
		{
			if (complete) instance.Complete();
		}
		catch (Exception e) { Fault(e); }
		finally
		{
			try { (instance as IDisposable)?.Dispose(); }
			catch (Exception e) { Fault(e); }
		}
	}

	private void Fault(Exception e)
	{
		if (_fault is not null) return;
		_fault = e;
		_owner.Fail(e);
	}

	public void Dispose()
	{
		lock (_lock)
		{
			if (_disposed) return;
			_disposed = true;
			_queue?.Complete();
			Monitor.PulseAll(_lock);
		}
		_link.Forget(this);
		_camera?.RemoveAnalysis(this);
		if (_thread is { } thread && thread != Thread.CurrentThread) thread.Join(TimeSpan.FromSeconds(3));
		lock (_lock) _queue?.Clear();
	}
}

/// <summary>A picture of a view, kept while a client renders it.</summary>
internal sealed class ViewPicture(Attachment owner, float[] values, int width, int height, long sequence, double timestamp, bool cameraTime, ViewInfo info)
{
	public float[] Values { get; } = values;
	public int Width { get; } = width;
	public int Height { get; } = height;
	public long Sequence { get; } = sequence;
	public double Timestamp { get; } = timestamp;
	public bool CameraTime { get; } = cameraTime;
	public ViewInfo Info { get; } = info;
	public int Readers { get; set; }
	public void Release() => owner.Return(this);
}

/// <summary>An overlay as sent: the frame it belongs to and its shapes.</summary>
internal sealed record OverlayResult(long Sequence, List<object?> Shapes);
