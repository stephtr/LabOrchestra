using System.Text.Json;
using Microsoft.Extensions.Logging;
using LabOrchestra.Plugins.GenTL.GenApi;
using LabOrchestra.Sdk;
using LabOrchestra.Sdk.Imaging;

namespace LabOrchestra.Plugins.GenTL;

public class GenTlOptions : CameraOptions
{
	/// <summary>How many buffers the camera's data stream is given (the camera fills them; each is copied into the pipeline's buffer at once).</summary>
	public int StreamBuffers { get; set; } = 16;
}

/// <summary>A camera that is read through its GenICam description: the settings are the features of the camera (standard names, SFNC), the frames come as buffers of a data stream.
/// What differs between a producer (GenTL) and the test camera is only where registers and buffers come from (<see cref="OpenSource"/>).</summary>
public abstract class GenTlCameraBase<TOptions> : CameraBase<TOptions> where TOptions : GenTlOptions, new()
{
	private IGenTlSource? _source;
	private NodeMap? _map;
	private string _pixelFormat = "Mono16";

	internal abstract IGenTlSource OpenSource();
	internal virtual void CloseProducer() { }

	private NodeMap Map => _map ?? throw new InvalidOperationException("The camera is not open");
	private double? Try(string feature) => Map.Has(feature) ? Map.Read(feature) : null;

	protected override Task<CameraInfo> OpenAsync(CancellationToken cancel)
	{
		try { return Task.FromResult(Open()); }
		catch
		{
			// a camera that is left open refuses the next attempt ("resource in use")
			Close();
			throw;
		}
	}

	private CameraInfo Open()
	{
		_source = OpenSource();
		Log.LogInformation("Reading the camera's description ({Size} KB)", _source.Xml.Length / 1024);
		_map = new NodeMap(_source.Xml, _source.Port);
		SaveDescription(_source.Xml);
		var map = _map;
		Log.LogInformation("Opened the camera {Camera}: {Model}", _source.Description, map.Has("DeviceModelName") ? map.Get("DeviceModelName") : "?");
		if (map.FormulaProblems() is { Count: > 0 } problems)
			Log.LogWarning("{Count} formulas of the camera's description cannot be read (their features fail when used):\n{Problems}", problems.Count, string.Join("\n", problems.Take(50)));
		if (map.Has("ExposureAuto")) TrySet("ExposureAuto", "Off");
		ChoosePixelFormat();
		// the whole sensor
		var sensorWidth = (int)(Try("WidthMax") ?? map.Read("Width"));
		var sensorHeight = (int)(Try("HeightMax") ?? map.Read("Height"));
		SetRoiRegisters(new Roi { X = 0, Y = 0, Width = sensorWidth, Height = sensorHeight });
		var exposureName = map.Has("ExposureTime") ? "ExposureTime" : map.Has("ExposureTimeAbs") ? "ExposureTimeAbs" : throw new NotSupportedException("The camera has no ExposureTime feature");
		var exposure = map.Describe(exposureName);
		var width = map.Describe("Width");
		var height = map.Describe("Height");
		return new CameraInfo
		{
			SensorWidth = sensorWidth, SensorHeight = sensorHeight, BitDepth = PixelFormats.BitDepth(_pixelFormat),
			Exposure = Microseconds(exposure.Value) / 1000, ExposureMin = (exposure.Min ?? 1) / 1000, ExposureMax = (exposure.Max ?? 1e6) / 1000,
			// each of the four has its own increment (a camera may want widths in 16s and offsets in 4s); a size counts from its minimum
			RoiStepWidth = Step(width), RoiStepHeight = Step(height),
			RoiStepX = map.Has("OffsetX") ? Step(map.Describe("OffsetX")) : 1, RoiStepY = map.Has("OffsetY") ? Step(map.Describe("OffsetY")) : 1,
			RoiMinWidth = (int)(width.Min ?? 1), RoiMinHeight = (int)(height.Min ?? 1),
			// free running = AcquisitionFrameRateEnable off; a camera without that switch always runs at AcquisitionFrameRate
			CanSetFrameRate = map.Has("AcquisitionFrameRate"), CanRunFree = map.Has("AcquisitionFrameRateEnable"),
			FrameRate = map.Has("AcquisitionFrameRateEnable") && map.Read("AcquisitionFrameRateEnable") == 0 ? 0 : Try("AcquisitionFrameRate") ?? 0,
		};
	}

