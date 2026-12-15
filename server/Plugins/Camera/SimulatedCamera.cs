using System.Diagnostics;
using System.Numerics;
using System.Text.Json;
using LabOrchestra.Sdk;
using LabOrchestra.Sdk.Imaging;

namespace LabOrchestra.Plugins.Camera;

/// <summary>A camera without hardware: a faint interference pattern with a few bright spots that move, and noise, delivered in real time at the frame rate
/// you set (up to thousands of frames per second at small sizes, so that the pipeline can be tried and tested at the speeds of a real camera). The frames are a
/// function of their number and the seed, so that tests can compute what they expect. The exposure and the gain make the image brighter and
/// darker, up to saturation.</summary>
[Driver("simulated_camera", Title = "Simulated camera", Category = "imaging", Description = "A camera without hardware: moving spots and noise at the frame rate you set.", Widget = "camera")]
public sealed class SimulatedCamera : CameraBase<SimulatedCamera.Settings>
{
	public sealed class Settings : CameraOptions
	{
		public int Width { get; set; } = 640;
		public int Height { get; set; } = 480;
		public int BitDepth { get; set; } = 12;
		/// <summary>Frames per second when the device starts (it can be changed while it runs); 0: free running, as fast as the exposure allows.</summary>
		public double FrameRate { get; set; } = 60;
		/// <summary>The most frames per second the camera delivers.</summary>
		public double MaxFrameRate { get; set; } = 5000;
		/// <summary>The noise, as a fraction of the full scale.</summary>
		public double Noise { get; set; } = 0.004;
		public int Spots { get; set; } = 3;
		/// <summary>The same seed gives the same noise.</summary>
		public int Seed { get; set; } = 1;
		/// <summary>Gives every frame the time of a clock of the camera's own (as cameras with timestamps do; exactly on schedule): recordings then have
		/// <c>&lt;device&gt;_t.npy</c>. Without it the times of the frames follow from the frame rate.</summary>
		public bool CameraClock { get; set; }
		/// <summary>Reports every n-th frame as lost by the camera (as a camera whose frame counter jumps), to see how the pipeline and the consumers cope; 0: none.</summary>
		public int LoseEvery { get; set; }
		/// <summary>Delivers frames this fraction faster (or, negative, slower) than the rate it says it is set to, as a camera whose rate setting is not exact
		/// (0.02: 2 % fast): to see the warning of analyses whose times come from the rate set.</summary>
		public double RateError { get; set; }
	}

	private const double ReferenceExposure = 10; // ms, at gain 0 dB: the pattern uses about half of the range
	private ushort[] _background = [];      // the pattern at the reference exposure (whole sensor)
	private ushort[] _scaled = [];          // ... at the current exposure and gain
	private ushort[] _noise = [];
	private float[] _kernel = [];
	private const int KernelRadius = 12;
	private volatile int _spotCount;
	private double _exposure = ReferenceExposure, _gainDb;
	private double _frameRate = 60;
	private long _frame;
	private string _model = "";

	protected override Task<CameraInfo> OpenAsync(CancellationToken cancel)
	{
		var o = Options;
		if (o.Width < 8 || o.Height < 8 || o.Width > 16384 || o.Height > 16384) throw new ArgumentException("The size must be between 8 and 16384 pixels");
		if (o.BitDepth is < 8 or > 16) throw new ArgumentException("The bit depth must be between 8 and 16");
		_spotCount = Math.Clamp(o.Spots, 0, 8);
		_frameRate = o.FrameRate <= 0 ? 0 : Math.Clamp(o.FrameRate, 0.1, o.MaxFrameRate);
		_model = $"Simulated {o.Width}x{o.Height} {o.BitDepth} bit";
		var full = (1 << o.BitDepth) - 1;
		_background = new ushort[o.Width * o.Height];
		for (var y = 0; y < o.Height; y++)
			for (var x = 0; x < o.Width; x++)
			{
				var u = (x - o.Width / 2.0) / (o.Width / 2.0);
				var v = (y - o.Height / 2.0) / (o.Height / 2.0);
				var vignette = Math.Max(0, 1 - 0.6 * (u * u + v * v));
				var fringes = 0.5 + 0.5 * Math.Sin(0.35 * x + 0.21 * y);
				_background[y * o.Width + x] = (ushort)(full * 0.4 * vignette * (0.85 + 0.15 * fringes));
			}
		// the noise: a long table of random values that every frame reads from another place, so that making a frame is a copy and an addition
		var random = new Random(o.Seed);
		var amplitude = Math.Min(o.Noise * full, 4000);
		_noise = new ushort[o.Width * o.Height * 2];
		for (var i = 0; i < _noise.Length; i++)
		{
			var gauss = Math.Sqrt(-2 * Math.Log(1 - random.NextDouble())) * Math.Cos(2 * Math.PI * random.NextDouble());
			_noise[i] = (ushort)Math.Clamp(Math.Abs(gauss) * amplitude, 0, 4000);
		}
		_kernel = new float[(2 * KernelRadius + 1) * (2 * KernelRadius + 1)];
		for (var j = -KernelRadius; j <= KernelRadius; j++)
			for (var i = -KernelRadius; i <= KernelRadius; i++)
				_kernel[(j + KernelRadius) * (2 * KernelRadius + 1) + i + KernelRadius] = (float)Math.Exp(-(i * i + j * j) / (2 * 3.5 * 3.5));
		Rescale();
		return Task.FromResult(new CameraInfo
		{
			SensorWidth = o.Width, SensorHeight = o.Height, BitDepth = o.BitDepth, ExposureMin = 0.01, ExposureMax = 1000, Exposure = ReferenceExposure,
			RoiStep = 2, RoiMinWidth = 16, RoiMinHeight = 16, CanSetFrameRate = true, CanRunFree = true, FrameRate = _frameRate,
		});
	}

