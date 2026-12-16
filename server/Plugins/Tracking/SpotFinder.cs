using System.Numerics;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Runtime.Intrinsics;
using System.Runtime.Intrinsics.Arm;
using System.Runtime.Intrinsics.X86;

namespace LabOrchestra.Plugins.Tracking;

/// <summary>What <see cref="SpotFinder"/> found on a frame: the centre weighted by brightness (pixels of the frame, from the upper left pixel's centre), the radius, and the
/// brightest pixel and the sum of a square around it, from the raw frame.</summary>
public readonly record struct Spot(double X, double Y, double Radius, int Area, int Max, long Sum);

/// <summary>
/// Finds the brightest spot on a frame (among those with a fitting area) as OpenCV would with GaussianBlur (11 x 11, sigma 0, border reflect 101), threshold and findContours (the
/// area here counts pixels, not the polygon's area), and its centre weighted by how far each of its blurred pixels is above the threshold (not the
/// moments of the outline), in plain C# with SIMD and no allocations per frame. The blur
/// runs on 16-bit lanes, twice as many as floats: a frame of at most 8 significant bits in fixed point with weights summing to 256 (as OpenCV rounds
/// an 8-bit blur, exact), a deeper one scaled to 14 bits (a 12-bit value times 4; a 16-bit one loses its lowest 2 bits) with weights as fractions of
/// 2^15 and a multiplication that rounds (SQRDMULH on ARM, PMULHRSW on x86): steps of a quarter count, far below a camera's noise, and the same
/// scale for every frame (an earlier mapping onto 8 bits between each frame's minimum and maximum made the position scatter up to 1.7 times more).
/// Max and sum come from the raw frame. One instance per frame size; not thread-safe. The loops are compiled optimised at their first call (AggressiveOptimization): .NET first compiles a method without
/// optimisation, where SIMD code is many times slower, and the first frames of every start fell behind a camera at 400 fps.
/// </summary>
public sealed class SpotFinder
{
	private const int K = 11, R = K / 2;
	private readonly int _w, _h;
	private readonly bool _deep;
	private readonly ushort[] _ki = new ushort[R + 1];
	private readonly Vector<ushort>[] _weights;
	// deeper frames: the weights as fractions of 2^15 (summing to 32760, so that a sum of two blurred 14-bit values never passes 32767), the shift
	// to 14 bits (negative: to the right), and whether the SIMD instructions are used (they are checked against the scalar code once per process)
	private readonly short[] _kq = new short[R + 1];
	private readonly int _shift;
	private readonly bool _simd;
	// padded frame (R reflected pixels on every side), the horizontal pass, the blurred frame (8-bit values, or 14-bit ones of a deeper frame)
	private readonly ushort[] _padI, _horI, _blurI;
	private readonly int[] _label, _parent, _count, _peak;
	private readonly long[] _sw, _sx, _sy; // per spot: the sum of its weights and of weight x position

	/// <summary>Why the SIMD instructions are not used (they gave other results than the scalar code on a test frame), or null: the tracker
	/// then runs on the scalar code, correct but several times slower.</summary>
	public static string? SimdProblem => s_simdProblem.Value;
	private static readonly Lazy<string?> s_simdProblem = new(CheckSimd);

	public SpotFinder(int width, int height, int bitDepth) : this(width, height, bitDepth, SimdProblem is null) { }