	/// <summary>The camera's GenICam description next to the log files of the data folder's temp area, for a report when a feature does not work.</summary>
	private void SaveDescription(string xml)
	{
		try
		{
			var path = Path.Combine(Path.GetTempPath(), $"laborchestra-genicam-{Id}.xml");
			File.WriteAllText(path, xml);
			Log.LogInformation("The camera's description is saved as {Path}", path);
		}
		catch (Exception e) { Log.LogDebug(e, "Could not save the camera's description"); }
	}

	private static int Step(FeatureInfo f) => (int)Math.Max(1, f.Increment ?? 1);
	private static double Microseconds(object? value) => Convert.ToDouble(value ?? 0, System.Globalization.CultureInfo.InvariantCulture);
	private string ExposureName => Map.Has("ExposureTime") ? "ExposureTime" : "ExposureTimeAbs";

	private void TrySet(string feature, string value)
	{
		try { Map.Set(feature, JsonSerializer.SerializeToElement(value)); } catch (Exception e) { Log.LogDebug(e, "Could not set {Feature} to {Value}", feature, value); }
	}

	/// <summary>The most bits that a monochrome format offers (Mono16, Mono14, Mono12, Mono10, Mono8); an unpacked one before a packed one.</summary>
	private void ChoosePixelFormat()
	{
		if (!Map.Has("PixelFormat")) throw new NotSupportedException("The camera has no PixelFormat feature");
		var info = Map.Describe("PixelFormat");
		var choices = info.Choices ?? [];
		var current = info.Value as string ?? "";
		foreach (var wanted in new[] { "Mono16", "Mono14", "Mono12", "Mono10", "Mono8", "Mono12p", "Mono12Packed", "Mono10p" })
			if (choices.Contains(wanted))
			{
				if (wanted != current) Map.Set("PixelFormat", JsonSerializer.SerializeToElement(wanted));
				_pixelFormat = wanted;
				return;
			}
		throw new NotSupportedException($"The camera offers no monochrome pixel format that is supported (it offers: {string.Join(", ", choices)})");
	}

	// counts the changes that may change the camera's frame interval: the clock check (ClockGaps) learns the interval anew after one
	private int _timingChanges;

	protected override double ApplyExposure(double milliseconds)
	{
		Interlocked.Increment(ref _timingChanges);
		Map.Set(ExposureName, JsonSerializer.SerializeToElement(milliseconds * 1000));
		return Microseconds(Map.Get(ExposureName)) / 1000;
	}

	private void SetRoiRegisters(Roi roi)
	{
		// the order the standard asks for: the offsets to zero (so that the size has room), the size, the offsets
		if (Map.Has("OffsetX")) Map.Set("OffsetX", JsonSerializer.SerializeToElement(0));
		if (Map.Has("OffsetY")) Map.Set("OffsetY", JsonSerializer.SerializeToElement(0));
		Map.Set("Width", JsonSerializer.SerializeToElement(roi.Width));
		Map.Set("Height", JsonSerializer.SerializeToElement(roi.Height));
		if (Map.Has("OffsetX")) Map.Set("OffsetX", JsonSerializer.SerializeToElement(roi.X));
		if (Map.Has("OffsetY")) Map.Set("OffsetY", JsonSerializer.SerializeToElement(roi.Y));
	}

	protected override Roi ApplyRoi(Roi wanted)
	{
		SetRoiRegisters(wanted);
		return new Roi { X = (int)(Try("OffsetX") ?? 0), Y = (int)(Try("OffsetY") ?? 0), Width = (int)Map.Read("Width"), Height = (int)Map.Read("Height") };
	}

	protected override double ApplyFrameRate(double hertz)
	{
		Interlocked.Increment(ref _timingChanges);
		if (hertz == 0)
		{
			Map.Set("AcquisitionFrameRateEnable", JsonSerializer.SerializeToElement(false));
			return 0;
		}
		if (Map.Has("AcquisitionFrameRateEnable")) Map.Set("AcquisitionFrameRateEnable", JsonSerializer.SerializeToElement(true));
		Map.Set("AcquisitionFrameRate", JsonSerializer.SerializeToElement(hertz));
		return Map.Read("AcquisitionFrameRate");
	}

