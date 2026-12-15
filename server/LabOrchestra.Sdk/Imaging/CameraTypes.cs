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
	/// <summary>The steps in which the readout region can be set (a camera usually needs multiples of 4, 8 or 16) and its smallest size.
	/// <see cref="RoiStep"/> is the step of everything that has none of its own below.</summary>
	public int RoiStep { get; init; } = 1;
	public int RoiMinWidth { get; init; } = 1;
	public int RoiMinHeight { get; init; } = 1;
	/// <summary>The step of the horizontal offset (GenICam: the increment of <c>OffsetX</c>); null: <see cref="RoiStep"/>.</summary>
	public int? RoiStepX { get; init; }
	/// <summary>The step of the vertical offset (<c>OffsetY</c>); null: <see cref="RoiStep"/>.</summary>
	public int? RoiStepY { get; init; }
	/// <summary>The step of the width, counted from <see cref="RoiMinWidth"/> (a valid width is the minimum plus a multiple of it, as GenICam has it); null: <see cref="RoiStep"/>.</summary>
	public int? RoiStepWidth { get; init; }
	/// <summary>The step of the height, counted from <see cref="RoiMinHeight"/>; null: <see cref="RoiStep"/>.</summary>
	public int? RoiStepHeight { get; init; }

	/// <summary>The rules of the readout region as the state shows them (so that a client can snap a region while it is drawn).</summary>
	public RoiLimits Limits => new()
	{
		XStep = Math.Max(1, RoiStepX ?? RoiStep), YStep = Math.Max(1, RoiStepY ?? RoiStep),
		WidthStep = Math.Max(1, RoiStepWidth ?? RoiStep), HeightStep = Math.Max(1, RoiStepHeight ?? RoiStep),
		MinWidth = Math.Max(1, RoiMinWidth), MinHeight = Math.Max(1, RoiMinHeight),
	};

	/// <summary>The region the camera can take that contains the one asked for: offsets rounded down to their step, sizes rounded up to the minimum plus
	/// a multiple of their step, never larger than the sensor (then moved back onto it). A region partly off the sensor is cut to it first.</summary>
	public Roi Snap(int x, int y, int width, int height)
	{
		var l = Limits;
		var (sx, sw) = Axis(x, width, SensorWidth, l.XStep, l.MinWidth, l.WidthStep);
		var (sy, sh) = Axis(y, height, SensorHeight, l.YStep, l.MinHeight, l.HeightStep);
		return new Roi { X = sx, Y = sy, Width = sw, Height = sh };
	}

	private static (int Start, int Size) Axis(int start, int length, int sensor, int offsetStep, int min, int sizeStep)
	{
		min = Math.Min(min, sensor);
		var largest = min + (sensor - min) / sizeStep * sizeStep;
		var end = Math.Clamp((long)start + Math.Max(1, length), 1, sensor);
		start = Math.Clamp(start, 0, sensor - 1);
		var position = start / offsetStep * offsetStep;
		var need = (int)end - position;
		var size = need <= min ? min : min + (need - min + sizeStep - 1) / sizeStep * sizeStep;
		size = Math.Min(size, largest);
		if (position + size > sensor) position = (sensor - size) / offsetStep * offsetStep;
		return (position, size);
	}
	/// <summary>Whether <see cref="CameraBase{TOptions, TState}.ApplyFrameRate"/> does something.</summary>
	public bool CanSetFrameRate { get; init; }
	/// <summary>Whether the camera can also run freely (as fast as its exposure and readout allow; GenICam: <c>AcquisitionFrameRateEnable</c> off). A camera without it always runs at the rate set.</summary>
	public bool CanRunFree { get; init; }
	/// <summary>The frame rate the camera is set to when it is opened, in hertz; 0: it runs freely.</summary>
	public double FrameRate { get; init; }
}

/// <summary>The steps and the smallest size of the readout region (see <see cref="CameraInfo.Snap"/>).</summary>
public sealed class RoiLimits
{
	public int XStep { get; set; } = 1;
	public int YStep { get; set; } = 1;
	public int WidthStep { get; set; } = 1;
	public int HeightStep { get; set; } = 1;
	public int MinWidth { get; set; } = 1;
	public int MinHeight { get; set; } = 1;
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
	/// <summary>The part of the frames the stage could not take because it was busy, 0 to 1.</summary>
	[Unit("1")] public double Skipped { get; set; }
}

