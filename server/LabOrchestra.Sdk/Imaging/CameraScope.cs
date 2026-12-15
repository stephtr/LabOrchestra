using System.Diagnostics;
using System.Runtime.InteropServices;
using LabOrchestra.Sdk.Oscilloscopes;
using Microsoft.Extensions.Logging;

namespace LabOrchestra.Sdk.Imaging;

/// <summary>The options of a <see cref="CameraScopeBase{TOptions, TState}"/>. Give the channels their labels in the constructor of a derived class
/// (<c>ChannelNames = ["x", "y"]</c>), so that they are named before devices.json says anything.</summary>
public class CameraScopeOptions : OscilloscopeOptions
{
	public CameraScopeOptions() => AutoStart = false; // started on its own it would start the camera: a camera on for alignment must not fill its files

	/// <summary>The camera whose frames are measured (its device id).</summary>
	[DeviceRef(Profiles.Camera)]
	public string Camera { get; set; } = "";

	/// <summary>The acquisition stops when the camera loses more than this share of its frames within a second (0.01: one in a hundred); fewer are
	/// gaps (NaN in the recording) that keep the time axis right.</summary>
	public double MaxLost { get; set; } = 0.01;

	/// <summary>The labels of the channels (the option <c>channel_names</c>; devices.json may give its own).</summary>
	public List<string> ChannelNames { get; set; } = [];
}

/// <summary>The state of a <see cref="CameraScopeBase{TOptions, TState}"/>: an oscilloscope's, with what its frames were.</summary>
public class CameraScopeState : OscilloscopeState
{
	/// <summary>Opens on the time trace: what a camera scope measures is read over time first. Spectra of 2048 samples: at a camera's few hundred
	/// frames a second the oscilloscope's 8192 take 20 s and more to fill before the first spectrum.</summary>
	public CameraScopeState() => (DisplayMode, FftLength) = ("time", 2048);

	/// <summary>Frames of the camera that never reached the measurement since the start (lost by the camera, or skipped): NaN in the recording.</summary>
	public long FramesMissed { get; set; }
}

/// <summary>What a camera scope measures on every frame (see <see cref="CameraScopeBase{TOptions, TState}.CreateSignal"/>). It runs on a thread of
/// its own, one frame after the other; an exception fails the device. It may also draw over the camera's picture: give it an
/// <see cref="OverlayTitle"/>. Dispose it if it is <see cref="IDisposable"/>.</summary>
public interface IFrameSignal
{
	/// <summary>Writes one value per channel for the frame (in the channels' order; NaN: no value for this frame, such as nothing found). The frame is
	/// valid during the call only.</summary>
	void Measure(Frame frame, Span<float> values);

	/// <summary>Not null: the signal draws over the camera's picture (its <see cref="Overlay"/>), offered under this title.</summary>
	string? OverlayTitle => null;

	/// <summary>The shapes for the frame measured last, in pixels of the frame (as <see cref="IFrameOverlay.Overlay"/>).</summary>
	IReadOnlyList<Shape> Overlay() => [];
}