	protected override IReadOnlyList<FeatureInfo> ReadFeatures() => Map.List();
	protected override FeatureInfo ReadFeature(string name) => Map.Has(name) ? Map.Describe(name) : throw new ArgumentException($"The camera has no feature '{name}'");
	protected override void WriteFeature(string name, JsonElement value)
	{
		Interlocked.Increment(ref _timingChanges);
		Map.Set(name, value);
	}

	protected override Task AcquireAsync(FrameSink sink, CancellationToken cancel) => Task.Run(() => Acquire(sink, cancel), CancellationToken.None);

	private unsafe void Acquire(FrameSink sink, CancellationToken cancel)
	{
		var map = Map;
		var format = map.Get("PixelFormat") as string ?? _pixelFormat;
		var width = (int)map.Read("Width");
		var height = (int)map.Read("Height");
		if (width != sink.Width || height != sink.Height) throw new InvalidOperationException($"The camera delivers {width} x {height} pixels, the pipeline expects {sink.Width} x {sink.Height}");
		var expected = PixelFormats.Bytes(format, (long)width * height);
		var payload = map.Has("PayloadSize") ? (long)map.Read("PayloadSize") : expected;
		using var stream = _source!.OpenStream(Math.Max(payload, expected), Math.Clamp(Options.StreamBuffers, 2, 256));
		if (map.Has("TLParamsLocked")) try { map.Set("TLParamsLocked", JsonSerializer.SerializeToElement(true)); } catch (Exception e) { Log.LogDebug(e, "Could not lock the transport parameters"); }
		try
		{
			stream.Start();
			map.Execute("AcquisitionStart");
			var gaps = new FrameGaps(stream.Underruns());
			var frequency = _source.TimestampFrequency;
			if (frequency <= 0 && Try("GevTimestampTickFrequency") is { } tick and > 0) frequency = (long)tick;
			var clock = new CameraClock(frequency);
			var intervals = new ClockGaps();
			var timingChanges = Volatile.Read(ref _timingChanges);
			var triggered = Triggered();
			var clockGapsReported = false;
			while (!cancel.IsCancellationRequested)
			{
				if (stream.Wait(100) is not { } buffer) continue;
				try
				{
					// frames the camera or the producer lost before this one, by the frame numbers (or the producer's count of underruns)
					var lost = gaps.Before(buffer.FrameId, stream);
					// every buffer is timed, an incomplete one too: its interval belongs to the clock check
					var time = clock.Seconds(buffer.TimestampNs, buffer.TimestampTicks, sink.Now);
					if (clock.JustDecided) Log.LogInformation(clock.Uses
						? "Frame times come from the camera's clock"
						: "The producer gives no time stamps the frames can be timed by: the computer's clock is used");
					if (Volatile.Read(ref _timingChanges) != timingChanges)
					{
						timingChanges = Volatile.Read(ref _timingChanges);
						triggered = Triggered();
						intervals.Restart();
					}
					// frames the camera's clock shows missing that the numbers did not (skipped before they were numbered, or a producer that numbers what it delivers)
					var missing = clock.FromCamera && !clock.Reanchored && !triggered && time is { } t ? intervals.Missing(t, lost + 1) : intervals.Restart();
					if (missing > 0 && !clockGapsReported)
					{
						clockGapsReported = true;
						Log.LogWarning("The camera's clock shows frames missing that its frame numbers do not ({Missing} in one gap): they are counted as lost by the camera. " +
							"The camera skipped them before numbering them, or the producer numbers the frames it delivers, not the camera's", missing);
					}
					if (lost + missing > 0) sink.Lost(lost + missing); // so that the pipeline's numbers show the gap
					if (buffer.Incomplete || buffer.Size is > 0 && buffer.Size < expected) { sink.Lost(1); continue; } // an incomplete frame
					var frame = sink.Rent();
					if (frame is null) continue;
					PixelFormats.ToMono16((byte*)buffer.Data, buffer.Size > 0 ? buffer.Size : expected, format, frame.Pixels);
					sink.Publish(frame, time);
				}
				finally { stream.Requeue(buffer); }
			}
		}
		finally
		{
			try { map.Execute("AcquisitionStop"); } catch (Exception e) { Log.LogDebug(e, "AcquisitionStop failed"); }
			try { stream.Stop(); } catch (Exception e) { Log.LogDebug(e, "Stopping the stream failed"); }
			if (map.Has("TLParamsLocked")) try { map.Set("TLParamsLocked", JsonSerializer.SerializeToElement(false)); } catch { }
		}
	}

