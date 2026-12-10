using System.Collections;

namespace LabOrchestra.Sdk.Imaging;

/// <summary>What one client asked for (the parameters of its subscription to the <c>image</c> stream).</summary>
public sealed class ImageRequest
{
	/// <summary>Which part of the sensor, in sensor pixels (x, y, width, height); null: all of it.</summary>
	public (int X, int Y, int Width, int Height)? Region { get; init; }
	/// <summary>The most pixels the client can show (canvas size times the device pixel ratio); the server bins to fit.</summary>
	public int MaxWidth { get; init; } = 1280;
	public int MaxHeight { get; init; } = 1024;
	/// <summary>The raw values that become black and white; null: the smallest and largest value of the region (auto).</summary>
	public (double Low, double High)? Levels { get; init; }
	/// <summary>Saturated pixels become 255 and everything else is capped at 254, so that the client can colour them.</summary>
	public bool MarkSaturated { get; init; }
	/// <summary>16: the exact values of the region as unsigned 16-bit numbers (a small region: pixel values, scripts) instead of 8-bit grey.</summary>
	public int Depth { get; init; } = 8;
	public string View { get; init; } = "raw";

	public ImageRequest WithView(string view) => new()
	{
		Region = Region, MaxWidth = MaxWidth, MaxHeight = MaxHeight, Levels = Levels, MarkSaturated = MarkSaturated, Depth = Depth, View = view,
	};

	public ImageRequest WithLevels(double low, double high) => new()
	{
		Region = Region, MaxWidth = MaxWidth, MaxHeight = MaxHeight, Levels = (low, high), MarkSaturated = MarkSaturated, Depth = Depth, View = View,
	};

	public static ImageRequest From(IReadOnlyDictionary<string, object?> p)
	{
		(int, int, int, int)? region = null;
		if (p.TryGetValue("region", out var r) && r is IEnumerable items and not string)
		{
			var v = items.Cast<object?>().Select(Convert.ToDouble).Select(d => (int)Math.Round(d)).ToArray();
			if (v.Length == 4) region = (v[0], v[1], v[2], v[3]);
		}
		(double, double)? levels = null;
		if (p.TryGetValue("levels", out var l) && l is IEnumerable pair and not string)
		{
			var v = pair.Cast<object?>().Select(Convert.ToDouble).ToArray();
			if (v.Length == 2) levels = (v[0], v[1]);
		}
		return new ImageRequest
		{
			Region = region, Levels = levels,
			MaxWidth = (int)Math.Clamp(Number(p, "max_width", 1280), 1, 16384),
			MaxHeight = (int)Math.Clamp(Number(p, "max_height", 1024), 1, 16384),
			MarkSaturated = p.TryGetValue("mark_saturated", out var m) && m is true,
			Depth = Number(p, "depth", 8) >= 16 ? 16 : 8,
			View = p.TryGetValue("view", out var view) && view is string name ? name : "raw",
		};
	}

	private static double Number(IReadOnlyDictionary<string, object?> p, string key, double fallback) =>
		p.TryGetValue(key, out var v) && v is not null && v is not string ? Convert.ToDouble(v) : fallback;
}

/// <summary>The image a client gets: the bytes and what a viewer needs to interpret them.</summary>
public sealed record RenderedImage(byte[] Data, Dictionary<string, object?> Meta);

/// <summary>Turns raw frames into what is sent to a browser: a region of the sensor, binned to the size of the canvas, the raw values mapped to 8 bits
/// by the levels the client chose (no encoding: JPEG would only add latency, and the pixels of a camera are not photographs). Works on one frame at a time and
/// is called per client when that client can take a new frame, so a slow client costs nothing.</summary>
public static unsafe class ImageRenderer
{
	public const long MaxExactPixels = 1 << 20;

