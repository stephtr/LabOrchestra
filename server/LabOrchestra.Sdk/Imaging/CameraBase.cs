using System.Diagnostics;
using System.Runtime.ExceptionServices;
using System.Text.Json;
using Microsoft.Extensions.Logging;

namespace LabOrchestra.Sdk.Imaging;

/// <summary>Where a driver puts the frames it reads from the camera. <see cref="Rent"/> and <see cref="Publish"/> never wait: a camera is read at the pace
/// it delivers, and what the consumers cannot take is dropped and counted.</summary>
public sealed class FrameSink
{
	private readonly Func<Frame?> _rent;
	private readonly Action<Frame, double?> _publish;
	private readonly Action<long> _dropped;
	private readonly Func<double> _clock;

	internal FrameSink(int width, int height, int bitDepth, Func<Frame?> rent, Action<Frame, double?> publish, Action<long> dropped, Func<double> clock)
		=> (Width, Height, BitDepth, _rent, _publish, _dropped, _clock) = (width, height, bitDepth, rent, publish, dropped, clock);

	/// <summary>The size of the frames of this acquisition (the region of interest that was set when it started).</summary>
	public int Width { get; }
	public int Height { get; }
	public int BitDepth { get; }

	/// <summary>Seconds since this acquisition started (the clock of the computer); for a driver that stamps frames itself.</summary>
	public double Now => _clock();

	/// <summary>An empty frame to fill, or null when the buffer is full: then the frame is lost and has been counted; read it out and throw it away,
	/// or skip it, as the camera's SDK allows.</summary>
	public Frame? Rent()
	{
		var frame = _rent();
		if (frame is null) _dropped(1);
		return frame;
	}

	/// <summary>Hands a filled frame to the pipeline (display, recording, processing); you must not use it afterwards. <paramref name="timestamp"/>: seconds
	/// since <see cref="Now"/> was zero, if the camera has a clock of its own; without it the time of this call is used.</summary>
	public void Publish(Frame frame, double? timestamp = null) => _publish(frame, timestamp);

	/// <summary>Publishes a frame that lives in memory of the camera's SDK, without a copy. <paramref name="release"/> is called when the pipeline has let go of it,
	/// so that the buffer can go back to the camera. Fill <c>pixels</c> as 16-bit values.</summary>
	public void PublishExternal(IntPtr pixels, int width, int height, Action release, double? timestamp = null)
		=> _publish(Frame.External(pixels, width, height, BitDepth, release), timestamp);

	/// <summary>The camera says that frames were lost on its side (its own frame counter jumped).</summary>
	public void Lost(long frames) => _dropped(frames);
}

/// <summary>Something that works on the frames of a camera (recording, processing). It gets every frame at the moment of publishing, on the driver's thread:
/// keep it short, <c>Retain</c> the frame if it is kept, and never wait.</summary>
internal interface IFrameConsumer
{
	void Offer(Frame frame);
}

/// <summary>
/// The part of a camera that does not depend on the hardware: a buffer of frames in native memory between the camera and everything that
/// works on its images (the pipeline), the image stream for displays (raw values mapped to 8 bits per client, binned to the size of its canvas), the state,
/// and the actions that every camera has. A driver opens the camera (<see cref="OpenAsync"/>) and delivers frames (<see cref="AcquireAsync"/>).
/// <code>
/// protected override async Task AcquireAsync(FrameSink sink, CancellationToken cancel)
/// {
///     while (!cancel.IsCancellationRequested)
///     {
///         var frame = sink.Rent();                 // null: the buffer is full, that frame is lost (counted)
///         if (frame is not null) { ReadInto(frame.Pixels); sink.Publish(frame); }
///     }
/// }
/// </code>
/// </summary>
public abstract class CameraBase<TOptions> : Device<TOptions, CameraState> where TOptions : CameraOptions, new()
{
	private readonly SemaphoreSlim _gate = new(1, 1);
	private readonly object _latestLock = new();
	private readonly Stopwatch _clock = new();
	private IFrameConsumer[] _consumers = [];
	private Frame? _latest;
	private long _sequence, _acquired, _dropped;
	private CancellationTokenSource? _acquisition;
	private Task? _acquiring;
	private FramePool? _pool;
	private volatile Exception? _acquisitionFault;
	private CameraInfo _info = null!;
	private long _tickAcquired;
	private FrameRecorder? _recorder;
	private readonly Stopwatch _recordClock = new();
	private double _recordShift;
	private long _tickAt;
	private double _frameRate;