	private SpotFinder(int width, int height, int bitDepth, bool simd)
	{
		(_w, _h, _deep, _simd) = (width, height, bitDepth > 8, simd);
		_shift = 14 - Math.Clamp(bitDepth, 9, 16);
		var sigma = 0.3 * ((K - 1) * 0.5 - 1) + 0.8; // OpenCV's sigma for this size when it is given as 0
		double total = 0;
		var full = new double[K];
		for (var i = 0; i < K; i++) total += full[i] = Math.Exp(-(i - R) * (i - R) / (2 * sigma * sigma));
		for (var i = 0; i < R; i++) _ki[i] = (ushort)Math.Round(full[i] / total * 256);
		_ki[R] = (ushort)(256 - 2 * _ki[..R].Sum(v => v));
		_weights = [.. _ki.Select(w => new Vector<ushort>(w))];
		for (var i = 0; i < R; i++) _kq[i] = (short)Math.Round(full[i] / total * 32760);
		_kq[R] = (short)(32760 - 2 * _kq[..R].Sum(v => v));
		var (pw, ph) = (_w + 2 * R, _h + 2 * R);
		(_padI, _horI, _blurI) = (new ushort[pw * ph + Vector<ushort>.Count], new ushort[_w * ph], new ushort[_w * _h]);
		_label = new int[_w * _h];
		var most = _w * _h / 2 + 2; // a labelled pixel per two at most, with 8 neighbours
		(_parent, _count, _peak, _sw, _sx, _sy) = (new int[most], new int[most], new int[most], new long[most], new long[most], new long[most]);
	}

	/// <summary>The largest spot whose blurred pixels are above <paramref name="threshold"/> (counts of the frame) and whose area is between
	/// <paramref name="minArea"/> and <paramref name="maxArea"/> pixels (both excluded), or null. The radius is that of a disc of its area, at least
	/// <paramref name="minRadius"/>; max and sum are taken over a square of ±(radius + 2) pixels around the centre.</summary>
	[MethodImpl(MethodImplOptions.AggressiveOptimization)]
	public Spot? Find(ReadOnlySpan<ushort> frame, double threshold, double minArea, double maxArea, double minRadius)
	{
		if (frame.Length != _w * _h) throw new ArgumentException($"The frame has {frame.Length} pixels, not {_w} x {_h}");
		// OpenCV rounds the blur to whole counts, then takes what is above the threshold: a whole count b > t is b > floor(t)
		var aboveI = (int)Math.Clamp(Math.Floor(threshold), -1, 65535);
		if (_deep)
		{
			aboveI = (int)Math.Clamp(Math.Floor(threshold * Math.Pow(2, _shift)), -1, 65535); // the threshold on the scale of the blurred values
			BlurDeep(frame);
		}
		else BlurFixed(frame);
		var next = 1;
		for (var y = 0; y < _h; y++)
			for (var x = 0; x < _w; x++)
			{
				var p = y * _w + x;
				if (_blurI[p] <= aboveI) { _label[p] = 0; continue; }
				var l = 0;
				Join(ref l, x > 0 ? _label[p - 1] : 0);
				if (y > 0)
				{
					Join(ref l, x > 0 ? _label[p - _w - 1] : 0);
					Join(ref l, _label[p - _w]);
					Join(ref l, x < _w - 1 ? _label[p - _w + 1] : 0);
				}
				if (l == 0)
				{
					if (next >= _parent.Length) return null;
					l = next;
					_parent[next++] = l;
				}
				_label[p] = l;
			}
		if (next == 1) return null;
		for (var i = 1; i < next; i++) (_count[i], _peak[i], _sw[i], _sx[i], _sy[i]) = (0, 0, 0, 0, 0);
		// each pixel weighs how far its blurred value is above the threshold: the weight goes to zero at the spot's edge, so a pixel that crosses the
		// threshold moves the centre by almost nothing, and the centre follows the particle below a pixel (an unweighted centre, or the moments of the
		// outline as cv2.moments of a contour, moves only when a pixel enters or leaves the spot: a still particle gave a constant position)
		for (var y = 0; y < _h; y++)
			for (var x = 0; x < _w; x++)
				if (_label[y * _w + x] is var l and not 0)
				{
					var root = Root(l);
					int value = _blurI[y * _w + x];
					long weight = value - aboveI;
					_count[root]++;
					if (value > _peak[root]) _peak[root] = value;
					_sw[root] += weight;
					_sx[root] += weight * x;
					_sy[root] += weight * y;
				}
		// the spot is the brightest one (the highest blurred value) of those whose area fits, the larger one when two are equally bright: a particle is
		// the brightest thing on a frame, while the bright fringes of a background in the same frame are larger but not as bright (the largest spot
		// took a piece of a fringe for the particle, or, when it was larger than maxArea, found nothing at all)
		var best = 0;
		for (var i = 1; i < next; i++)
		{
			if (_count[i] == 0 || !(minArea < _count[i] && _count[i] < maxArea)) continue;
			if (best == 0 || _peak[i] > _peak[best] || (_peak[i] == _peak[best] && _count[i] > _count[best])) best = i;
		}
		if (best == 0) return null;
		var area = _count[best];
		double cx = (double)_sx[best] / _sw[best], cy = (double)_sy[best] / _sw[best];
		var radius = Math.Max(Math.Sqrt(area / Math.PI), minRadius);
		var reach = Math.Max(2, (int)Math.Round(radius) + 2);
		int y0 = Math.Max(0, (int)cy - reach), y1 = Math.Min(_h, (int)cy + reach + 1), x0 = Math.Max(0, (int)cx - reach), x1 = Math.Min(_w, (int)cx + reach + 1);
		var max = 0;
		long sum = 0;
		for (var y = y0; y < y1; y++)
			foreach (var v in frame.Slice(y * _w + x0, x1 - x0)) { if (v > max) max = v; sum += v; }
		return new Spot(cx, cy, radius, area, max, sum);
	}

