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

	protected override double ApplyExposure(double milliseconds)
	{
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
	protected override void WriteFeature(string name, JsonElement value) => Map.Set(name, value);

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
			while (!cancel.IsCancellationRequested)
			{
				if (stream.Wait(100) is not { } buffer) continue;
				try
				{
					if (buffer.Size is > 0 && buffer.Size < expected) { sink.Lost(1); continue; } // an incomplete frame
					var frame = sink.Rent();
					if (frame is null) continue;
					PixelFormats.ToMono16((byte*)buffer.Data, buffer.Size > 0 ? buffer.Size : expected, format, frame.Pixels);
					sink.Publish(frame);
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
}

/// <summary>A camera with a GenICam description and a data stream, in memory: for trying the generic features and the acquisition without a producer or hardware.</summary>
[Driver("genicam_test_unit", Title = "GenICam test unit", Category = "example", Description = "A camera in memory that has the features and the data stream of a GigE Vision camera.", Widget = "camera")]
public sealed class GenicamTestUnit : GenTlCameraBase<GenTlTestOptions>
{
	internal override IGenTlSource OpenSource() => new FakeGenTlSource(Options.Width, Options.Height, Options.FrameRate);
}

public sealed class GenTlProducerOptions : GenTlOptions
{
	/// <summary>The producer: the <c>.cti</c> file that comes with the camera's vendor software (its full path). The vendor's installer registers its folder in
	/// <c>GENICAM_GENTL64_PATH</c>; the producers found there are offered in a list.</summary>
	public string Producer { get; set; } = "";
	/// <summary>Which camera, if the producer sees several: its id, or part of it (such as the serial number). Without it the first one is used.</summary>
	public string? Device { get; set; }
}

/// <summary>Any camera that has a GenTL producer (GigE Vision, USB3 Vision, CoaXPress, Camera Link): the <c>.cti</c> file is the vendor's and is not shipped with LabOrchestra.
/// The settings are the camera's GenICam features. <b>Not yet tried with a real camera</b>: the GenICam and GenTL code is tested with an in-memory camera only.</summary>
[OptionChoices(nameof(GenTlProducerOptions.Producer), nameof(FindProducers))]
[OptionChoices(nameof(GenTlProducerOptions.Device), nameof(FindDevices), DependsOn = [nameof(GenTlProducerOptions.Producer)])]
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