	/// <summary>The brightness that exposure and gain give: the pattern is scaled and cut off at the largest value, so that a long exposure saturates.</summary>
	private void Rescale()
	{
		var factor = _exposure / ReferenceExposure * Math.Pow(10, _gainDb / 20);
		var full = (1 << Options.BitDepth) - 1;
		var limit = Math.Min(full, 60000);
		var scaled = new ushort[_background.Length];
		for (var i = 0; i < scaled.Length; i++) scaled[i] = (ushort)Math.Min(_background[i] * factor, limit);
		_scaled = scaled;
	}

	protected override double ApplyExposure(double milliseconds)
	{
		_exposure = milliseconds;
		Rescale();
		return milliseconds;
	}

	protected override double ApplyFrameRate(double hertz)
	{
		_frameRate = hertz <= 0 ? 0 : Math.Clamp(hertz, 0.1, Options.MaxFrameRate);
		return _frameRate;
	}

	/// <summary>The rate frames come at: the one set, or free running: one frame per exposure (as a camera whose readout overlaps the exposure), at most the maximum.</summary>
	private double Rate => _frameRate > 0 ? _frameRate : Math.Min(Options.MaxFrameRate, 1000 / Math.Max(0.05, _exposure));

	/// <summary>Running freely it says the rate it reaches, as many cameras do (FLIR, Basler).</summary>
	protected override double? ReachedFrameRate() => Rate;

	protected override Task AcquireAsync(FrameSink sink, CancellationToken cancel) =>
		Task.Factory.StartNew(() => Generate(sink, cancel), CancellationToken.None, TaskCreationOptions.LongRunning, TaskScheduler.Default);

	private unsafe void Generate(FrameSink sink, CancellationToken cancel)
	{
		var roi = CurrentRoi;
		var width = Options.Width;
		var full = (ushort)((1 << Options.BitDepth) - 1);
		var clock = Stopwatch.StartNew();
		var origin = sink.Now; // where the camera's clock starts on the pipeline's
		long frames = 0;
		var period = 1.0 / (Rate * (1 + Options.RateError));
		var seconds = 0.0;
		while (!cancel.IsCancellationRequested)
		{
			var rate = Rate * (1 + Options.RateError);
			if (Math.Abs(1.0 / rate - period) > 1e-12) { period = 1.0 / rate; seconds = clock.Elapsed.TotalSeconds; frames = 0; } // a new rate: the schedule starts again from now
			var due = seconds + frames * period;
			while (true)
			{
				var left = due - clock.Elapsed.TotalSeconds;
				if (left <= 0 || cancel.IsCancellationRequested) break;
				if (left > 0.002) Thread.Sleep(1); else Thread.Yield();
			}
			if (cancel.IsCancellationRequested) break;
			if (clock.Elapsed.TotalSeconds - due > 20 * period) { seconds = clock.Elapsed.TotalSeconds; frames = 0; } // far behind: do not hurry to catch up
			frames++;
			var n = Interlocked.Increment(ref _frame);
			if (Options.LoseEvery > 0 && n % Options.LoseEvery == 0)
			{
				sink.Lost(1);
				continue;
			}
			var frame = sink.Rent();
			if (frame is null) continue;
			Fill(frame, roi, width, full, n);
			if (Options.CameraClock) sink.Publish(frame, origin + due); else sink.Publish(frame);
		}
	}

