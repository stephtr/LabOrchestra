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
	private readonly Action<long, bool> _dropped;
	private readonly Func<double> _clock;

	internal FrameSink(int width, int height, int bitDepth, Func<Frame?> rent, Action<Frame, double?> publish, Action<long, bool> dropped, Func<double> clock)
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
		if (frame is null) _dropped(1, false);
		return frame;
	}

	/// <summary>Hands a filled frame to the pipeline (display, recording, processing); you must not use it afterwards. <paramref name="timestamp"/>: seconds
	/// since <see cref="Now"/> was zero, if the camera has a clock of its own; without it the time of this call is used.</summary>
	public void Publish(Frame frame, double? timestamp = null) => _publish(frame, timestamp);

	/// <summary>Publishes a frame that lives in memory of the camera's SDK, without a copy. <paramref name="release"/> is called when the pipeline has let go of it,
	/// so that the buffer can go back to the camera. Fill <c>pixels</c> as 16-bit values.</summary>
	public void PublishExternal(IntPtr pixels, int width, int height, Action release, double? timestamp = null)
		=> _publish(Frame.External(pixels, width, height, BitDepth, release), timestamp);

	/// <summary>The camera says that frames were lost on its side (its own frame counter jumped). Call it before publishing the next frame, so that its
	/// <see cref="Frame.Sequence"/> shows the gap.</summary>
	public void Lost(long frames)
	{
		if (frames > 0) _dropped(frames, true);
	}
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
[Profile("camera", 1)]
public abstract class CameraBase<TOptions, TState> : Device<TOptions, TState>, ILinkedCamera where TOptions : CameraOptions, new() where TState : CameraState, new()
{
	private readonly SemaphoreSlim _gate = new(1, 1);
	private readonly object _latestLock = new();
	private readonly Stopwatch _clock = new();
	private IFrameConsumer[] _consumers = [];
	private Frame? _latest;
	private long _sequence, _acquired, _dropped, _lostByCamera;
	private CancellationTokenSource? _acquisition;
	private Task? _acquiring;
	private FramePool? _pool;
	private volatile Exception? _acquisitionFault;
	private CameraInfo _info = null!;
	private long _tickAcquired;
	private FrameProcessor? _processor;
	private volatile float[]? _reference;
	// the newest frame that went into the reference, and when the reference was made (seconds of the acquisition's clock): its frames' sequence and timestamp
	private long _referenceSequence;
	private double _referenceTime;
	private ReferenceCollector? _collector;
	private FrameRecorder? _recorder;
	private readonly Stopwatch _recordClock = new();
	private double _recordShift;
	private long _tickAt;
	private double _frameRate;
	// analyses of other devices (CameraLink.Attach): their format while a run goes on (null between runs), and how often the camera was stopped
	private readonly object _analysesLock = new();
	private readonly List<Attachment> _analyses = [];
	private FrameFormat? _runFormat;
	private int _runBuffer;
	private long _stopCount;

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

	/// <summary>Sets the frame rate if <see cref="CameraInfo.CanSetFrameRate"/> says it can; returns what the camera made of it. 0: run freely (only called
	/// when <see cref="CameraInfo.CanRunFree"/>), return 0.</summary>
	protected virtual double ApplyFrameRate(double hertz) => throw new NotSupportedException("This camera's frame rate cannot be set");

	/// <summary>All settings of the camera that are offered generically (a GenICam feature tree, or the settings a vendor's SDK has).</summary>
	/// <summary>While the camera runs freely (no frame rate set): the rate it says it reaches with its present settings, in hertz, or null when it does
	/// not say. Analyses get it as <see cref="FrameFormat.FrameRate"/>, so a camera that tells its rate can be their time base while running freely; read
	/// again after a new exposure or feature.</summary>
	protected virtual double? ReachedFrameRate() => null;

