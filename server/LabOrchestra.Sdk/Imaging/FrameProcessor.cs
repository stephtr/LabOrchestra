using System.Collections.Concurrent;
using System.Diagnostics;
using System.Numerics;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;

namespace LabOrchestra.Sdk.Imaging;

/// <summary>
/// The processing stage of a camera: a consumer with its own thread that keeps a window of the newest frames and turns it into one image that the display
/// shows besides the raw one. All arithmetic on the frames is done with integers, so the result is exact and does not drift however long it runs.
/// <list type="bullet">
/// <item><c>average</c>: the mean of the newest N frames. The sum is updated per frame: add the new one, take the one that leaves out.</item>
/// <item><c>differential</c>: the mean of the newest N frames minus the mean of the N before. The sum of the differences is updated per frame with three
/// frames: <c>acc += f(t) - 2 f(t-N) + f(t-2N)</c> (the frame that leaves the newer group enters the older one, so it counts twice), the oldest leaves.</item>
/// <item><c>referenced</c>: the differential image divided by a reference image (the contrast).</item>
/// </list>
/// With power normalisation each frame is first scaled so that its sum equals that of the first frame of the window (fixed point, 14 fractional bits).
/// The window is the stage's own memory (frames copied in), not the buffer of the acquisition, so a long window does not take the camera's buffer.
/// </summary>
internal sealed unsafe class FrameProcessor : IFrameConsumer, IDisposable
{
	/// <summary>Stored values of a difference are <c>DifferenceOffset + difference * DifferenceScale</c> (16 steps per count, +-2047 counts).</summary>
	public const double DifferenceOffset = 32768, DifferenceScale = 16;
	/// <summary>... of a contrast: 16384 steps per unit (+-2).</summary>
	public const double ContrastScale = 16384;

	private readonly ConcurrentQueue<Frame> _queue = new();
	private readonly SemaphoreSlim _signal = new(0);
	private readonly Thread _thread;
	private readonly int _pixels, _size, _n;
	private readonly bool _differential, _normalize, _referenced;
	private readonly Func<float[]?> _reference;
	private readonly ushort* _ring;      // _size frames
	private readonly int* _acc;
	private readonly ushort* _current;   // the normalised copy of the frame being added
	private ushort* _front, _back;       // the image that is shown, and the one being made
	private readonly object _outputLock = new();
	private volatile bool _stopping;
	private int _queued;
	private long _offered, _skipped, _count, _outputSequence;
	private ulong _referenceSum;
	private long _lastOutput;
	private readonly int _capacity;

	public FrameProcessor(string mode, int frames, bool normalize, int width, int height, Func<float[]?> reference, int queueCapacity = 16)
	{
		(_n, _normalize, Width, Height, _reference, _capacity) = (frames, normalize, width, height, reference, queueCapacity);
		Mode = mode;
		_differential = mode is "differential" or "referenced";
		_referenced = mode == "referenced";
		_pixels = width * height;
		_size = _differential ? 2 * frames : frames;
		_ring = (ushort*)NativeMemory.AllocZeroed((nuint)((long)_size * _pixels * sizeof(ushort)));
		_acc = (int*)NativeMemory.AllocZeroed((nuint)_pixels * sizeof(int));
		_current = (ushort*)NativeMemory.Alloc((nuint)_pixels * sizeof(ushort));
		_front = (ushort*)NativeMemory.AllocZeroed((nuint)_pixels * sizeof(ushort));
		_back = (ushort*)NativeMemory.AllocZeroed((nuint)_pixels * sizeof(ushort));
		_thread = new Thread(Loop) { Name = "camera processing", IsBackground = true };
		_thread.Start();
	}

	public string Mode { get; }
	public int Width { get; }
	public int Height { get; }
	public double SkippedShare => Interlocked.Read(ref _offered) is var o and > 0 ? (double)Interlocked.Read(ref _skipped) / o : 0;

	/// <summary>The memory a stage with these settings needs, in bytes (the window, the sums and the images).</summary>
	public static long MemoryNeeded(string mode, int frames, int width, int height)
	{
		var pixels = (long)width * height;
		var size = mode is "differential" or "referenced" ? 2L * frames : frames;
		return size * pixels * 2 + pixels * (4 + 2 + 2 + 2);
	}

	public void Offer(Frame frame)
	{
		Interlocked.Increment(ref _offered);
		if (_stopping || frame.Width != Width || frame.Height != Height || Volatile.Read(ref _queued) >= _capacity)
		{
			Interlocked.Increment(ref _skipped);
			return;
		}
		frame.Retain();
		_queue.Enqueue(frame);
		Interlocked.Increment(ref _queued);
		_signal.Release();
	}