	private unsafe void Fill(Frame frame, Roi roi, int sensorWidth, ushort full, long n)
	{
		var noiseOffset = (int)((ulong)n * 2654435761UL % (ulong)(_noise.Length / 2));
		var scaled = _scaled;
		var vmax = new Vector<ushort>(full);
		var step = Vector<ushort>.Count;
		for (var y = 0; y < roi.Height; y++)
		{
			var source = scaled.AsSpan((roi.Y + y) * sensorWidth + roi.X, roi.Width);
			var noise = _noise.AsSpan(noiseOffset + y * roi.Width, roi.Width);
			var target = new Span<ushort>(frame.Pointer + (long)y * roi.Width, roi.Width);
			var x = 0;
			for (; x <= roi.Width - step; x += step)
				Vector.Min(new Vector<ushort>(source[x..]) + new Vector<ushort>(noise[x..]), vmax).CopyTo(target[x..]);
			for (; x < roi.Width; x++) target[x] = (ushort)Math.Min(source[x] + noise[x], full);
		}
		var factor = (float)(_exposure / ReferenceExposure * Math.Pow(10, _gainDb / 20));
		var side = 2 * KernelRadius + 1;
		for (var k = 0; k < _spotCount; k++)
		{
			// every spot goes round on its own path (a function of the frame number only)
			var phase = n * (0.011 + 0.0037 * k) + k * 2.1;
			var cx = sensorWidth / 2.0 + Math.Sin(phase) * sensorWidth * (0.28 + 0.03 * k) - roi.X;
			var cy = Info.SensorHeight / 2.0 + Math.Cos(phase * 0.83 + k) * Info.SensorHeight * (0.25 + 0.03 * k) - roi.Y;
			var amplitude = full * 0.25f * factor / (1 + k);
			var left = (int)Math.Round(cx) - KernelRadius;
			var top = (int)Math.Round(cy) - KernelRadius;
			for (var j = 0; j < side; j++)
			{
				var y = top + j;
				if ((uint)y >= (uint)roi.Height) continue;
				var row = frame.Pointer + (long)y * roi.Width;
				for (var i = 0; i < side; i++)
				{
					var x = left + i;
					if ((uint)x >= (uint)roi.Width) continue;
					var value = row[x] + _kernel[j * side + i] * amplitude;
					row[x] = (ushort)Math.Min(value, full);
				}
			}
		}
	}

	// --- features: a few, as a GenICam camera would have (and to try the generic list) ----------------------------------------------

	protected override IReadOnlyList<FeatureInfo> ReadFeatures()
	{
		var roi = CurrentRoi;
		var info = Info;
		return
		[
			new() { Name = "DeviceModelName", Type = "string", Access = "r", Value = _model, Category = "DeviceControl" },
			new() { Name = "ExposureTime", Type = "float", Value = Read(s => s.Exposure), Min = info.ExposureMin, Max = info.ExposureMax, Unit = "ms", Category = "AcquisitionControl", Description = "How long the sensor collects light for one frame" },
			new() { Name = "Gain", Type = "float", Value = _gainDb, Min = 0, Max = 24, Unit = "dB", Category = "AnalogControl" },
			new() { Name = "AcquisitionFrameRateEnable", Type = "bool", Value = _frameRate > 0, Category = "AcquisitionControl", Description = "On: the camera runs at AcquisitionFrameRate. Off: as fast as the exposure allows" },
			new() { Name = "AcquisitionFrameRate", Type = "float", Access = _frameRate > 0 ? "rw" : "r", Value = Math.Round(Rate, 3), Min = 0.1, Max = Options.MaxFrameRate, Unit = "Hz", Category = "AcquisitionControl" },
			new() { Name = "Width", Type = "int", Access = "r", Value = roi.Width, Min = info.RoiMinWidth, Max = info.SensorWidth, Increment = info.RoiStep, Category = "ImageFormat", Description = "Set with set_roi" },
			new() { Name = "Height", Type = "int", Access = "r", Value = roi.Height, Min = info.RoiMinHeight, Max = info.SensorHeight, Increment = info.RoiStep, Category = "ImageFormat" },
			new() { Name = "OffsetX", Type = "int", Access = "r", Value = roi.X, Category = "ImageFormat" },
			new() { Name = "OffsetY", Type = "int", Access = "r", Value = roi.Y, Category = "ImageFormat" },
			new() { Name = "SpotCount", Type = "int", Value = _spotCount, Min = 0, Max = 8, Increment = 1, Category = "Simulation", Description = "How many bright spots move through the image" },
		];
	}

	protected override void WriteFeature(string name, JsonElement value)
	{
		switch (name)
		{
			case "ExposureTime": SetExposure(value.GetDouble()); break;
			case "Gain":
				var gain = value.GetDouble();
				if (gain is < 0 or > 24) throw new ArgumentException("The gain must be between 0 and 24 dB");
				_gainDb = gain;
				Rescale();
				break;
			case "AcquisitionFrameRate": SetFrameRate(value.GetDouble()); break;
			case "AcquisitionFrameRateEnable": SetFrameRate(value.GetBoolean() ? Math.Round(Rate, 1) : 0); break;
			case "SpotCount": _spotCount = Math.Clamp(value.GetInt32(), 0, 8); break;
			case "Width" or "Height" or "OffsetX" or "OffsetY" or "DeviceModelName": throw new ArgumentException($"'{name}' cannot be set here (use set_roi for the readout region)");
			default: throw new ArgumentException($"The camera has no feature '{name}'");
		}
	}
}