	private void Join(ref int label, int neighbour)
	{
		if (neighbour == 0) return;
		var a = Root(neighbour);
		if (label == 0) { label = a; return; }
		if (a == label) return;
		_parent[Math.Max(a, label)] = Math.Min(a, label);
		label = Math.Min(a, label);
	}

	private int Root(int a)
	{
		while (_parent[a] != a) a = _parent[a] = _parent[_parent[a]];
		return a;
	}

	private static int Reflect(int i, int n) => n == 1 ? 0 : Math.Clamp(i < 0 ? -i : i >= n ? 2 * n - 2 - i : i, 0, n - 1); // BORDER_REFLECT_101, OpenCV's default

	/// <summary>The frame with R reflected pixels on every side, so that neither pass has edges.</summary>
	[MethodImpl(MethodImplOptions.AggressiveOptimization)]
	private void Pad(ReadOnlySpan<ushort> frame, ushort[] pad)
	{
		var pw = _w + 2 * R;
		for (var y = -R; y < _h + R; y++)
		{
			var source = frame.Slice(Reflect(y, _h) * _w, _w);
			var row = pad.AsSpan((y + R) * pw, pw);
			source.CopyTo(row[R..]);
			for (var x = 1; x <= R; x++) (row[R - x], row[R + _w - 1 + x]) = (source[Reflect(-x, _w)], source[Reflect(_w - 1 + x, _w)]);
		}
	}

	/// <summary>A deeper frame: padded, scaled to 14 bits, blurred with rounded 16-bit multiplications (see the class).</summary>
	[MethodImpl(MethodImplOptions.AggressiveOptimization)]
	private void BlurDeep(ReadOnlySpan<ushort> frame)
	{
		var pw = _w + 2 * R;
		Pad(frame, _padI);
		var all = _padI.AsSpan(0, pw * (_h + 2 * R));
		var lanes = Vector<ushort>.Count;
		var i = 0;
		if (_shift >= 0)
		{
			for (; i + lanes <= all.Length; i += lanes) Vector.ShiftLeft(new Vector<ushort>(all[i..]), _shift).CopyTo(all[i..]);
			for (; i < all.Length; i++) all[i] = (ushort)(all[i] << _shift);
		}
		else
		{
			for (; i + lanes <= all.Length; i += lanes) Vector.ShiftRightLogical(new Vector<ushort>(all[i..]), -_shift).CopyTo(all[i..]);
			for (; i < all.Length; i++) all[i] = (ushort)(all[i] >> -_shift);
		}
		for (var y = 0; y < _h + 2 * R; y++) PassQ(_padI, y * pw, 1, _horI, y * _w); // horizontal: neighbours one apart
		for (var y = 0; y < _h; y++) PassQ(_horI, y * _w, _w, _blurI, y * _w); // vertical: neighbours a row apart
	}