	/// <summary>Frames are taken on a trigger: their intervals are the trigger's, with no period to find gaps in.</summary>
	private bool Triggered()
	{
		try { return Map.Has("TriggerMode") && Map.Get("TriggerMode") is string mode && mode.Equals("On", StringComparison.OrdinalIgnoreCase); }
		catch (Exception) { return false; }
	}

	protected override Task CloseHardwareAsync()
	{
		Close();
		return Task.CompletedTask;
	}

	private void Close()
	{
		try { _source?.Dispose(); }
		catch (Exception e) { Log.LogWarning("{Message}", e.Message); } // a camera that does not close stays taken: the next open says "in use"
		_source = null;
		_map = null;
		CloseProducer();
	}
}

public sealed class GenTlTestOptions : GenTlOptions
{
	/// <summary>The sensor's width. The unit's widths are 20 plus a multiple of 12 and its horizontal offsets multiples of 4 (uneven on purpose, to test how a region
	/// is snapped to a camera's steps), so this must be one of them, e.g. 320 or 644.</summary>
	public int Width { get; set; } = 320;
	public int Height { get; set; } = 240;
	public double FrameRate { get; set; } = 100;
	/// <summary>Every n-th frame is lost on the way (its frame number is skipped, as with a GigE camera that loses packets), to see that the driver counts it; 0: none.</summary>
	public int LoseEvery { get; set; }

	/// <summary>Every n-th frame is skipped before the camera numbers it (as a camera whose transmit buffer is full may): only its clock shows the gap (0: none).</summary>
	public int SkipEvery { get; set; }
}

/// <summary>A camera with a GenICam description and a data stream, in memory: for trying the generic features and the acquisition without a producer or hardware.</summary>
[Driver("genicam_test_unit", Title = "GenICam test unit", Category = "example", Description = "A camera in memory that has the features and the data stream of a GigE Vision camera.", Widget = "camera")]
public sealed class GenicamTestUnit : GenTlCameraBase<GenTlTestOptions>
{
	internal override IGenTlSource OpenSource() => new FakeGenTlSource(Options.Width, Options.Height, Options.FrameRate) { LoseEvery = Options.LoseEvery, SkipEvery = Options.SkipEvery };
}

public sealed class GenTlProducerOptions : GenTlOptions
{
	/// <summary>The producer: the <c>.cti</c> file that comes with the camera's vendor software (its full path). The vendor's installer registers its folder in
	/// <c>GENICAM_GENTL64_PATH</c>; the producers found there are offered in a list.</summary>
	[Choices(nameof(GenicamCamera.FindProducers))] public string Producer { get; set; } = "";
	/// <summary>Which camera, if the producer sees several: its id, or part of it (such as the serial number). Without it the first one is used.</summary>
	[Choices(nameof(GenicamCamera.FindDevices), DependsOn = [nameof(Producer)])] public string? Device { get; set; }
}

/// <summary>Any camera that has a GenTL producer (GigE Vision, USB3 Vision, CoaXPress, Camera Link): the <c>.cti</c> file is the vendor's and is not shipped with LabOrchestra.
/// The settings are the camera's GenICam features. <b>Not yet tried with a real camera</b>: the GenICam and GenTL code is tested with an in-memory camera only.</summary>
[Driver("genicam_camera", Title = "GenICam camera (GigE Vision, USB3 Vision)", Category = "imaging", Description = "Any GigE Vision or USB3 Vision camera through the .cti file of its vendor.", Widget = "camera")]
public sealed class GenicamCamera : GenTlCameraBase<GenTlProducerOptions>
{
	private GenTlProducer? _producer;