	private void Loop()
	{
		while (true)
		{
			if (!_queue.TryDequeue(out var frame))
			{
				if (_stopping) break;
				_signal.Wait(50);
				continue;
			}
			Interlocked.Decrement(ref _queued);
			try
			{
				Add(frame);
				var idle = _queue.IsEmpty;
				if (idle || Stopwatch.GetElapsedTime(_lastOutput).TotalMilliseconds >= 20) MakeOutput(frame);
			}
			finally { frame.Release(); }
		}
	}

	/// <summary>Adds one frame to the window (the arithmetic described in the class summary).</summary>
	private void Add(Frame frame)
	{
		var slot = (int)(_count % _size);
		var oldest = _ring + (long)slot * _pixels;      // f(t-size): the slot that is overwritten now
		var added = frame.Pointer;
		if (_normalize)
		{
			var sum = frame.Sum;
			if (_count == 0 || _referenceSum == 0) _referenceSum = Math.Max(sum, 1);
			var factor = sum == 0 ? 1L << 14 : (long)(((_referenceSum << 14) + sum / 2) / sum);
			for (var i = 0; i < _pixels; i++) _current[i] = (ushort)Math.Min(65535L, ((long)added[i] * factor + (1 << 13)) >> 14);
			added = _current;
		}
		if (_differential)
		{
			var middle = _ring + (long)((_count + _n) % _size) * _pixels; // f(t-N): (t - N) mod 2N = (t + N) mod 2N
			Accumulate(_acc, added, middle, oldest, -2, 1, _pixels);
		}
		else Accumulate(_acc, added, oldest, oldest, -1, 0, _pixels);
		Buffer.MemoryCopy(added, oldest, (long)_pixels * 2, (long)_pixels * 2);
		_count++;
		_lastSequence = frame.Sequence;
	}
	private long _lastSequence;

	/// <summary>True when the window holds enough frames for a result.</summary>
	private bool Full => _count >= _size;

	private void MakeOutput(Frame newest)
	{
		_lastOutput = Stopwatch.GetTimestamp();
		if (!Full) return;
		var acc = _acc;
		var back = _back;
		if (!_differential)
		{
			var half = _n / 2;
			for (var i = 0; i < _pixels; i++) back[i] = (ushort)Math.Min(65535, (acc[i] + half) / _n);
		}
		else if (!_referenced)
		{
			for (var i = 0; i < _pixels; i++) back[i] = (ushort)Math.Clamp(DifferenceOffset + FloorDiv((long)acc[i] * 16 + _n / 2, _n), 0, 65535);
		}
		else
		{
			var reference = _reference();
			if (reference is null || reference.Length != _pixels) return;
			// where the reference is nearly dark (outside the illuminated field) a contrast means nothing but noise divided by almost zero: it is shown as zero
			var brightest = 0f;
			for (var i = 0; i < _pixels; i++) if (reference[i] > brightest) brightest = reference[i];
			var dark = Math.Max(1f, 0.02f * brightest);
			for (var i = 0; i < _pixels; i++)
			{
				var r = reference[i];
				var contrast = r > dark ? acc[i] / (double)_n / r : 0;
				back[i] = (ushort)Math.Clamp(DifferenceOffset + Math.Round(contrast * ContrastScale), 0, 65535);
			}
		}
		lock (_outputLock)
		{
			var shown = _back;
			_back = _front;
			_front = shown;
			_outputSequence = newest.Sequence;
			_outputTime = (newest.Timestamp, newest.CameraTime);
		}
	}

	private static long FloorDiv(long a, long b) { var q = a / b; return a % b != 0 && (a < 0) != (b < 0) ? q - 1 : q; }

	private (double Timestamp, bool CameraClock) _outputTime;

	/// <summary>Calls <paramref name="use"/> with the newest result, the sequence and time of the newest frame in it, while it cannot be replaced; null if
	/// there is none newer than <paramref name="after"/>.</summary>
	public T? WithOutput<T>(long after, Func<IntPtr, long, (double Timestamp, bool CameraClock), T> use) where T : class
	{
		lock (_outputLock)
		{
			if (_outputSequence == 0 || _outputSequence <= after) return null;
			return use((IntPtr)_front, _outputSequence, _outputTime);
		}
	}

	/// <summary>What the stored values of this stage's result mean: the zero and the steps per unit.</summary>
	public (double Offset, double Scale) Units => !_differential ? (0, 1) : _referenced ? (DifferenceOffset, ContrastScale) : (DifferenceOffset, DifferenceScale);