	/// <summary>One pass of the blur over a row of <see cref="_w"/> values: the 11 neighbours <paramref name="step"/> apart from
	/// <paramref name="from"/> on, weighted, into <paramref name="into"/> at <paramref name="at"/>. The kernel is symmetric: 6 multiplications.</summary>
	[MethodImpl(MethodImplOptions.AggressiveOptimization)]
	private void PassQ(ushort[] source, int from, int step, ushort[] into, int at)
	{
		ref var dst = ref MemoryMarshal.GetArrayDataReference(into);
		var k = _kq;
		var x = 0;
		if (_simd && Avx2.IsSupported)
		{
			var (w0, w1, w2, w3, w4, w5) = (Vector256.Create(k[0]), Vector256.Create(k[1]), Vector256.Create(k[2]), Vector256.Create(k[3]), Vector256.Create(k[4]), Vector256.Create(k[5]));
			for (; x + 16 <= _w; x += 16)
			{
				var c = from + x;
				var a = Avx2.MultiplyHighRoundScale(L(c + 5 * step), w5) + Avx2.MultiplyHighRoundScale(L(c + 4 * step) + L(c + 6 * step), w4)
					+ Avx2.MultiplyHighRoundScale(L(c + 3 * step) + L(c + 7 * step), w3) + Avx2.MultiplyHighRoundScale(L(c + 2 * step) + L(c + 8 * step), w2)
					+ Avx2.MultiplyHighRoundScale(L(c + step) + L(c + 9 * step), w1) + Avx2.MultiplyHighRoundScale(L(c) + L(c + 10 * step), w0);
				a.AsUInt16().StoreUnsafe(ref dst, (nuint)(at + x));
			}
			Vector256<short> L(int i) => Vector256.LoadUnsafe(ref MemoryMarshal.GetArrayDataReference(source), (nuint)i).AsInt16();
		}
		if (_simd && (AdvSimd.IsSupported || Ssse3.IsSupported))
		{
			var (w0, w1, w2, w3, w4, w5) = (Vector128.Create(k[0]), Vector128.Create(k[1]), Vector128.Create(k[2]), Vector128.Create(k[3]), Vector128.Create(k[4]), Vector128.Create(k[5]));
			for (; x + 8 <= _w; x += 8)
			{
				var c = from + x;
				var a = M(L(c + 5 * step), w5) + M(L(c + 4 * step) + L(c + 6 * step), w4) + M(L(c + 3 * step) + L(c + 7 * step), w3)
					+ M(L(c + 2 * step) + L(c + 8 * step), w2) + M(L(c + step) + L(c + 9 * step), w1) + M(L(c) + L(c + 10 * step), w0);
				a.AsUInt16().StoreUnsafe(ref dst, (nuint)(at + x));
			}
			Vector128<short> L(int i) => Vector128.LoadUnsafe(ref MemoryMarshal.GetArrayDataReference(source), (nuint)i).AsInt16();
			// round(a x w / 2^15) in each lane: the same on both
			static Vector128<short> M(Vector128<short> a, Vector128<short> w) => AdvSimd.IsSupported ? AdvSimd.MultiplyRoundedDoublingSaturateHigh(a, w) : Ssse3.MultiplyHighRoundScale(a, w);
		}
		for (; x < _w; x++)
		{
			var c = from + x;
			var a = Q(source[c + 5 * step], k[5]);
			for (var i = 0; i < R; i++) a += Q(source[c + i * step] + source[c + (K - 1 - i) * step], k[i]);
			into[at + x] = (ushort)a;
		}
		static int Q(int a, int w) => (a * w + 16384) >> 15;
	}

