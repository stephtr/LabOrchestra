using Microsoft.Extensions.Logging;
using LabOrchestra.Sdk;
using LabOrchestra.Sdk.Imaging;

namespace LabOrchestra.Plugins.Tracking;

/// <summary>
/// Tracks a bright particle on a camera's frames, as an oscilloscope of its position: one sample per frame, so the spectrum shows its motion (in an
/// optical trap, say) and a recording has every frame's values. Channels: <c>x</c> and <c>y</c> (pixels of the camera's region, from the upper left
/// pixel's centre), <c>max</c> (the brightest pixel near it), <c>sum</c> (of the pixels around it) and <c>found</c> (1 or 0; the others are NaN in a
/// recording for a frame without the particle). It marks the particle on the camera's picture.
/// <para>The spot is found as with OpenCV's GaussianBlur (11 x 11), threshold and contours: the blurred frame above <c>threshold</c>, the
/// brightest connected area of it (the highest blurred value; the larger one when equal) between <c>min_area</c> and <c>max_area</c> pixels, and its centre, each pixel weighted by how far it is above the
/// threshold (so the position follows the particle below a pixel). The camera needs a known frame rate (a fixed one, or
/// the rate a free-running camera reports): the sample rate.</para>
/// </summary>
[Driver("particle_tracker", Title = "Particle tracker", Category = "imaging", Description = "Tracks a bright particle on a camera's frames: its position and brightness as an oscilloscope, one sample per frame.")]
public sealed class ParticleTracker : CameraScopeBase<ParticleTracker.Settings, ParticleTracker.Data>
{
	public sealed class Settings : CameraScopeOptions
	{
		public Settings() => ChannelNames = ["x", "y", "max", "sum", "found"];

		/// <summary>Pixels whose blurred value is above this count belong to a spot (counts of the camera).</summary>
		public double Threshold { get; set; } = 40;
		/// <summary>A spot smaller than this (pixels, excluded) is not the particle.</summary>
		public double MinArea { get; set; } = 5;
		/// <summary>A spot larger than this (pixels, excluded) is not the particle.</summary>
		public double MaxArea { get; set; } = 2000;
		/// <summary>The smallest radius the particle is marked with (pixels); larger spots get the radius of a disc of their area.</summary>
		public double Radius { get; set; } = 3;
	}

	public sealed class Data : CameraScopeState
	{
		/// <summary>The threshold in use (counts); <c>set_threshold</c> changes it while it runs.</summary>
		public double Threshold { get; set; }
		public double MinArea { get; set; }
		public double MaxArea { get; set; }
		[Unit("px")] public double Radius { get; set; }
	}

	private volatile Limits _limits = new(40, 5, 2000, 3);
	private sealed record Limits(double Threshold, double MinArea, double MaxArea, double Radius);

	protected override IReadOnlyList<string> ChannelUnits { get; } = ["px", "px", "counts", "counts", "1"];

	public override async Task ConnectAsync(CancellationToken cancel)
	{
		await base.ConnectAsync(cancel);
		Apply(FromOptions);
		if (SpotFinder.SimdProblem is { } problem) Log.LogWarning("{Problem}: the tracker uses the scalar code, correct but several times slower", problem);
	}

	protected override (double Offset, double Range) Scale(int channel, FrameFormat format)
	{
		var full = Math.Pow(2, format.BitDepth);
		var reach = 2 * (Math.Max(2, Math.Round(_limits.Radius) + 2)) + 1; // the square that max and sum are taken over, at the smallest radius
		return channel switch
		{
			0 => (format.Width / 2.0, format.Width / 2.0),
			1 => (format.Height / 2.0, format.Height / 2.0),
			2 => (full / 2, full / 2),
			3 => (reach * reach * full / 2, reach * reach * full / 2),
			_ => (0.5, 1), // found: 0 or 1, inside the axis (at its edge the level meter would say it clips)
		};
	}

	protected override IFrameSignal CreateSignal(FrameFormat format) => new Tracker(this, new SpotFinder(format.Width, format.Height, format.BitDepth));