	protected CameraBase() => Streams.Register("image", new ImageSource(this));

	// --- what a driver does ----------------------------------------------------------------------------------------

	/// <summary>Opens the camera and says what it is. Throw to say why that is not possible (a <see cref="ConnectionLostException"/> if it cannot be reached).</summary>
	protected abstract Task<CameraInfo> OpenAsync(CancellationToken cancel);

	/// <summary>Reads frames and hands them to <paramref name="sink"/> until <paramref name="cancel"/> is cancelled. The size of the frames is <see cref="FrameSink.Width"/>
	/// by <see cref="FrameSink.Height"/>. An exception ends the acquisition: the device is then restarted by the server (offline, if it is a lost connection).</summary>
	protected abstract Task AcquireAsync(FrameSink sink, CancellationToken cancel);

	/// <summary>Sets the exposure time (milliseconds, within the limits of <see cref="CameraInfo"/>, also while acquiring) and returns what the camera made of it.</summary>
	protected virtual double ApplyExposure(double milliseconds) => milliseconds;

	/// <summary>Sets the region that is read out (never while acquiring); returns what the camera made of it, which may differ (steps).</summary>
	protected virtual Roi ApplyRoi(Roi wanted) => wanted;

	/// <summary>Sets the frame rate if <see cref="CameraInfo.CanSetFrameRate"/> says it can; returns what the camera made of it.</summary>
	protected virtual double ApplyFrameRate(double hertz) => throw new NotSupportedException("This camera's frame rate cannot be set");

	/// <summary>All settings of the camera that are offered generically (a GenICam feature tree, or the settings a vendor's SDK has).</summary>
	protected virtual IReadOnlyList<FeatureInfo> ReadFeatures() => [];

	protected virtual FeatureInfo ReadFeature(string name) =>
		ReadFeatures().FirstOrDefault(f => f.Name == name) ?? throw new ArgumentException($"The camera has no feature '{name}'");

	protected virtual void WriteFeature(string name, JsonElement value) => throw new NotSupportedException("This camera's features cannot be set");

	protected virtual Task CloseHardwareAsync() => Task.CompletedTask;

	/// <summary>The size of the frames at the moment (the readout region).</summary>
	protected Roi CurrentRoi => Read(s => s.Roi.Clone());

	// --- lifecycle ---------------------------------------------------------------------------------------------------

	public override async Task ConnectAsync(CancellationToken cancel)
	{
		_info = await OpenAsync(cancel);
		Update(s =>
		{
			s.SensorWidth = _info.SensorWidth;
			s.SensorHeight = _info.SensorHeight;
			s.BitDepth = _info.BitDepth;
			s.Roi = new Roi { X = 0, Y = 0, Width = _info.SensorWidth, Height = _info.SensorHeight };
			s.Exposure = _info.Exposure;
			s.ExposureMin = _info.ExposureMin;
			s.ExposureMax = _info.ExposureMax;
			s.CanSetFrameRate = _info.CanSetFrameRate;
		});
	}

	public override async Task RunAsync(CancellationToken cancel)
	{
		try
		{
			if (Options.AutoStart) await StartAsync();
			_tickAt = Stopwatch.GetTimestamp();
			while (!cancel.IsCancellationRequested)
			{
				await Task.Delay(250, cancel);
				if (_acquisitionFault is { } fault) ExceptionDispatchInfo.Throw(fault); // the camera failed: the server restarts the device
				Tick();
			}
		}
		catch (OperationCanceledException) { }
	}