	/// <summary>Whether the SIMD passes give exactly what the scalar code gives, on a frame of noise with spots (an odd size, so that the scalar ends are
	/// used too): null if so, else why not.</summary>
	private static string? CheckSimd()
	{
		if (!Avx2.IsSupported && !Ssse3.IsSupported && !AdvSimd.IsSupported) return "This processor has none of the SIMD instructions used (AVX2, SSSE3, NEON)";
		const int w = 83, h = 41;
		var random = new Random(7);
		var frame = new ushort[w * h];
		for (var i = 0; i < frame.Length; i++) frame[i] = (ushort)random.Next(4096);
		frame[20 * w + 40] = 4095;
		foreach (var bits in new[] { 12, 16 })
		{
			var (fast, plain) = (new SpotFinder(w, h, bits, true), new SpotFinder(w, h, bits, false));
			fast.BlurDeep(frame);
			plain.BlurDeep(frame);
			if (!fast._blurI.AsSpan().SequenceEqual(plain._blurI)) return $"The SIMD blur differs from the scalar one ({(Avx2.IsSupported ? "AVX2" : Ssse3.IsSupported ? "SSSE3" : "NEON")}, {bits} bit)";
		}
		return null;
	}

	/// <summary>8-bit values in 16-bit lanes: at most 255 x 256 = 65280 per pass, rounded back to 8 bits after each (twice as many lanes as floats).</summary>
	[MethodImpl(MethodImplOptions.AggressiveOptimization)]
	private void BlurFixed(ReadOnlySpan<ushort> frame)
	{
		var pw = _w + 2 * R;
		Pad(frame, _padI);
		var k = _ki;
		var lanes = Vector<ushort>.Count;
		var half = new Vector<ushort>(128);
		var (w0, w1, w2, w3, w4, w5) = (_weights[0], _weights[1], _weights[2], _weights[3], _weights[4], _weights[5]);
		for (var y = 0; y < _h + 2 * R; y++)
		{
			var b = y * pw;
			var x = 0;
			for (; x + lanes <= _w; x += lanes)
			{
				var c = b + x;
				var a = V(c + 5) * w5 + (V(c + 4) + V(c + 6)) * w4 + (V(c + 3) + V(c + 7)) * w3 + (V(c + 2) + V(c + 8)) * w2 + (V(c + 1) + V(c + 9)) * w1 + (V(c) + V(c + 10)) * w0;
				Vector.ShiftRightLogical(a + half, 8).CopyTo(_horI, y * _w + x);
			}
			for (; x < _w; x++)
			{
				var a = _padI[b + x + R] * k[R];
				for (var i = 0; i < R; i++) a += (_padI[b + x + i] + _padI[b + x + K - 1 - i]) * k[i];
				_horI[y * _w + x] = (ushort)((a + 128) >> 8);
			}
		}
		for (var y = 0; y < _h; y++)
		{
			var x = 0;
			for (; x + lanes <= _w; x += lanes)
			{
				var a = H(y + 5, x) * w5 + (H(y + 4, x) + H(y + 6, x)) * w4 + (H(y + 3, x) + H(y + 7, x)) * w3 + (H(y + 2, x) + H(y + 8, x)) * w2 + (H(y + 1, x) + H(y + 9, x)) * w1 + (H(y, x) + H(y + 10, x)) * w0;
				Vector.ShiftRightLogical(a + half, 8).CopyTo(_blurI, y * _w + x);
			}
			for (; x < _w; x++)
			{
				var a = _horI[(y + R) * _w + x] * k[R];
				for (var i = 0; i < R; i++) a += (_horI[(y + i) * _w + x] + _horI[(y + K - 1 - i) * _w + x]) * k[i];
				_blurI[y * _w + x] = (ushort)((a + 128) >> 8);
			}
		}
		Vector<ushort> V(int at) => new(_padI, at);
		Vector<ushort> H(int row, int x) => new(_horI, row * _w + x);
	}
}
