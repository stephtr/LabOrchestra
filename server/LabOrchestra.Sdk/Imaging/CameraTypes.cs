namespace LabOrchestra.Sdk.Imaging;

/// <summary>The part of the sensor that is read out, in sensor pixels.</summary>
public sealed class Roi
{
	public int X { get; set; }
	public int Y { get; set; }
	public int Width { get; set; }
	public int Height { get; set; }

	public Roi Clone() => new() { X = X, Y = Y, Width = Width, Height = Height };
	public override string ToString() => $"{Width}×{Height} at ({X}, {Y})";
}

/// <summary>What a driver knows about its camera once it is open.</summary>
public sealed class CameraInfo
{
	public required int SensorWidth { get; init; }
	public required int SensorHeight { get; init; }
	/// <summary>Significant bits per pixel (8 to 16).</summary>
	public required int BitDepth { get; init; }
	/// <summary>Limits of the exposure time in milliseconds.</summary>
	public double ExposureMin { get; init; } = 0.001;
	public double ExposureMax { get; init; } = 1000;
	public double Exposure { get; init; } = 10;
	/// <summary>The steps in which the readout region can be set (a camera usually needs multiples of 4, 8 or 16) and its smallest size.</summary>
	public int RoiStep { get; init; } = 1;
	public int RoiMinWidth { get; init; } = 1;
	public int RoiMinHeight { get; init; } = 1;
	/// <summary>Whether <see cref="CameraBase{TOptions}.ApplyFrameRate"/> does something.</summary>
	public bool CanSetFrameRate { get; init; }
	public double FrameRate { get; init; }
}

/// <summary>One setting of a camera (a GenICam feature, or what a vendor SDK offers in its place), as shown in the "all features" list.</summary>
public sealed class FeatureInfo
{
	public required string Name { get; init; }
	/// <summary><c>int</c>, <c>float</c>, <c>bool</c>, <c>enum</c>, <c>string</c> or <c>command</c>.</summary>
	public required string Type { get; init; }
	/// <summary><c>rw</c>, <c>r</c>, <c>w</c> or <c>none</c> (not available now, e.g. because of another setting).</summary>
	public string Access { get; init; } = "rw";
	public object? Value { get; init; }
	public double? Min { get; init; }
	public double? Max { get; init; }
	public double? Increment { get; init; }
	public string? Unit { get; init; }
	/// <summary>For an <c>enum</c>: the values that can be chosen.</summary>
	public List<string>? Choices { get; init; }
	public string? Category { get; init; }
	public string? Description { get; init; }
}

/// <summary>Options that every camera driver has (devices.json, <c>config</c>).</summary>
public class CameraOptions
{
	/// <summary>How many frames the buffer between the camera and the pipeline holds. It absorbs the moments in which the display, the recording or
	/// the processing is busy; a camera that is faster than the disk for longer than this fills it, and frames are dropped and counted.</summary>
	public int BufferFrames { get; set; } = 200;
	/// <summary>Start acquiring when the device starts.</summary>
	public bool AutoStart { get; set; }
}

/// <summary>The settings of the processing stage that works on every frame (see the camera widget): what the display shows besides the raw image.</summary>
public sealed class ProcessingState
{
	/// <summary><c>none</c>, <c>average</c>, <c>differential</c> or <c>referenced</c>.</summary>
	public string Mode { get; set; } = "none";
	/// <summary>The number of frames of the average (<c>average</c>) or of each of the two groups (<c>differential</c>).</summary>
	public int Frames { get; set; } = 20;
	public bool NormalizePower { get; set; }
	/// <summary>The part of the frames the stage could not take because it was busy, in percent.</summary>
	public double Skipped { get; set; }
}

/// <summary>The state of every camera (the profile <c>camera</c>).</summary>
public sealed class CameraState
{
	public bool Running { get; set; }
	public bool Recording { get; set; }
	public int SensorWidth { get; set; }
	public int SensorHeight { get; set; }
	public int BitDepth { get; set; }
	public Roi Roi { get; set; } = new();
	[Unit("ms")] public double Exposure { get; set; }
	[Unit("ms")] public double ExposureMin { get; set; }
	[Unit("ms")] public double ExposureMax { get; set; }
	/// <summary>Frames per second, measured over the last second or so (0 while not acquiring).</summary>
	[Unit("Hz")] public double FrameRate { get; set; }
	public bool CanSetFrameRate { get; set; }
	public long FramesAcquired { get; set; }
	/// <summary>Frames that were lost because the buffer was full (or that the camera reported as lost).</summary>
	public long FramesDropped { get; set; }
	/// <summary>How full the buffer is, 0 to 1.</summary>
	public double BufferUsage { get; set; }
	public long RecordingFrames { get; set; }
	public long RecordingDropped { get; set; }
	[Unit("MB/s")] public double RecordingRate { get; set; }
	public ProcessingState Processing { get; set; } = new();
	public bool HasReference { get; set; }
}