	public override async Task CloseAsync()
	{
		await StopAsync();
		Frame? last;
		lock (_latestLock) (last, _latest) = (_latest, null);
		last?.Release();
		await CloseHardwareAsync();
	}

	/// <summary>Counters into the state (a few times a second, not with every frame).</summary>
	private void Tick()
	{
		var now = Stopwatch.GetTimestamp();
		var acquired = Interlocked.Read(ref _acquired);
		var seconds = Stopwatch.GetElapsedTime(_tickAt, now).TotalSeconds;
		if (seconds > 0)
		{
			var rate = (acquired - _tickAcquired) / seconds;
			_frameRate = _frameRate == 0 || rate == 0 ? rate : 0.5 * _frameRate + 0.5 * rate;
		}
		(_tickAt, _tickAcquired) = (now, acquired);
		var usage = _pool?.Usage ?? 0;
		var dropped = Interlocked.Read(ref _dropped);
		var rateRounded = Math.Round(_frameRate, _frameRate < 100 ? 1 : 0);
		var usageRounded = Math.Round(usage, 2);
		TickConsumers();
		Update(s => (s.FrameRate, s.FramesAcquired, s.FramesDropped, s.BufferUsage) = (rateRounded, acquired, dropped, usageRounded));
	}

	/// <summary>Where consumers (recording, processing) put their own counters into the state, once per tick.</summary>
	private protected virtual void TickConsumers()
	{
		if (_recorder is not { } recorder) return;
		var seconds = Stopwatch.GetElapsedTime(_recordTickAt).TotalSeconds;
		_recordTickAt = Stopwatch.GetTimestamp();
		var rate = seconds > 0 ? Math.Round(recorder.TakeBytes() / seconds / 1e6, 1) : 0;
		var (written, dropped) = (recorder.Written, recorder.Dropped);
		if (recorder.Error is { } error && !_recordFailureLogged)
		{
			_recordFailureLogged = true;
			Log.LogError(error, "The recording of the frames stopped: {Message}", error.Message);
		}
		Update(s => (s.RecordingFrames, s.RecordingDropped, s.RecordingRate) = (written, dropped, rate));
	}
	private long _recordTickAt = Stopwatch.GetTimestamp();
	private bool _recordFailureLogged;

	// --- the pipeline ------------------------------------------------------------------------------------------------

	private double Elapsed() => _clock.Elapsed.TotalSeconds;

	private void Dispatch(Frame frame, double? timestamp)
	{
		frame.BitDepth = _info.BitDepth;
		frame.Sequence = Interlocked.Increment(ref _sequence);
		frame.Timestamp = timestamp ?? Elapsed();
		Interlocked.Increment(ref _acquired);
		frame.Retain();
		Frame? old;
		lock (_latestLock) (old, _latest) = (_latest, frame);
		old?.Release();
		foreach (var consumer in Volatile.Read(ref _consumers)) consumer.Offer(frame);
		frame.Release(); // the driver's own reference
	}

	internal void AddConsumer(IFrameConsumer consumer)
	{
		lock (_latestLock) _consumers = [.. _consumers, consumer];
	}

	internal void RemoveConsumer(IFrameConsumer consumer)
	{
		lock (_latestLock) _consumers = _consumers.Where(c => c != consumer).ToArray();
	}

	/// <summary>The newest frame, retained for the caller (who releases it), or null.</summary>
	internal Frame? LatestFrame()
	{
		lock (_latestLock)
		{
			_latest?.Retain();
			return _latest;
		}
	}

	internal long LatestSequence
	{
		get { lock (_latestLock) return _latest?.Sequence ?? 0; }
	}

	internal double FrameRateNow => _frameRate;
	internal bool IsRunning => Read(s => s.Running);
	/// <summary>What the driver said about the camera when it opened it.</summary>
	protected CameraInfo Info => _info;
	internal long NextSequence => Interlocked.Read(ref _sequence);

	// --- start and stop ------------------------------------------------------------------------------------------------

	[Action]
	public async Task Start() => await StartAsync();

