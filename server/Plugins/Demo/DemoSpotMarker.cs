using LabOrchestra.Sdk;
using LabOrchestra.Sdk.Imaging;

namespace LabOrchestra.Plugins.Demo;

/// <summary>An analysis of another device that draws over a camera's picture: a cross on the brightest pixel with its value (a demonstration of
/// <see cref="IFrameOverlay"/>). Its state has the spot, so a script can follow it too.</summary>
[Driver("demo_spot_marker", Title = "Demo spot marker", Category = "example", Description = "Marks the brightest pixel of a camera's picture (an overlay from another device).")]
public sealed class DemoSpotMarker : Device<DemoSpotMarker.Settings, DemoSpotMarker.Data>
{
	public sealed class Settings
	{
		[DeviceRef(Profiles.Camera)] public string Camera { get; set; } = "";
	}

	public sealed class Data
	{
		public int X { get; set; }
		public int Y { get; set; }
		public int Value { get; set; }
		public long Analysed { get; set; }
	}

	private (int X, int Y, int Value, long Analysed) _spot;

	public override async Task RunAsync(CancellationToken cancel)
	{
		using var attachment = LinkCamera(Options.Camera).Attach(format => new Marker(this, format));
		while (!cancel.IsCancellationRequested)
		{
			await Task.Delay(250, cancel);
			var spot = _spot;
			Update(s => (s.X, s.Y, s.Value, s.Analysed) = spot);
		}
	}

	private sealed class Marker(DemoSpotMarker device, FrameFormat format) : IFrameOverlay
	{
		private readonly int _saturated = (1 << format.BitDepth) - 1;
		private int _x, _y, _value;
		private long _analysed;

		public string OverlayTitle => "Brightest pixel";

		public void Analyse(Frame frame)
		{
			var pixels = frame.Pixels;
			var at = 0;
			for (var i = 1; i < pixels.Length; i++) if (pixels[i] > pixels[at]) at = i;
			(_x, _y, _value) = (at % frame.Width, at / frame.Width, pixels[at]);
			device._spot = (_x, _y, _value, ++_analysed);
		}

		public IReadOnlyList<Shape> Overlay()
		{
			var tone = _value >= _saturated ? Tone.Warn : Tone.Accent;
			return [Shape.Crosshair(_x + 0.5, _y + 0.5, 20) with { Tone = tone }, Shape.Text(_x + 12, _y + 12, _value.ToString()) with { Tone = tone }];
		}
	}
}