	/// <summary>The producers registered on this computer: the .cti files in the folders of <c>GENICAM_GENTL64_PATH</c> (<c>GENICAM_GENTL32_PATH</c> in a 32-bit
	/// process), where the vendors' installers put them.</summary>
	public static IEnumerable<Choice> FindProducers()
	{
		var variable = Environment.Is64BitProcess ? "GENICAM_GENTL64_PATH" : "GENICAM_GENTL32_PATH";
		var folders = (Environment.GetEnvironmentVariable(variable) ?? "").Split(Path.PathSeparator, StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
		var found = folders.Where(Directory.Exists).SelectMany(f => Directory.EnumerateFiles(f, "*.cti")).Distinct(StringComparer.OrdinalIgnoreCase)
			.Select(f => new Choice(f, $"{Path.GetFileNameWithoutExtension(f)} ({Path.GetDirectoryName(f)})")).ToList();
		if (found.Count == 0)
			throw new InvalidOperationException(folders.Length == 0
				? $"No producer is registered on this computer ({variable} is empty). Install your camera vendor's software, or type the path of its .cti file."
				: $"No .cti file in the folders of {variable}. Type the path of your vendor's .cti file.");
		return found;
	}

	/// <summary>The cameras the chosen producer sees (one that a running device has open may be missing).</summary>
	public static IEnumerable<Choice> FindDevices(IReadOnlyDictionary<string, string> options)
	{
		if (!options.TryGetValue("producer", out var path) || string.IsNullOrWhiteSpace(path)) throw new InvalidOperationException("Choose the producer first");
		if (!File.Exists(path)) throw new InvalidOperationException($"The producer file '{path}' does not exist");
		GenTlProducer producer;
		try { producer = GenTlProducer.Acquire(path); }
		catch (Exception e) { throw new InvalidOperationException($"The producer '{path}' could not be loaded: {e.Message}", e); }
		try { return producer.Devices().Select(d => new Choice(d.Device, d.Interface == "" ? d.Device : $"{d.Device} ({d.Interface})")).ToList(); }
		finally { producer.Release(); }
	}

	internal override IGenTlSource OpenSource()
	{
		if (!File.Exists(Options.Producer)) throw new InvalidOperationException($"The producer file '{Options.Producer}' does not exist: set `producer` to the .cti file of your camera's vendor");
		CloseProducer();
		try { _producer = GenTlProducer.Acquire(Options.Producer); }
		catch (Exception e) when (e is not GenTlException) { throw new InvalidOperationException($"The producer '{Options.Producer}' could not be loaded: {e.Message}", e); }
		try
		{
			var devices = _producer.Devices();
			var chosen = devices.FirstOrDefault(d => Options.Device is null || d.Device.Contains(Options.Device, StringComparison.OrdinalIgnoreCase));
			if (chosen == default)
				throw new ConnectionLostException(devices.Count == 0 ? "The producer sees no camera (is it connected and powered?)" : $"No camera matches '{Options.Device}'; the producer sees: {string.Join(", ", devices.Select(d => d.Device))}");
			return _producer.Open(chosen.Interface, chosen.Device);
		}
		catch
		{
			CloseProducer();
			throw;
		}
	}

	internal override void CloseProducer() { _producer?.Release(); _producer = null; }
}

/// <summary>How many frames were lost between two buffers of a GenTL stream. The camera's frame number (<c>BUFFER_INFO_FRAMEID</c>) shows every loss, in the camera,
/// on the link or in the producer; where the producer does not give it, its count of frames lost for want of a free buffer (<c>STREAM_INFO_NUM_UNDERRUN</c>) is used,
/// which misses losses on the link. Never both, or a loss would count twice.</summary>
/// <summary>Turns the camera's time stamps into seconds of the acquisition's clock (<see cref="FrameSink.Now"/>): the first frame is anchored at the time it
/// arrived, every later one keeps its distance on the camera's clock, so frame intervals are the camera's, without the jitter of the transport. Decided at
/// the first frame: a camera that gives no time stamp then is timed by the computer for the whole run (a recording has one clock or the other). A clock
/// that goes back (the camera restarted its count) is anchored anew.</summary>
internal sealed class CameraClock(long ticksPerSecond)
{
	private bool? _uses;
	private double _origin;
	private long _first, _last;