	[Action]
	public async Task Stop() => await StopAsync();

	private async Task StartAsync()
	{
		await _gate.WaitAsync();
		try
		{
			if (_acquiring is not null) return;
			StartLocked();
		}
		finally { _gate.Release(); }
	}

	private void StartLocked()
	{
		if (_recorder is not null) _recordShift = _recordClock.Elapsed.TotalSeconds; // the clock of the frames starts again at 0
		var roi = CurrentRoi;
		var pool = new FramePool(Math.Max(2, Options.BufferFrames), roi.Width, roi.Height);
		_pool = pool;
		_acquisitionFault = null;
		_clock.Restart();
		var sink = new FrameSink(roi.Width, roi.Height, _info.BitDepth, pool.Rent, Dispatch, n => Interlocked.Add(ref _dropped, n), Elapsed);
		var cancel = _acquisition = new CancellationTokenSource();
		_acquiring = Task.Run(async () =>
		{
			try { await AcquireAsync(sink, cancel.Token); }
			catch (OperationCanceledException) when (cancel.IsCancellationRequested) { }
			catch (Exception e)
			{
				Log.LogError(e, "The acquisition failed: {Message}", e.Message);
				_acquisitionFault = e;
			}
		});
		Update(s => s.Running = true);
		Log.LogInformation("Acquiring {Roi} at {Bits} bit with a buffer of {Frames} frames ({Megabytes:F0} MB)", roi, _info.BitDepth, pool.Count, pool.Count * pool.BytesPerFrame / 1048576.0);
	}

	private async Task StopAsync()
	{
		await _gate.WaitAsync();
		try { await StopLockedAsync(); }
		finally { _gate.Release(); }
	}

	private async Task StopLockedAsync()
	{
		if (_acquiring is null) return;
		_acquisition!.Cancel();
		try { await _acquiring.WaitAsync(TimeSpan.FromSeconds(10)); }
		catch (TimeoutException) { Log.LogWarning("The acquisition did not stop within 10 s"); }
		_acquiring = null;
		_acquisition.Dispose();
		_acquisition = null;
		_pool?.Dispose(); // frames that the display or a recording still holds are freed with their last release
		_pool = null;
		Update(s => (s.Running, s.FrameRate) = (false, 0));
		_frameRate = 0;
	}

	// --- recording ------------------------------------------------------------------------------------------------------

	/// <inheritdoc />
	public override async Task OnRecordingStartAsync(IRecordingSession session)
	{
		await _gate.WaitAsync();
		try
		{
			var roi = CurrentRoi;
			// room for the queue: what the acquisition buffer holds, less a few frames for the display and the processing
			var capacity = Math.Max(2, Options.BufferFrames - 8);
			var recorder = new FrameRecorder(session.CreateFile($"{Id}.npy"), session.CreateFile($"{Id}_t.npy"), session.CreateFile($"{Id}_sum.npy"),
				roi.Width, roi.Height, capacity, frame => frame.Timestamp + _recordShift);
			_recordClock.Restart();
			_recordShift = _acquiring is null ? 0 : -Elapsed();
			_recordFailureLogged = false;
			_recordTickAt = Stopwatch.GetTimestamp();
			_recorder = recorder;
			AddConsumer(recorder);
			Update(s => (s.Recording, s.RecordingFrames, s.RecordingDropped, s.RecordingRate) = (true, 0, 0, 0));
		}
		finally { _gate.Release(); }
	}

	/// <inheritdoc />
	public override async Task OnRecordingStopAsync(IRecordingSession session)
	{
		FrameRecorder? recorder;
		await _gate.WaitAsync();
		try { (recorder, _recorder) = (_recorder, null); }
		finally { _gate.Release(); }
		if (recorder is null) return;
		RemoveConsumer(recorder);
		var dropped = recorder.Dropped;
		await Task.Run(recorder.Dispose); // writes what is queued
		if (dropped > 0) Log.LogWarning("The recording lost {Frames} frames: the disk could not keep up", dropped);
		Update(s => (s.Recording, s.RecordingFrames, s.RecordingDropped, s.RecordingRate) = (false, recorder.Written, dropped, 0));
	}