	/// <summary>Renders <paramref name="pixels"/> (<paramref name="width"/> by <paramref name="height"/> values) as the request says.</summary>
	/// <param name="pixels">The values, row by row.</param>
	/// <param name="width">The width of the values in pixels.</param>
	/// <param name="height">The height of the values in pixels.</param>
	/// <param name="bitDepth">The significant bits of a value (a value of all ones is saturated).</param>
	/// <param name="request">What the client asked for.</param>
	/// <param name="offset">For results of the processing stage (differences, contrasts), which can be negative: the stored value that means zero.</param>
	/// <param name="scale">... and how many stored steps make one unit. The levels of the request, and the minimum, maximum and mean of the result, are in units
	/// (stored value = offset + unit * scale). With a scale other than 1, or an offset, no pixel is marked as saturated, and automatic levels are symmetric around zero.</param>
	public static RenderedImage Render(ushort* pixels, int width, int height, int bitDepth, ImageRequest request, double offset = 0, double scale = 1)
	{
		var derived = offset != 0 || scale != 1;
		var (x0, y0, w, h) = Clip(request.Region, width, height);
		var saturation = derived ? int.MaxValue : (1 << bitDepth) - 1;
		var stats = Measure(pixels, width, x0, y0, w, h, saturation, out var fine);
		double Unit(double stored) => (stored - offset) / scale;
		var meta = new Dictionary<string, object?>
		{
			["view"] = request.View, ["bit_depth"] = bitDepth, ["min"] = derived ? Unit(stats.Min) : (int)stats.Min, ["max"] = derived ? Unit(stats.Max) : (int)stats.Max,
			["mean"] = Unit(stats.Mean), ["saturated"] = stats.Saturated, ["sensor_width"] = width, ["sensor_height"] = height,
		};
		if (derived) { meta["offset"] = offset; meta["scale"] = scale; }
		// the distribution of the values, for choosing the levels on it: 256 bins over a fixed range (the whole range of the sensor, or +-4096 steps around zero of a
		// difference), so that the picture of it does not move; counted in the same pass as the minimum and maximum
		var (histogram, from, to) = Collapse(fine, derived, bitDepth, offset);
		meta["histogram"] = histogram; meta["histogram_min"] = Unit(from); meta["histogram_max"] = Unit(to);
		if (request.Depth == 16)
		{
			if ((long)w * h > MaxExactPixels) h = (int)(MaxExactPixels / w);
			var exact = new byte[w * h * sizeof(ushort)];
			for (var y = 0; y < h; y++)
				new ReadOnlySpan<byte>(pixels + (long)(y0 + y) * width + x0, w * sizeof(ushort)).CopyTo(exact.AsSpan(y * w * sizeof(ushort)));
			meta["width"] = w; meta["height"] = h; meta["region"] = new List<object?> { x0, y0, w, h }; meta["binning"] = 1; meta["depth"] = 16;
			return new RenderedImage(exact, meta);
		}
		var bin = Math.Max(1, Math.Max((w + request.MaxWidth - 1) / request.MaxWidth, (h + request.MaxHeight - 1) / request.MaxHeight));
		var ow = Math.Max(1, w / bin);
		var oh = Math.Max(1, h / bin);
		var span = Math.Max(Math.Abs(Unit(stats.Min)), Math.Abs(Unit(stats.Max)));
		var (low, high) = request.Levels ?? (derived ? (-span, span) : (stats.Min, stats.Max));
		if (!(high > low)) high = low + (derived ? 1.0 / scale : 1);
		var lut = BuildTable(saturation, offset + low * scale, offset + high * scale, request.MarkSaturated && !derived);
		var data = new byte[ow * oh];
		if (bin == 1)
		{
			for (var y = 0; y < oh; y++)
			{
				var row = pixels + (long)(y0 + y) * width + x0;
				var output = data.AsSpan(y * ow, ow);
				for (var x = 0; x < ow; x++) output[x] = lut[row[x]];
			}
		}
		else
		{
			// a bin is the mean of its pixels; with marking, a bin that holds a saturated pixel is marked (the mean of a small bright spot is not saturated, and it
			// would vanish as soon as the picture is shown smaller than the image)
			var area = bin * bin;
			var mark = request.MarkSaturated && !derived;
			for (var y = 0; y < oh; y++)
			{
				var output = data.AsSpan(y * ow, ow);
				for (var x = 0; x < ow; x++)
				{
					uint sum = 0;
					var top = 0;
					for (var j = 0; j < bin; j++)
					{
						var row = pixels + (long)(y0 + y * bin + j) * width + x0 + x * bin;
						for (var i = 0; i < bin; i++) { sum += row[i]; if (row[i] > top) top = row[i]; }
					}
					output[x] = mark && top >= saturation ? (byte)255 : lut[(int)(sum / (uint)area)];
				}
			}
		}
		meta["width"] = ow; meta["height"] = oh; meta["region"] = new List<object?> { x0, y0, ow * bin, oh * bin }; meta["binning"] = bin;
		meta["low"] = low; meta["high"] = high; meta["depth"] = 8;
		return new RenderedImage(data, meta);
	}