	/// <summary>The sum of the window as the integers it holds (for tests: the exact values).</summary>
	public static void Accumulate(int* acc, ushort* a, ushort* b, ushort* c, int k1, int k2, int n)
	{
		var i = 0;
		if (Vector.IsHardwareAccelerated)
		{
			var width = Vector<ushort>.Count;
			var half = width / 2;
			for (; i + width <= n; i += width)
			{
				Vector.Widen(Unsafe.ReadUnaligned<Vector<ushort>>((byte*)(a + i)), out var a0, out var a1);
				Vector.Widen(Unsafe.ReadUnaligned<Vector<ushort>>((byte*)(b + i)), out var b0, out var b1);
				Vector.Widen(Unsafe.ReadUnaligned<Vector<ushort>>((byte*)(c + i)), out var c0, out var c1);
				var lo = Unsafe.ReadUnaligned<Vector<int>>((byte*)(acc + i)) + Vector.AsVectorInt32(a0) + Vector.AsVectorInt32(b0) * k1 + Vector.AsVectorInt32(c0) * k2;
				var hi = Unsafe.ReadUnaligned<Vector<int>>((byte*)(acc + i + half)) + Vector.AsVectorInt32(a1) + Vector.AsVectorInt32(b1) * k1 + Vector.AsVectorInt32(c1) * k2;
				Unsafe.WriteUnaligned((byte*)(acc + i), lo);
				Unsafe.WriteUnaligned((byte*)(acc + i + half), hi);
			}
		}
		for (; i < n; i++) acc[i] += a[i] + k1 * b[i] + k2 * c[i];
	}

	public void Dispose()
	{
		_stopping = true;
		_signal.Release();
		_thread.Join();
		while (_queue.TryDequeue(out var frame)) frame.Release();
		NativeMemory.Free(_ring);
		NativeMemory.Free(_acc);
		NativeMemory.Free(_current);
		NativeMemory.Free(_front);
		NativeMemory.Free(_back);
	}
}

/// <summary>Takes a number of frames (copied) and makes the reference image of them: per pixel the median of the frames, then the mean of those values that lie
/// within three robust standard deviations of it (an outlier such as a hot pixel's flicker or a passing particle does not enter).</summary>
internal sealed unsafe class ReferenceCollector : IFrameConsumer, IDisposable
{
	private readonly int _pixels, _wanted;
	private readonly ushort* _stack;
	private int _taken;
	private readonly TaskCompletionSource _done = new(TaskCreationOptions.RunContinuationsAsynchronously);

	public ReferenceCollector(int frames, int width, int height)
	{
		(_wanted, _pixels) = (frames, width * height);
		Width = width; Height = height;
		_stack = (ushort*)NativeMemory.Alloc((nuint)((long)frames * _pixels * sizeof(ushort)));
	}

	public int Width { get; }
	public int Height { get; }
	public Task Done => _done.Task;
	public int Taken => Volatile.Read(ref _taken);

	public void Offer(Frame frame)
	{
		var index = _taken;
		if (index >= _wanted || frame.Width != Width || frame.Height != Height) return;
		Buffer.MemoryCopy(frame.Pointer, _stack + (long)index * _pixels, (long)_pixels * 2, (long)_pixels * 2);
		if (Interlocked.Increment(ref _taken) == _wanted) _done.TrySetResult();
	}

	public float[] Compute()
	{
		var result = new float[_pixels];
		var n = _taken;
		var stack = (IntPtr)_stack;
		Parallel.For(0, (_pixels + 4095) / 4096, chunk =>
		{
			var values = new ushort[n];
			var deviations = new float[n];
			var from = chunk * 4096;
			var to = Math.Min(_pixels, from + 4096);
			var data = (ushort*)stack;
			for (var p = from; p < to; p++)
			{
				for (var k = 0; k < n; k++) values[k] = data[(long)k * _pixels + p];
				Array.Sort(values);
				float median = n % 2 == 1 ? values[n / 2] : 0.5f * (values[n / 2 - 1] + values[n / 2]);
				for (var k = 0; k < n; k++) deviations[k] = Math.Abs(values[k] - median);
				Array.Sort(deviations);
				var mad = n % 2 == 1 ? deviations[n / 2] : 0.5f * (deviations[n / 2 - 1] + deviations[n / 2]);
				var limit = Math.Max(3 * 1.4826f * mad, 1f);
				double sum = 0;
				var used = 0;
				for (var k = 0; k < n; k++) if (Math.Abs(values[k] - median) <= limit) { sum += values[k]; used++; }
				result[p] = used > 0 ? (float)(sum / used) : median;
			}
		});
		return result;
	}

	public void Dispose() => NativeMemory.Free(_stack);
}