/// <summary>
/// An oscilloscope whose samples are values measured on the frames of a camera of this server, one sample per frame: a particle's position, a
/// brightness. The frame rate is the sample rate, so it must be known: a fixed rate set on the camera, or the rate a free-running camera says it
/// reaches. Its spectra, display and recordings are an oscilloscope's.
/// <list type="bullet">
/// <item>Starting it starts the camera if it is stopped; stopping it leaves the camera running; the camera stopping stops it.</item>
/// <item>A frame that did not reach it (the camera lost it, or the measurement was too slow) is a NaN in the recording, so that every sample stays at
/// its time: the spectrum and the display hold the value before.</item>
/// <item>It stops by itself (a warning in its log, no error) when the measurement falls behind the camera (frames are skipped), when the camera loses
/// more than <see cref="CameraScopeOptions.MaxLost"/> of its frames within a second, or when the frames do not come at the rate the camera says
/// (more than 1 % apart): its times would be wrong.</item>
/// <item>A new frame rate during a run is a new sample rate (the spectra start again); during a recording it stops instead, since a recording has one
/// sample rate.</item>
/// </list>
/// A driver says the units of its channels (<see cref="ChannelUnits"/>), where their axes are (<see cref="Scale"/>) and what it measures
/// (<see cref="CreateSignal"/>).
/// </summary>
public abstract class CameraScopeBase<TOptions, TState> : OscilloscopeBase<TOptions, TState>
	where TOptions : CameraScopeOptions, new() where TState : CameraScopeState, new()
{
	private CameraLink? _link;
	private FrameFormat? _scaledFor;

	/// <summary>The unit of each channel's values (<c>px</c>, <c>counts</c>; <c>1</c> for a plain number); their number is the number of channels.</summary>
	protected abstract IReadOnlyList<string> ChannelUnits { get; }

	/// <summary>Where the axis of a channel is for frames of this format: its middle and how far it reaches, in the channel's unit (a position: the
	/// middle of the region and half its size). Asked when the region or the bit depth of the frames is new.</summary>
	protected virtual (double Offset, double Range) Scale(int channel, FrameFormat format) => (0, 1);

	/// <summary>What is measured on frames of this format: made at the first frame of every run of the camera and after a new region or rate, on the
	/// thread that measures.</summary>
	protected abstract IFrameSignal CreateSignal(FrameFormat format);

	protected sealed override int InitialChannelCount => ChannelUnits.Count;

	protected override bool SamplesMayBeMissing => true;

	protected override string? SampleRateRefused => $"The sample rate is the frame rate of the camera {Options.Camera}: set it there";

	protected override Task OpenHardwareAsync(CancellationToken cancel)
	{
		_link = LinkCamera(Options.Camera);
		// axes from a thousandth to two million of a unit, as 1, 2, 5 steps
		SetRanges(Enumerable.Range(0, 10).SelectMany(d => new[] { 1, 2, 5 }.Select(m => m * (long)Math.Pow(10, d))).Where(r => r <= int.MaxValue).Select(r => (int)r));
		var units = ChannelUnits;
		Update(s =>
		{
			for (var c = 0; c < s.Channels.Count; c++) (s.Channels[c].IsActive, s.Channels[c].Unit, s.Channels[c].Coupling) = (true, units[c], "DC");
		});
		WarmUp();
		return Task.CompletedTask;
	}

	/// <summary>Measures a blank frame once, while the device connects: the libraries the measurement uses are loaded and its code is compiled
	/// before the camera's first frame (OpenCV's first call took long enough to skip 40 to 70 frames at 200 per second). What it measures is thrown
	/// away; a measurement that fails on a blank frame is not an error.</summary>
	private unsafe void WarmUp()
	{
		const int size = 64;
		var pixels = (ushort*)NativeMemory.AllocZeroed(size * size * sizeof(ushort));
		try
		{
			var frame = new Frame(null, pixels, size, size);
			var signal = CreateSignal(new FrameFormat(size, size, 16, null, new Roi { Width = size, Height = size }));
			try { signal.Measure(frame, new float[ChannelCount]); }
			finally { (signal as IDisposable)?.Dispose(); }
		}
		catch (Exception e) { Log.LogDebug("Measuring a blank frame to load the measurement's code failed: {Message}", e.Message); }
		finally { NativeMemory.Free(pixels); }
	}

	/// <summary>Coupling has no meaning here (the values are measured, not an input's voltage).</summary>
	protected override void ApplyChannel(int channel) => Update(s => s.Channels[channel].Coupling = "DC");

	protected sealed override async Task AcquireAsync(AcquisitionSink sink, CancellationToken cancel)
	{
		var link = _link ?? throw new InvalidOperationException("Not connected");
		await link.StartAsync(cancel);
		var run = new Run(this, sink);
		using var attachment = link.Attach(run.Create);
		run.Attachment = attachment;
		var stopped = link.WaitStoppedAsync(cancel);
		var watch = Stopwatch.StartNew();
		long skippedBefore = 0, lostBefore = 0, framesBefore = 0;
		while (true)
		{
			var done = await Task.WhenAny(stopped, run.Refused.Task, run.Ended.Task, Task.Delay(250, cancel));
			cancel.ThrowIfCancellationRequested();
			if (done == run.Refused.Task) throw new InvalidOperationException(await run.Refused.Task); // before it began: Start says why
			if (done == run.Ended.Task) { Stopped(await run.Ended.Task); return; }
			if (done == stopped)
			{
				await stopped;
				Stopped($"The camera {link.CameraId} stopped");
				return;
			}
			if (!run.Began) continue;
			// frames missing: lost by the camera, or skipped for the measurement when it fell behind (both are gaps in the frames' numbers, NaN in
			// the samples). A few are gaps (a pause of the computer), more within a second stop it; the first second of a run is left out (cameras often
			// lose some while they start, and the first frames run before the code is optimised)
			if (watch.Elapsed.TotalSeconds >= 1)
			{
				var (frames, lost, skipped) = (Interlocked.Read(ref run.Frames), Interlocked.Read(ref run.Lost), attachment.Skipped);
				var (newFrames, newLost, newSkipped) = (frames - framesBefore, lost - lostBefore, skipped - skippedBefore);
				(framesBefore, lostBefore, skippedBefore) = (frames, lost, skipped);
				var since = run.Settled;
				watch.Restart();
				if (since && newLost > 0 && newLost > Options.MaxLost * (newFrames + newLost))
				{
					var byCamera = Math.Max(0, newLost - newSkipped);
					Stopped(newSkipped >= byCamera
						? $"The measurement does not keep up with the camera {link.CameraId}: {newLost} of {newFrames + newLost} frames within a second were missing, {newSkipped} of them skipped because it takes longer per frame than the camera needs to take one (more than {Options.MaxLost:0.###} of them may not be missing, max_lost)"
						: $"The camera {link.CameraId} lost {newLost} of {newFrames + newLost} frames within a second, more than {Options.MaxLost:0.###} of them (max_lost): the measurement's samples would have holes");
					return;
				}
			}
			if (attachment.RateProblem is { } problem)
			{
				Stopped($"{problem}: the samples would be placed at wrong times");
				return;
			}
		}
	}

	private void Stopped(string reason) => StoppedBecause(reason);

	/// <summary>One start of the acquisition: makes the signal for each format the camera's frames come in, and turns its values into samples.</summary>
	private sealed class Run(CameraScopeBase<TOptions, TState> scope, AcquisitionSink sink)
	{
		public readonly TaskCompletionSource<string> Refused = new(TaskCreationOptions.RunContinuationsAsynchronously);
		public readonly TaskCompletionSource<string> Ended = new(TaskCreationOptions.RunContinuationsAsynchronously);
		public Attachment? Attachment;
		public long Frames, Lost;
		public volatile bool Began;
		private double _rate;
		private long _beganAt;

		/// <summary>Whether the run has gone a second since it began (losses while a camera starts do not count).</summary>
		public bool Settled => Began && Stopwatch.GetElapsedTime(_beganAt).TotalSeconds >= 1;

		/// <summary>On the analysis thread, at the first frame of a format.</summary>
		public IFrameAnalysis Create(FrameFormat format)
		{
			if (format.FrameRate is not { } rate)
			{
				var why = $"The camera {scope.Options.Camera} runs freely and does not say at what rate: set a fixed frame rate on it, which is the sample rate of the measurement";
				if (Began) Ended.TrySetResult(why); else Refused.TrySetResult(why);
				return Idle.Instance;
			}
			if (Began && Math.Abs(rate / _rate - 1) > 1e-9)
			{
				if (scope.RecordsData)
				{
					Ended.TrySetResult($"The camera's frame rate changed from {_rate:0.###} to {rate:0.###} Hz during a recording, which has one sample rate");
					return Idle.Instance;
				}
				scope.Log.LogInformation("The camera's frame rate is now {Rate} Hz: the sample rate follows, the spectra start again", rate);
			}
			if (scope._scaledFor is not { } before || (before.Region.X, before.Region.Y, before.Region.Width, before.Region.Height) != (format.Region.X, format.Region.Y, format.Region.Width, format.Region.Height) || before.BitDepth != format.BitDepth)
			{
				for (var c = 0; c < scope.ChannelCount; c++)
				{
					var (offset, range) = scope.Scale(c, format);
					scope.SetScale(c, offset, range);
				}
				scope._scaledFor = format;
			}
			if (!Began || rate != _rate) sink.Begin(1 / rate);
			_rate = rate;
			if (!Began) _beganAt = Stopwatch.GetTimestamp();
			Began = true;
			var signal = scope.CreateSignal(format);
			return signal.OverlayTitle is null ? new Measurement(this, signal, scope.ChannelCount) : new OverlaidMeasurement(this, signal, scope.ChannelCount);
		}

		/// <summary>Values of frames, gathered into blocks for the sink: 64 frames, or what came in 50 ms of frame time.</summary>
		private class Measurement(Run run, IFrameSignal signal, int channels) : IFrameAnalysis, IDisposable
		{
			private const int Block = 64;
			private readonly float[][] _block = [.. Enumerable.Range(0, channels).Select(_ => new float[Block])];
			private readonly float[] _values = new float[channels];
			private int _filled;
			private double _blockStart;
			private long _last = -1;

			public void Analyse(Frame frame)
			{
				var missed = _last < 0 ? 0 : frame.Sequence - _last - 1;
				_last = frame.Sequence;
				if (missed > 0)
				{
					Interlocked.Add(ref run.Lost, missed);
					run.Owner.Update(s => s.FramesMissed += missed);
					_values.AsSpan().Fill(float.NaN);
					for (var i = 0L; i < Math.Min(missed, 1_000_000); i++) Add(frame.Timestamp);
				}
				Interlocked.Increment(ref run.Frames);
				_values.AsSpan().Fill(float.NaN);
				signal.Measure(frame, _values);
				Add(frame.Timestamp);
				if (_filled > 0 && frame.Timestamp - _blockStart >= 0.05) Flush();
			}

			private void Add(double time)
			{
				if (_filled == 0) _blockStart = time;
				for (var c = 0; c < channels; c++) _block[c][_filled] = _values[c];
				if (++_filled == Block) Flush();
			}

			private void Flush()
			{
				for (var c = 0; c < channels; c++) run.Sink.Write(c, _block[c].AsSpan(0, _filled));
				_filled = 0;
			}

			public void Complete() => Flush();

			public void Dispose() => (signal as IDisposable)?.Dispose();

			protected IFrameSignal Signal => signal;
		}

		private sealed class OverlaidMeasurement(Run run, IFrameSignal signal, int channels) : Measurement(run, signal, channels), IFrameOverlay
		{
			public string OverlayTitle => Signal.OverlayTitle ?? "";
			public IReadOnlyList<Shape> Overlay() => Signal.Overlay();
		}

		private sealed class Idle : IFrameAnalysis
		{
			public static readonly Idle Instance = new();
			public void Analyse(Frame frame) { }
		}

		public AcquisitionSink Sink => sink;
		public CameraScopeBase<TOptions, TState> Owner => scope;
	}
}

/// <summary>A camera scope whose state is <see cref="CameraScopeState"/>.</summary>
public abstract class CameraScopeBase<TOptions> : CameraScopeBase<TOptions, CameraScopeState> where TOptions : CameraScopeOptions, new();