	/// <summary>The smallest and largest value of a region in units (see <c>Render</c>), e.g. to smooth automatic levels over time.</summary>
	public static (double Min, double Max) Range(ushort* pixels, int width, int height, ImageRequest request, double offset = 0, double scale = 1)
	{
		var (x0, y0, w, h) = Clip(request.Region, width, height);
		var stats = Measure(pixels, width, x0, y0, w, h, int.MaxValue, out _);
		return ((stats.Min - offset) / scale, (stats.Max - offset) / scale);
	}

	public static (int X, int Y, int Width, int Height) Clip((int X, int Y, int Width, int Height)? region, int width, int height)
	{
		var (x, y, w, h) = region ?? (0, 0, width, height);
		x = Math.Clamp(x, 0, width - 1);
		y = Math.Clamp(y, 0, height - 1);
		w = Math.Clamp(w, 1, width - x);
		h = Math.Clamp(h, 1, height - y);
		return (x, y, w, h);
	}

	/// <summary>The value -> grey table: a straight line between the levels. With <paramref name="markSaturated"/> the saturated value is 255 and no other is.</summary>
	public static byte[] BuildTable(int saturation, double low, double high, bool markSaturated)
	{
		var table = new byte[ushort.MaxValue + 1]; // any 16-bit value is safe to look up, whatever the driver delivers
		var scale = 255.0 / (high - low);
		var top = markSaturated ? 254 : 255;
		for (var v = 0; v < table.Length; v++) table[v] = markSaturated && v >= saturation ? (byte)255 : (byte)Math.Clamp((int)((v - low) * scale + 0.5), 0, top);
		return table;
	}

	/// <summary>The fine bins (a value shifted right by 4 for a result of the processing stage, by bits - 12 for raw ones) added up to 256 bins over a fixed range
	/// (stored values; a value outside lands in the first or last bin).</summary>
	private static (List<object?> Counts, double From, double To) Collapse(int[] fine, bool derived, int bitDepth, double offset)
	{
		var counts = new long[256];
		double from, to;
		if (derived)
		{
			(from, to) = (offset - 4096, offset + 4096);
			var start = (int)(from / 16);
			for (var i = 0; i < 4096; i++) counts[Math.Clamp((i - start) * 256 / 512, 0, 255)] += fine[i];
		}
		else
		{
			(from, to) = (0, (1 << bitDepth) - 1);
			var bins = 1 << Math.Min(bitDepth, 12);
			for (var i = 0; i < bins; i++) counts[i * 256 / bins] += fine[i];
		}
		return (counts.Select(c => (object?)(int)Math.Min(c, int.MaxValue)).ToList(), from, to);
	}

	private static int BitDepthOf(int saturation) => 32 - System.Numerics.BitOperations.LeadingZeroCount((uint)saturation);

	private readonly record struct Stats(ushort Min, ushort Max, double Mean, long Saturated);

	private static Stats Measure(ushort* pixels, int stride, int x0, int y0, int w, int h, int saturation, out int[] fine)
	{
		fine = new int[4097];
		var shift = saturation == int.MaxValue ? 4 : Math.Max(0, BitDepthOf(saturation) - 12);
		ushort min = ushort.MaxValue, max = 0;
		ulong sum = 0;
		long saturated = 0;
		for (var y = 0; y < h; y++)
		{
			var row = pixels + (long)(y0 + y) * stride + x0;
			for (var x = 0; x < w; x++)
			{
				var v = row[x];
				if (v < min) min = v;
				if (v > max) max = v;
				sum += v;
				fine[v >> shift]++;
				if (v >= saturation) saturated++;
			}
		}
		return new Stats(min, max, (double)sum / ((long)w * h), saturated);
	}
}