	// --- settings ---------------------------------------------------------------------------------------------------------

	/// <summary>Sets the exposure time in milliseconds (also while acquiring); what the camera made of it is the new value.</summary>
	[Action]
	public void SetExposure(double exposure)
	{
		if (!(exposure >= _info.ExposureMin && exposure <= _info.ExposureMax))
			throw new ArgumentException($"The exposure must be between {_info.ExposureMin} and {_info.ExposureMax} ms");
		var actual = ApplyExposure(exposure);
		Update(s => s.Exposure = actual);
	}

	/// <summary>Sets the region of the sensor that is read out, in sensor pixels. A running acquisition is restarted (a few frames are lost); the camera may round to its steps.</summary>
	[Action]
	public async Task SetRoi(int x, int y, int width, int height)
	{
		var step = Math.Max(1, _info.RoiStep);
		var w = Math.Clamp(width / step * step, Math.Max(step, _info.RoiMinWidth), _info.SensorWidth);
		var h = Math.Clamp(height / step * step, Math.Max(step, _info.RoiMinHeight), _info.SensorHeight);
		var wanted = new Roi
		{
			X = Math.Clamp(x / step * step, 0, _info.SensorWidth - w),
			Y = Math.Clamp(y / step * step, 0, _info.SensorHeight - h),
			Width = w, Height = h,
		};
		if (_recorder is not null) throw new InvalidOperationException("The region cannot be changed while a recording is running: its frames must all have the same size");
		await _gate.WaitAsync();
		try
		{
			var wasRunning = _acquiring is not null;
			await StopLockedAsync();
			var actual = ApplyRoi(wanted);
			Update(s => s.Roi = actual);
			if (wasRunning) StartLocked();
		}
		finally { _gate.Release(); }
	}

	/// <summary>Sets the frame rate (hertz), for cameras that can; what the camera made of it is the measured rate after a moment.</summary>
	[Action]
	public void SetFrameRate(double frameRate)
	{
		if (!_info.CanSetFrameRate) throw new NotSupportedException("This camera's frame rate cannot be set");
		if (!(frameRate > 0)) throw new ArgumentException("The frame rate must be positive");
		ApplyFrameRate(frameRate);
	}

	// --- all features -------------------------------------------------------------------------------------------------------

	/// <summary>Every setting of the camera with its type, limits and current value (a GenICam feature tree, or what the vendor's SDK has).</summary>
	[Action]
	public IReadOnlyList<FeatureInfo> ListFeatures() => ReadFeatures();

	[Action]
	public FeatureInfo GetFeature(string name) => ReadFeature(name);

	/// <summary>Sets a feature by its name and returns it as the camera has it afterwards (other features may have changed with it: read the list again for those).</summary>
	[Action]
	public FeatureInfo SetFeature(string name, JsonElement value)
	{
		WriteFeature(name, value);
		return ReadFeature(name);
	}

	// --- the image stream -----------------------------------------------------------------------------------------------------

	private sealed class ImageSource(CameraBase<TOptions> camera) : IStreamSource
	{
		public long LatestSequence => camera.LatestSequence;

		public StreamFrame? Render(IReadOnlyDictionary<string, object?> parameters, long afterSequence)
		{
			var frame = camera.LatestFrame();
			if (frame is null) return null;
			try
			{
				if (frame.Sequence <= afterSequence) return null;
				var request = ImageRequest.From(parameters);
				RenderedImage image;
				unsafe { image = ImageRenderer.Render(frame.Pointer, frame.Width, frame.Height, frame.BitDepth, request); }
				image.Meta["sequence"] = frame.Sequence;
				image.Meta["timestamp"] = frame.Timestamp;
				image.Meta["fps"] = camera.FrameRateNow;
				image.Meta["running"] = camera.IsRunning;
				return new StreamFrame(frame.Sequence, image.Meta, image.Data);
			}
			finally { frame.Release(); }
		}
	}
}