	/// <summary>Sets the threshold (counts of the camera; the blurred pixels above it belong to a spot), from the next frame on.</summary>
	[Action]
	public void SetThreshold(double threshold)
	{
		if (!(threshold >= 0) || double.IsInfinity(threshold)) throw new ArgumentException("The threshold must be 0 or more");
		Apply(_limits with { Threshold = threshold });
	}

	/// <summary>Sets the area a spot must have to be the particle (pixels; both limits excluded), from the next frame on.</summary>
	[Action]
	public void SetArea(double minArea, double maxArea)
	{
		if (!(minArea >= 0 && maxArea > minArea)) throw new ArgumentException("The area needs 0 <= min_area < max_area");
		Apply(_limits with { MinArea = minArea, MaxArea = maxArea });
	}

	/// <summary>Sets the smallest radius the particle is marked with (pixels).</summary>
	[Action]
	public void SetRadius(double radius)
	{
		if (!(radius > 0) || double.IsInfinity(radius)) throw new ArgumentException("The radius must be positive");
		Apply(_limits with { Radius = radius });
	}

	private void Apply(Limits limits)
	{
		_limits = limits;
		Update(s => (s.Threshold, s.MinArea, s.MaxArea, s.Radius) = (limits.Threshold, limits.MinArea, limits.MaxArea, limits.Radius));
	}

	// the limits set by the actions survive a restart, with the oscilloscope's own settings, but only while the options are those they were set under:
	// a limit changed in the options since wins (LoadSettings runs after ConnectAsync, so it would otherwise put back the old value)
	private sealed record Saved(object? Scope, double Threshold, double MinArea, double MaxArea, double Radius, Limits Options);

	private Limits FromOptions => new(Options.Threshold, Options.MinArea, Options.MaxArea, Options.Radius);

	public override object? SaveSettings() => new Saved(base.SaveSettings(), _limits.Threshold, _limits.MinArea, _limits.MaxArea, _limits.Radius, FromOptions);

	public override void LoadSettings(System.Text.Json.JsonElement saved)
	{
		if (saved.TryGetProperty("scope", out var scope) && scope.ValueKind == System.Text.Json.JsonValueKind.Object) base.LoadSettings(scope);
		var options = FromOptions;
		saved.TryGetProperty("options", out var under); // missing in settings saved before: the options win
		double Get(string name, double option)
			=> under.ValueKind == System.Text.Json.JsonValueKind.Object && under.TryGetProperty(name, out var o) && o.ValueKind == System.Text.Json.JsonValueKind.Number && o.GetDouble() == option
				&& saved.TryGetProperty(name, out var v) && v.ValueKind == System.Text.Json.JsonValueKind.Number ? v.GetDouble() : option;
		Apply(new Limits(Get("threshold", options.Threshold), Get("min_area", options.MinArea), Get("max_area", options.MaxArea), Get("radius", options.Radius)));
	}

	/// <summary>Runs on the measurement's thread: finds the spot, writes its values, and draws it.</summary>
	private sealed class Tracker(ParticleTracker device, SpotFinder finder) : IFrameSignal
	{
		private Spot? _last;

		public void Measure(Frame frame, Span<float> values)
		{
			var limits = device._limits;
			_last = finder.Find(frame.Pixels, limits.Threshold, limits.MinArea, limits.MaxArea, limits.Radius);
			if (_last is { } spot) (values[0], values[1], values[2], values[3], values[4]) = ((float)spot.X, (float)spot.Y, spot.Max, spot.Sum, 1);
			else values[4] = 0; // the others stay NaN: nothing was found
		}

		public string OverlayTitle => "Particle";

		// pixel centres are at index + 0.5 in the picture's coordinates
		public IReadOnlyList<Shape> Overlay() => _last is { } p
			? [Shape.Ellipse(p.X + 0.5, p.Y + 0.5, p.Radius, p.Radius) with { Tone = Tone.Good }, Shape.Crosshair(p.X + 0.5, p.Y + 0.5, 4) with { Tone = Tone.Good }]
			: [];
	}
}