	/// <summary>True right after the first frame decided which clock is used.</summary>
	public bool JustDecided { get; private set; }
	public bool Uses => _uses == true;
	/// <summary>The last frame's time is the camera's (not the computer's, for a frame without a time stamp).</summary>
	public bool FromCamera { get; private set; }
	/// <summary>The last frame was anchored anew (the first, or the camera's clock went back): no interval to the one before.</summary>
	public bool Reanchored { get; private set; }

	public double? Seconds(long nanoseconds, long ticks, double now)
	{
		// counted in whole units and subtracted before they become seconds: a clock in nanoseconds since 1970 would lose its last digits in a double
		var (raw, perSecond) = nanoseconds >= 0 ? (nanoseconds, 1_000_000_000L) : ticks >= 0 && ticksPerSecond > 0 ? (ticks, ticksPerSecond) : (-1L, 0L);
		JustDecided = _uses is null;
		_uses ??= raw >= 0;
		FromCamera = _uses == true && raw >= 0;
		Reanchored = FromCamera && (JustDecided || raw < _last);
		if (_uses == false) return null;
		if (raw < 0) return now; // one frame without a time stamp in a run that has them: the computer's time, the same clock near enough
		if (Reanchored) (_origin, _first) = (now, raw);
		_last = raw;
		return _origin + (double)(raw - _first) / perSecond;
	}
}

/// <summary>Finds frames missing in the camera's clock: an interval of k frame periods where the frame numbers stepped by fewer. The period is the median of
/// the recent intervals (each divided by the step of the frame numbers), so it follows the camera, whatever rate was asked for; it is learnt anew after a
/// change of the exposure, the rate or a feature (<see cref="Restart"/>), and nothing is judged before 8 intervals are known. A camera's clock has no jitter
/// of the transport, so an interval of 1.5 periods is one frame missing. A camera that slows down by itself (automatic exposure) is counted as losing frames
/// until the median has moved, at most about 16 frames; a triggered camera has no period and is not checked.</summary>
internal sealed class ClockGaps
{
	private const int Window = 32, Needed = 8;
	private readonly double[] _periods = new double[Window], _sorted = new double[Window];
	private int _count, _next;
	private double? _last;

	/// <summary>Forgets the period and the last time. Returns 0, so that it can stand where <see cref="Missing"/> would.</summary>
	public long Restart()
	{
		(_count, _next, _last) = (0, 0, null);
		return 0;
	}

	/// <summary>The frames missing between the last frame and this one (at <paramref name="seconds"/>), beyond the <paramref name="step"/> the frame numbers
	/// show (1 = the next frame).</summary>
	public long Missing(double seconds, long step)
	{
		var last = _last;
		_last = seconds;
		if (last is not { } before || step < 1) return 0;
		var interval = seconds - before;
		if (interval <= 0) return Restart();
		long missing = 0;
		if (_count >= Needed)
		{
			Array.Copy(_periods, _sorted, _count);
			Array.Sort(_sorted, 0, _count);
			var period = _sorted[_count / 2];
			var frames = (long)Math.Round(interval / period);
			if (frames > step && frames - step < 1_000_000) missing = frames - step;
		}
		_periods[_next] = interval / step; // as the numbers say: a loss is one long sample among many, a camera that slows down by itself moves the median within 16 frames
		_next = (_next + 1) % Window;
		_count = Math.Min(_count + 1, Window);
		return missing;
	}
}

internal sealed class FrameGaps(long underruns)
{
	private long _lastId = -1, _underruns = underruns;

	public long Before(long frameId, IGenTlStream stream)
	{
		if (frameId < 0)
		{
			if (_underruns < 0) return 0;
			var now = stream.Underruns();
			var lost = now > _underruns ? now - _underruns : 0;
			_underruns = now;
			return lost;
		}
		var last = _lastId;
		_lastId = frameId;
		if (last < 0) return 0;
		if (frameId > last) return frameId - last - 1 is var gap and < 1_000_000 ? gap : 0; // a jump that large is a camera that restarted its count, not a loss
		// a 16-bit block id of GigE Vision 1.x goes from 65535 to 1 (0 is never used)
		if (last >= 0xF000 && last <= 0xFFFF && frameId < 0x1000) return 0xFFFF - last + frameId - 1;
		return 0; // the count started again
	}
}