	/// <summary>What the camera is set to now, read again after a feature was written (it may have changed the pixel format, the exposure or the frame
	/// rate): the bit depth, exposure, frame rate and whether it can be set are taken from it (sensor size and region steps are not). Null: nothing
	/// changes with a feature.</summary>
	protected virtual CameraInfo? ReadInfo() => null;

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
			s.RoiLimits = _info.Limits;
			s.Exposure = _info.Exposure;
			s.ExposureMin = _info.ExposureMin;
			s.ExposureMax = _info.ExposureMax;
			s.CanSetFrameRate = _info.CanSetFrameRate;
			s.CanRunFree = _info.CanSetFrameRate && _info.CanRunFree;
			s.FrameRateTarget = _info.FrameRate;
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
		var usage = Math.Round(_pool?.Usage ?? 0, 2);
		var peak = Math.Round(_pool?.TakePeak() ?? 0, 2);
		var dropped = Interlocked.Read(ref _dropped);
		var rateRounded = Math.Round(_frameRate, _frameRate < 100 ? 1 : 0);
		TickConsumers();
		if (_processor is { } processor) { var skipped = Math.Round(processor.SkippedShare, 3); Update(s => s.Processing.Skipped = skipped); }
		var stages = Stages().Select(q => new PipelineStage { Name = q.Name, Usage = Math.Round((double)q.Queued / q.Limit, 2), Peak = Math.Round((double)q.TakePeak() / q.Limit, 2), Limit = q.Limit, Skipped = q.Skipped }).ToList();
		ReportLosses(dropped, stages);
		var byCamera = Interlocked.Read(ref _lostByCamera);
		Update(s => (s.FrameRate, s.FramesAcquired, s.FramesDropped, s.FramesLostByCamera, s.BufferUsage, s.BufferPeak, s.Pipeline) = (rateRounded, acquired, dropped, byCamera, usage, peak, stages));
	}

	/// <summary>The stages that hold frames of the buffer in a queue of their own.</summary>
	private IEnumerable<FrameQueue> Stages()
	{
		if (_recorder is { } recorder) yield return recorder.Queue;
		if (_processor is { } processor) yield return processor.Queue;
		foreach (var analysis in Analyses()) if (analysis.Queue is { IsDone: false } queue) yield return queue;
	}

	// what the log was told about lost frames: the totals at the last message, and when it was
	private long _reportedDropped, _reportedByCamera;
	private long _reportedAt;
	private bool _lossReported; // in this run of the acquisition

	/// <summary>Says in the log that frames were lost, and why: at the first loss, then at most every 30 s while it goes on (with the number since the last message).</summary>
	private void ReportLosses(long dropped, List<PipelineStage> stages)
	{
		if (dropped == _reportedDropped) return;
		var first = !_lossReported;
		if (!first && Stopwatch.GetElapsedTime(_reportedAt).TotalSeconds < 30) return;
		_lossReported = true;
		var byCamera = Interlocked.Read(ref _lostByCamera);
		var (newCamera, newFull) = (byCamera - _reportedByCamera, dropped - _reportedDropped - (byCamera - _reportedByCamera));
		(_reportedDropped, _reportedByCamera, _reportedAt) = (dropped, byCamera, Stopwatch.GetTimestamp());
		var since = first ? "" : " since the last message";
		if (newFull > 0)
		{
			var holder = stages.Where(s => s.Peak >= 0.5).OrderByDescending(s => s.Peak * s.Limit).FirstOrDefault();
			var why = holder is null ? "the frames were held by the display or by a slow consumer" : $"the {holder.Name} held up to {Math.Round(holder.Peak * holder.Limit)} of them";
			Log.LogWarning("{Frames} frames were lost{Since}: the buffer of {Buffer} frames was full ({Why})", newFull, since, _pool?.Count ?? Options.BufferFrames, why);
		}
		if (newCamera > 0)
			Log.LogWarning("The camera reports {Frames} frames lost{Since} (its own frame counter jumped): the camera or its link could not keep up", newCamera, since);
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

	/// <summary>Frames that never reached the pipeline: the buffer was full, or the camera lost them. They take their numbers, so every consumer sees the gap.</summary>
	private void Lose(long frames, bool byCamera)
	{
		Interlocked.Add(ref _sequence, frames);
		Interlocked.Add(ref _dropped, frames);
		if (byCamera) Interlocked.Add(ref _lostByCamera, frames);
	}

	private void Dispatch(Frame frame, double? timestamp)
	{
		frame.BitDepth = _info.BitDepth;
		frame.Sequence = Interlocked.Increment(ref _sequence);
		frame.Timestamp = timestamp ?? Elapsed();
		frame.CameraTime = timestamp is not null;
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
	internal bool IsRunning => Read(s => s.IsRunning);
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
		(_reportedDropped, _reportedByCamera, _lossReported) = (Interlocked.Read(ref _dropped), Interlocked.Read(ref _lostByCamera), false); // a new run: its first loss is reported at once
		var roi = CurrentRoi;
		var pool = new FramePool(Math.Max(2, Options.BufferFrames), roi.Width, roi.Height);
		_pool = pool;
		_acquisitionFault = null;
		_clock.Restart();
		RebuildProcessor(roi);
		lock (_analysesLock)
		{
			(_runFormat, _runBuffer) = (RunFormat(roi), pool.Count);
			foreach (var analysis in _analyses) analysis.RunStarted(_runFormat, _runBuffer);
		}
		var sink = new FrameSink(roi.Width, roi.Height, _info.BitDepth, pool.Rent, Dispatch, Lose, Elapsed);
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
		Update(s => s.IsRunning = true);
		Log.LogInformation("Acquiring {Roi} at {Bits} bit with a buffer of {Frames} frames ({Megabytes:F0} MB)", roi, _info.BitDepth, pool.Count, pool.Count * pool.BytesPerFrame / 1048576.0);
	}

	private async Task StopAsync()
	{
		await _gate.WaitAsync();
		try
		{
			var was = _acquiring is not null;
			await StopLockedAsync();
			if (was) Interlocked.Increment(ref _stopCount); // a stop, not a restart for a new region: CameraLink.WaitStoppedAsync returns
		}
		finally { _gate.Release(); }
	}

	private async Task StopLockedAsync()
	{
		if (_acquiring is null) return;
		_acquisition!.Cancel();
		try { await _acquiring.WaitAsync(TimeSpan.FromSeconds(10)); }
		catch (TimeoutException) { Log.LogWarning("The acquisition did not stop within 10 s"); }
		await EndAnalysesAsync();
		_acquiring = null;
		_acquisition.Dispose();
		_acquisition = null;
		RemoveProcessor();
		_pool?.Dispose(); // frames that the display or a recording still holds are freed with their last release
		_pool = null;
		Update(s => (s.IsRunning, s.FrameRate) = (false, 0));
		_frameRate = 0;
	}

	// --- recording ------------------------------------------------------------------------------------------------------

	/// <summary>Whether recordings take this camera's frames (false: a camera that is only watched; its state is recorded either way).
	/// Applies from the next recording.</summary>
	[Action]
	public void SetRecordData(bool record)
	{
		if (_inRecording) throw new InvalidOperationException("Not while recording: it applies to whole recordings");
		Update(s => s.RecordData = record);
	}

	private volatile bool _inRecording; // also while a recording runs without this camera's frames

	private sealed record SavedSettings(bool RecordData);

	/// <summary>Kept across restarts: whether recordings take the frames. A driver that saves more calls this and adds to it.</summary>
	public override object? SaveSettings() => new SavedSettings(Read(s => s.RecordData));

	/// <inheritdoc />
	public override void LoadSettings(System.Text.Json.JsonElement saved)
	{
		if (saved.ValueKind == System.Text.Json.JsonValueKind.Object && saved.TryGetProperty("record_data", out var record) && record.ValueKind is System.Text.Json.JsonValueKind.True or System.Text.Json.JsonValueKind.False)
			Update(s => s.RecordData = record.GetBoolean());
	}

	/// <inheritdoc />
	public override async Task OnRecordingStartAsync(IRecordingSession session)
	{
		_inRecording = true;
		if (!Read(s => s.RecordData)) return;
		await _gate.WaitAsync();
		try
		{
			var roi = CurrentRoi;
			// room for the queue: what the acquisition buffer holds, less a few frames for the display and the processing
			var capacity = Math.Max(2, Options.BufferFrames - 8);
			var recorder = new FrameRecorder(session.CreateFile($"{Id}.npy"), () => session.CreateFile($"{Id}_t.npy"),
				roi.Width, roi.Height, capacity, frame => frame.Timestamp + _recordShift);
			_recordClock.Restart();
			_recordShift = _acquiring is null ? 0 : -Elapsed();
			_recordFailureLogged = false;
			_recordTickAt = Stopwatch.GetTimestamp();
			_recorder = recorder;
			AddConsumer(recorder);
			Update(s => (s.IsRecording, s.RecordingFrames, s.RecordingDropped, s.RecordingRate, s.RecordingFrameRate) = (true, 0, 0, 0, 0));
		}
		finally { _gate.Release(); }
	}

	/// <inheritdoc />
	public override async Task OnRecordingStopAsync(IRecordingSession session)
	{
		_inRecording = false;
		FrameRecorder? recorder;
		await _gate.WaitAsync();
		try { (recorder, _recorder) = (_recorder, null); }
		finally { _gate.Release(); }
		if (recorder is null) return;
		RemoveConsumer(recorder);
		var dropped = recorder.Dropped;
		await Task.Run(recorder.Dispose); // writes what is queued
		if (dropped > 0) Log.LogWarning("The recording lost {Frames} frames: the disk could not keep up", dropped);
		var frameRate = recorder.MeanFrameRate;
		Update(s => (s.IsRecording, s.RecordingFrames, s.RecordingDropped, s.RecordingRate, s.RecordingFrameRate) = (false, recorder.Written, dropped, 0, frameRate));
	}

	// --- processing and the reference -------------------------------------------------------------------------------------

	private static long MemoryLimit => GC.GetGCMemoryInfo().TotalAvailableMemoryBytes / 2;

	private void RemoveProcessor()
	{
		if (_processor is not { } old) return;
		_processor = null;
		RemoveConsumer(old);
		old.Dispose();
	}

	private void RebuildProcessor(Roi roi)
	{
		RemoveProcessor();
		var p = Read(s => (s.Processing.Mode, s.Processing.Frames, s.Processing.NormalizePower));
		if (p.Mode == "none") return;
		var needed = FrameProcessor.MemoryNeeded(p.Mode, p.Frames, roi.Width, roi.Height);
		if (needed > MemoryLimit)
		{
			Log.LogWarning("The processing stage needs {Needed:F0} MB at this size, more than the {Limit:F0} MB it may use: it is off", needed / 1048576.0, MemoryLimit / 1048576.0);
			Update(s => s.Processing.Mode = "none");
			return;
		}
		var processor = new FrameProcessor(p.Mode, p.Frames, p.NormalizePower, roi.Width, roi.Height, () => _reference);
		_processor = processor;
		AddConsumer(processor);
	}

	/// <summary>Sets what the processing stage makes of the frames besides the raw image: <c>none</c>, <c>average</c> of the newest <paramref name="frames"/>, <c>differential</c>
	/// (the newest <paramref name="frames"/> minus the <paramref name="frames"/> before, as in interferometric scattering microscopy) or <c>referenced</c> (the differential
	/// image divided by the reference image). With <paramref name="normalizePower"/> each frame is first scaled to the brightness of the first one. The window is the
	/// stage's own memory; a window that does not fit is refused.</summary>
	[Action]
	public async Task SetProcessing(string mode, int frames = 20, bool normalizePower = false)
	{
		if (mode is not ("none" or "average" or "differential" or "referenced")) throw new ArgumentException("The mode must be none, average, differential or referenced");
		if (frames is < 1 or > 32768) throw new ArgumentException("The number of frames must be between 1 and 32768");
		if (mode == "referenced" && _reference is null) throw new InvalidOperationException("There is no reference yet: take one first (take_reference)");
		await _gate.WaitAsync();
		try
		{
			var roi = CurrentRoi;
			var needed = mode == "none" ? 0 : FrameProcessor.MemoryNeeded(mode, frames, roi.Width, roi.Height);
			if (needed > MemoryLimit)
				throw new ArgumentException($"A window of {(mode is "differential" or "referenced" ? 2 * frames : frames)} frames of {roi.Width} x {roi.Height} pixels needs {needed / 1048576.0:F0} MB; at most {MemoryLimit / 1048576.0:F0} MB may be used. Use fewer frames or a smaller region.");
			Update(s => (s.Processing.Mode, s.Processing.Frames, s.Processing.NormalizePower, s.Processing.Skipped) = (mode, frames, normalizePower, 0));
			if (_acquiring is not null) RebuildProcessor(roi);
		}
		finally { _gate.Release(); }
	}

	/// <summary>Takes <paramref name="frames"/> frames and makes the reference image of them (median per pixel, outliers left out); the camera must be running.</summary>
	[Action]
	public async Task TakeReference(int frames = 100, CancellationToken cancel = default)
	{
		if (frames is < 3 or > 5000) throw new ArgumentException("The number of frames must be between 3 and 5000");
		ReferenceCollector collector;
		await _gate.WaitAsync(cancel);
		try
		{
			if (_acquiring is null) throw new InvalidOperationException("The camera is not running");
			if (_collector is not null) throw new InvalidOperationException("A reference is being taken already");
			var roi = CurrentRoi;
			var needed = (long)frames * roi.Width * roi.Height * 2;
			if (needed > MemoryLimit) throw new ArgumentException($"{frames} frames of {roi.Width} x {roi.Height} pixels need {needed / 1048576.0:F0} MB; at most {MemoryLimit / 1048576.0:F0} MB may be used. Use fewer frames or a smaller region.");
			collector = _collector = new ReferenceCollector(frames, roi.Width, roi.Height);
			AddConsumer(collector);
		}
		finally { _gate.Release(); }
		try
		{
			var rate = Math.Max(1, _frameRate);
			await collector.Done.WaitAsync(TimeSpan.FromSeconds(frames / rate * 2 + 10), cancel);
			var reference = await Task.Run(collector.Compute, cancel);
			// a frame of the reference view is numbered like the frames it was made of (a small number that a browser reads back exactly), so that it is
			// sent once and again only when there is a new reference
			_referenceTime = Elapsed();
			Interlocked.Exchange(ref _referenceSequence, NextSequence);
			_reference = reference;
			Update(s => s.HasReference = true);
		}
		catch (TimeoutException) { throw new TimeoutException("The camera did not deliver the frames of the reference in time"); }
		finally
		{
			RemoveConsumer(collector);
			_collector = null;
			collector.Dispose();
		}
	}

	/// <summary>Forgets the reference; the <c>referenced</c> mode then becomes <c>differential</c>.</summary>
	[Action]
	public async Task ClearReference()
	{
		_reference = null;
		Update(s => s.HasReference = false);
		if (Read(s => s.Processing.Mode) == "referenced")
			await SetProcessing("differential", Read(s => s.Processing.Frames), Read(s => s.Processing.NormalizePower));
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
		FollowRate(); // a camera that runs freely may run at another rate now
	}

	/// <summary>Sets the region of the sensor that is read out, in sensor pixels. A running acquisition is restarted (a few frames are lost); the camera may round to its steps.</summary>
	[Action]
	public async Task SetRoi(int x, int y, int width, int height)
	{
		var wanted = _info.Snap(x, y, width, height); // the smallest region the camera can take that holds the one asked for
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

	/// <summary>Sets the frame rate in hertz (cameras that can), or 0: run freely, as fast as the exposure and the readout allow (cameras that can, see
	/// <c>can_run_free</c>). <c>frame_rate_target</c> says what the camera made of it, <c>frame_rate</c> what it delivers (measured).</summary>
	[Action]
	public void SetFrameRate(double frameRate)
	{
		if (!_info.CanSetFrameRate) throw new NotSupportedException("This camera's frame rate cannot be set");
		if (!(frameRate >= 0) || double.IsInfinity(frameRate)) throw new ArgumentException("The frame rate must be positive, or 0 to run freely");
		if (frameRate == 0 && !_info.CanRunFree) throw new ArgumentException("This camera cannot run freely: it always runs at the frame rate set");
		var actual = ApplyFrameRate(frameRate);
		Update(s => s.FrameRateTarget = frameRate == 0 ? 0 : actual);
		lock (_analysesLock)
		{
			if (_runFormat is null) return;
			_runFormat = RunFormat(_runFormat.Region); // the analyses get a new instance for the new rate at their next frame
			foreach (var analysis in _analyses) analysis.RunStarted(_runFormat, _runBuffer);
		}
	}

	// --- analyses of other devices ------------------------------------------------------------------------------------------

	private FrameFormat RunFormat(Roi roi)
	{
		var rate = Read(s => s.FrameRateTarget);
		double? reached = null;
		if (rate <= 0)
			try { reached = ReachedFrameRate() is { } r and > 0 && double.IsFinite(r) ? r : null; }
			catch (Exception e) { Log.LogDebug("The rate the camera reaches could not be read: {Message}", e.Message); }
		return new FrameFormat(roi.Width, roi.Height, _info.BitDepth, rate > 0 ? rate : reached, roi.Clone());
	}

	/// <summary>After a feature was written: the state says what the camera is set to now (a new pixel format is a new bit depth, the frame rate may
	/// have been set or switched to free running through its features).</summary>
	private void FollowSettings()
	{
		CameraInfo? info;
		try { info = ReadInfo(); }
		catch (Exception e) { Log.LogWarning("The camera's settings could not be read again after a feature was written: {Message}", e.Message); return; }
		if (info is null) return;
		_info = info;
		Update(s =>
		{
			s.BitDepth = info.BitDepth;
			s.Exposure = info.Exposure;
			s.ExposureMin = info.ExposureMin;
			s.ExposureMax = info.ExposureMax;
			s.CanSetFrameRate = info.CanSetFrameRate;
			s.CanRunFree = info.CanSetFrameRate && info.CanRunFree;
			s.FrameRateTarget = info.FrameRate;
		});
	}

	/// <summary>After a setting that may change the rate (an exposure, a feature): the analyses get a new format when the rate differs by more than
	/// 0.1 % (a rate the camera reports may wobble in its last digits).</summary>
	private void FollowRate()
	{
		lock (_analysesLock)
		{
			if (_runFormat is null) return;
			var next = RunFormat(_runFormat.Region);
			var (before, now) = (_runFormat.FrameRate, next.FrameRate);
			if (before == now || (before is { } b && now is { } n && Math.Abs(n / b - 1) <= 0.001)) return;
			_runFormat = next;
			foreach (var analysis in _analyses) analysis.RunStarted(_runFormat, _runBuffer);
		}
	}

	private Attachment[] Analyses()
	{
		lock (_analysesLock) return [.. _analyses];
	}

	/// <summary>The acquisition has stopped: every analysis finishes the frames it has (2 s at most each), renders its last picture and overlay and is
	/// completed, before the stop returns.</summary>
	private async Task EndAnalysesAsync()
	{
		Task[] ends;
		lock (_analysesLock)
		{
			_runFormat = null;
			ends = [.. _analyses.Select(a => a.RunEndedAsync())];
		}
		if (ends.Length == 0) return;
		try { await Task.WhenAll(ends).WaitAsync(TimeSpan.FromSeconds(5)); }
		catch (TimeoutException) { Log.LogWarning("An analysis of another device did not finish its frames within 5 s of the stop"); }
	}

	bool ILinkedCamera.IsAcquiring => _acquiring is not null;
	long ILinkedCamera.StopCount => Interlocked.Read(ref _stopCount);
	long ILinkedCamera.LatestSequence => LatestSequence;
	Task ILinkedCamera.StartForLinkAsync() => StartAsync();

	void ILinkedCamera.AddAnalysis(Attachment attachment)
	{
		lock (_analysesLock)
		{
			if (_analyses.Contains(attachment)) return;
			var name = attachment.DeviceId;
			for (var n = 2; _analyses.Any(a => a.Name == name); n++) name = $"{attachment.DeviceId}_{n}";
			attachment.Name = name;
			_analyses.Add(attachment);
			if (_runFormat is not null) attachment.RunStarted(_runFormat, _runBuffer);
			AddConsumer(attachment);
		}
		PublishAnalyses();
	}

	void ILinkedCamera.RemoveAnalysis(Attachment attachment)
	{
		lock (_analysesLock)
		{
			if (!_analyses.Remove(attachment)) return;
			RemoveConsumer(attachment);
		}
		PublishAnalyses();
	}

	void ILinkedCamera.AnalysesChanged() => PublishAnalyses();

	private void PublishAnalyses()
	{
		var all = Analyses();
		var views = all.Where(a => a.ViewInfo is not null).Select(a => new CameraView { Name = a.Name, Title = a.ViewInfo!.Title, Unit = a.ViewInfo.Unit, Device = a.DeviceId }).ToList();
		var overlays = all.Where(a => a.OverlayTitle is not null).Select(a => new CameraOverlay { Name = a.Name, Title = a.OverlayTitle!, Device = a.DeviceId }).ToList();
		Update(s => (s.Views, s.Overlays) = (views, overlays));
	}

	private Attachment? AnalysisNamed(string name)
	{
		lock (_analysesLock) return _analyses.FirstOrDefault(a => a.Name == name);
	}

	/// <summary>The picture of an analysis's view (<see cref="IFrameView"/>): real values mapped to grey, levels symmetric around zero for a difference.</summary>
	private StreamFrame? RenderView(Attachment analysis, ImageRequest request, long after)
	{
		var picture = analysis.Picture(after);
		if (picture is null) return null;
		try
		{
			var values = picture.Values.AsSpan(0, picture.Width * picture.Height);
			var req = request;
			if (request.Levels is null && request.Depth != 16)
			{
				var (min, max) = ImageRenderer.RangeFloat(values, picture.Width, picture.Height, request);
				var (low, high) = AutoLevels(LevelKey(request), min, max, picture.Info.Symmetric, 1e-6);
				req = request.WithLevels(low, high);
			}
			var image = ImageRenderer.RenderFloat(values, picture.Width, picture.Height, req, picture.Info.Symmetric);
			Stamp(image.Meta, picture.Sequence, picture.Timestamp, picture.CameraTime);
			(image.Meta["title"], image.Meta["unit"], image.Meta["symmetric"]) = (picture.Info.Title, picture.Info.Unit, picture.Info.Symmetric);
			return new StreamFrame(picture.Sequence, image.Meta, image.Data);
		}
		finally { picture.Release(); }
	}

	/// <summary>The shapes of the overlays a client asked for, as the image stream's meta <c>overlays</c>.</summary>
	private void AddOverlays(StreamFrame frame, ImageRequest request)
	{
		if (request.Overlays.Count == 0) return;
		var list = new List<object?>();
		foreach (var name in request.Overlays)
		{
			if (AnalysisNamed(name) is not { OverlayTitle: not null } analysis || analysis.Overlay() is not { } overlay) continue;
			list.Add(new Dictionary<string, object?> { ["name"] = name, ["sequence"] = overlay.Sequence, ["shapes"] = overlay.Shapes });
		}
		frame.Meta["overlays"] = list;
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
		FollowSettings();
		FollowRate();
		return ReadFeature(name);
	}

	// --- one picture for scripts ----------------------------------------------------------------------------------------------

	/// <summary>The newest frame as the camera delivered it (its raw values, unsigned 16 bit), or a part of it: <paramref name="x"/>, <paramref name="y"/>,
	/// <paramref name="width"/> and <paramref name="height"/> in pixels of the frame (the region of interest starts at 0, 0; a width or height of 0 reaches
	/// to the edge). A Python script gets a numpy array of shape (height, width).</summary>
	[Action]
	public NdArray GetImage(int x = 0, int y = 0, int width = 0, int height = 0)
	{
		var frame = LatestFrame() ?? throw new InvalidOperationException("There is no frame yet: start the camera");
		try
		{
			if (x < 0 || y < 0 || x >= frame.Width || y >= frame.Height)
				throw new ArgumentException($"x and y must be inside the frame of {frame.Width} x {frame.Height} pixels");
			var w = width <= 0 ? frame.Width - x : width;
			var h = height <= 0 ? frame.Height - y : height;
			if (x + w > frame.Width || y + h > frame.Height)
				throw new ArgumentException($"The part {x}, {y}, {w} x {h} does not fit into the frame of {frame.Width} x {frame.Height} pixels");
			var bytes = (long)w * h * sizeof(ushort);
			if (bytes > NdArray.MaxBytes)
				throw new ArgumentException($"{w} x {h} pixels are {NdArray.Megabytes(bytes)}, more than one call can return ({NdArray.Megabytes(NdArray.MaxBytes)}): ask for a part (x, y, width, height), or record and read the frames from the recording");
			var data = new byte[bytes];
			unsafe
			{
				for (var row = 0; row < h; row++)
					new ReadOnlySpan<byte>(frame.Pointer + (long)(y + row) * frame.Width + x, w * sizeof(ushort)).CopyTo(data.AsSpan(row * w * sizeof(ushort)));
			}
			return new NdArray("<u2", [h, w], data);
		}
		finally { frame.Release(); }
	}

	// --- the image stream -----------------------------------------------------------------------------------------------------

	/// <summary>Automatic levels follow the picture with an exponential roll-off (about half a second), so that the picture does not flicker with every frame; the
	/// state is kept per view and region, because clients look at different parts. A difference is symmetric around zero.</summary>
	private readonly Dictionary<string, (double Low, double High, long At)> _levelState = new();
	private const double LevelSeconds = 0.5;

	private (double Low, double High) AutoLevels(string key, double min, double max, bool symmetric, double minimumSpan)
	{
		var now = Stopwatch.GetTimestamp();
		var (targetLow, targetHigh) = symmetric ? (-Math.Max(Math.Max(Math.Abs(min), Math.Abs(max)), minimumSpan), Math.Max(Math.Max(Math.Abs(min), Math.Abs(max)), minimumSpan)) : (min, Math.Max(max, min + minimumSpan));
		lock (_levelState)
		{
			foreach (var old in _levelState.Where(e => Stopwatch.GetElapsedTime(e.Value.At, now).TotalSeconds > 10).Select(e => e.Key).ToList()) _levelState.Remove(old);
			if (!_levelState.TryGetValue(key, out var s)) s = (targetLow, targetHigh, now);
			var weight = 1 - Math.Exp(-Stopwatch.GetElapsedTime(s.At, now).TotalSeconds / LevelSeconds);
			s = (s.Low + (targetLow - s.Low) * weight, s.High + (targetHigh - s.High) * weight, now);
			_levelState[key] = s;
			return (s.Low, s.High);
		}
	}

	private static string LevelKey(ImageRequest r) => $"{r.View}|{r.Region}";

	/// <summary>What every frame of the image stream says about its time (the meta is documented with the camera profile,
	/// python/src/laborchestra/profiles/standard.py, IMAGE_STREAM: change both). <paramref name="sequence"/>: the newest camera frame in the image.</summary>
	private void Stamp(Dictionary<string, object?> meta, long sequence, double timestamp, bool cameraClock)
	{
		meta["sequence"] = sequence;
		meta["timestamp"] = timestamp;
		meta["camera_clock"] = cameraClock;
		meta["frame_rate"] = _frameRate;
	}

	private StreamFrame? RenderProcessed(FrameProcessor processor, ImageRequest request, long after)
	{
		var (offset, scale) = processor.Units;
		return processor.WithOutput(after, (pointer, sequence, time) =>
		{
			var req = request;
			unsafe
			{
				if (request.Levels is null && request.Depth != 16)
				{
					var (min, max) = ImageRenderer.Range((ushort*)pointer, processor.Width, processor.Height, request, offset, scale);
					var (low, high) = AutoLevels(LevelKey(request), min, max, scale != 1, 1.0 / scale);
					req = request.WithLevels(low, high);
				}
				var image = ImageRenderer.Render((ushort*)pointer, processor.Width, processor.Height, 16, req, offset, scale);
				Stamp(image.Meta, sequence, time.Timestamp, time.CameraClock);
				image.Meta["frames"] = Read(st => st.Processing.Frames);
				return new StreamFrame(sequence, image.Meta, image.Data);
			}
		});
	}

	private StreamFrame? RenderReference(ImageRequest request, long after)
	{
		var reference = _reference;
		var sequence = Interlocked.Read(ref _referenceSequence);
		if (reference is null || sequence <= after) return null;
		var roi = CurrentRoi;
		if (reference.Length != roi.Width * roi.Height) return null;
		var pixels = new ushort[reference.Length];
		for (var i = 0; i < pixels.Length; i++) pixels[i] = (ushort)Math.Clamp((int)Math.Round(reference[i]), 0, 65535);
		unsafe
		{
			fixed (ushort* p = pixels)
			{
				var image = ImageRenderer.Render(p, roi.Width, roi.Height, _info.BitDepth, request);
				Stamp(image.Meta, sequence, _referenceTime, false);
				return new StreamFrame(sequence, image.Meta, image.Data);
			}
		}
	}

	private sealed class ImageSource(CameraBase<TOptions, TState> camera) : IStreamSource
	{
		public long LatestSequence => camera.LatestSequence;

		public StreamFrame? Render(StreamParameters parameters, long afterSequence)
		{
			var wanted = ImageRequest.From(parameters);
			var frame = RenderImage(wanted, afterSequence);
			if (frame is not null) camera.AddOverlays(frame, wanted);
			return frame;
		}

		private StreamFrame? RenderImage(ImageRequest wanted, long afterSequence)
		{
			if (wanted.View is not ("raw" or "reference" or "average" or "differential" or "referenced") && camera.AnalysisNamed(wanted.View) is { ViewInfo: not null } analysis)
				return camera.RenderView(analysis, wanted, afterSequence);
			if (wanted.View == "reference") return camera.RenderReference(wanted, afterSequence);
			if (wanted.View is "average" or "differential" or "referenced" && camera._processor is { } processor && processor.Mode == wanted.View)
				return camera.RenderProcessed(processor, wanted, afterSequence);
			var frame = camera.LatestFrame();
			if (frame is null) return null;
			try
			{
				if (frame.Sequence <= afterSequence) return null;
				var request = wanted.View == "raw" ? wanted : wanted.WithView("raw");
				RenderedImage image;
				unsafe
				{
					if (request.Levels is null && request.Depth != 16)
					{
						var (min, max) = ImageRenderer.Range(frame.Pointer, frame.Width, frame.Height, request);
						var (low, high) = camera.AutoLevels(LevelKey(request), min, max, false, 1);
						request = request.WithLevels(low, high);
					}
					image = ImageRenderer.Render(frame.Pointer, frame.Width, frame.Height, frame.BitDepth, request);
				}
				camera.Stamp(image.Meta, frame.Sequence, frame.Timestamp, frame.CameraTime);
				return new StreamFrame(frame.Sequence, image.Meta, image.Data);
			}
			finally { frame.Release(); }
		}
	}
}

/// <summary>A camera whose state is the profile's (<see cref="CameraState"/>); derive from <see cref="CameraBase{TOptions, TState}"/> with a
/// subclass of it to add fields of your own.</summary>
public abstract class CameraBase<TOptions> : CameraBase<TOptions, CameraState> where TOptions : CameraOptions, new();