/// <summary>One stage of the pipeline that takes frames from the camera's buffer through a queue of its own (the recording, the processing).</summary>
public sealed class PipelineStage
{
	/// <summary><c>recording</c>, <c>processing</c>.</summary>
	public string Name { get; set; } = "";
	/// <summary>The part of its queue that is filled now, 0 to 1.</summary>
	[Unit("1")] public double Usage { get; set; }
	/// <summary>The fullest its queue was since the last update, 0 to 1: at 1 it skips frames.</summary>
	[Unit("1")] public double Peak { get; set; }
	/// <summary>The most frames of the buffer it may hold.</summary>
	public int Limit { get; set; }
	/// <summary>Frames it skipped because its queue was full (since it began: the recording's start, the processing's settings).</summary>
	public long Skipped { get; set; }
}

/// <summary>The state of every camera (the profile <c>camera</c>).</summary>
public class CameraState
{
	public bool IsRunning { get; set; }
	public bool IsRecording { get; set; }
	/// <summary>Whether a recording takes this device's data (raw files); false for a device that is only watched. Its state is recorded either way.
	/// Changed with <c>set_record_data</c>, kept across restarts, not while a recording runs.</summary>
	public bool RecordData { get; set; } = true;
	public int SensorWidth { get; set; }
	public int SensorHeight { get; set; }
	public int BitDepth { get; set; }
	public Roi Roi { get; set; } = new();
	/// <summary>The steps and smallest size in which <c>set_roi</c> sets the region (it snaps to them, outward).</summary>
	public RoiLimits RoiLimits { get; set; } = new();
	[Unit("ms")] public double Exposure { get; set; }
	[Unit("ms")] public double ExposureMin { get; set; }
	[Unit("ms")] public double ExposureMax { get; set; }
	/// <summary>Frames per second, measured over the last second or so (0 while not acquiring).</summary>
	[Unit("Hz")] public double FrameRate { get; set; }
	/// <summary>The frame rate the camera is set to (what <c>set_frame_rate</c> set), in hertz; 0: it runs freely, as fast as the exposure and the readout allow.
	/// The measured rate is <see cref="FrameRate"/>.</summary>
	[Unit("Hz")] public double FrameRateTarget { get; set; }
	public bool CanSetFrameRate { get; set; }
	/// <summary>Whether <c>set_frame_rate(0)</c> lets the camera run freely.</summary>
	public bool CanRunFree { get; set; }
	public long FramesAcquired { get; set; }
	/// <summary>Frames that were lost because the buffer was full (or that the camera reported as lost).</summary>
	public long FramesDropped { get; set; }
	/// <summary>The part of <see cref="FramesDropped"/> that the camera lost before the pipeline (its frame counter jumped: the camera, its link or its driver's buffers
	/// could not keep up); the rest found the buffer full.</summary>
	public long FramesLostByCamera { get; set; }
	/// <summary>How full the buffer is, 0 to 1.</summary>
	public double BufferUsage { get; set; }
	/// <summary>The fullest the buffer was since the last update (a few times a second), 0 to 1: a burst between two updates shows here, and 1 means
	/// frames were lost.</summary>
	[Unit("1")] public double BufferPeak { get; set; }
	/// <summary>The stages that take frames from the buffer with a queue of their own, and how they keep up: a stage whose queue is full holds frames
	/// of the buffer, and a full buffer loses frames.</summary>
	public List<PipelineStage> Pipeline { get; set; } = [];
	public long RecordingFrames { get; set; }
	public long RecordingDropped { get; set; }
	[Unit("MB/s")] public double RecordingRate { get; set; }
	/// <summary>The mean frame rate during the last recording (frames that arrived, also those the recording lost, over the time between the first and the
	/// last), set when it ends: frame n of a recording without its own frame times is at n / frame_rate_target, or n / this when the camera ran freely.</summary>
	[Unit("Hz")] public double RecordingFrameRate { get; set; }
	public ProcessingState Processing { get; set; } = new();
	public bool HasReference { get; set; }
	/// <summary>Views that analyses of other devices offer on this camera's frames (the <c>image</c> stream's <c>view</c> takes their names).</summary>
	public List<CameraView> Views { get; set; } = [];
	/// <summary>Overlays that analyses of other devices draw over this camera's picture (the <c>image</c> stream's <c>overlays</c> takes their names).</summary>
	public List<CameraOverlay> Overlays { get; set; } = [];
}

/// <summary>A view of an analysis attached to a camera (<see cref="IFrameView"/>).</summary>
public sealed class CameraView
{
	/// <summary>What the <c>image</c> stream's <c>view</c> takes: the id of the attaching device.</summary>
	public string Name { get; set; } = "";
	public string Title { get; set; } = "";
	/// <summary>The unit of the values.</summary>
	public string Unit { get; set; } = "";
	/// <summary>The device that attached it.</summary>
	public string Device { get; set; } = "";
}

/// <summary>An overlay of an analysis attached to a camera (<see cref="IFrameOverlay"/>).</summary>
public sealed class CameraOverlay
{
	public string Name { get; set; } = "";
	public string Title { get; set; } = "";
	public string Device { get; set; } = "";
}
