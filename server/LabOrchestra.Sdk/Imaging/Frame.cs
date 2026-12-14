using System.Collections.Concurrent;
using System.Runtime.InteropServices;

namespace LabOrchestra.Sdk.Imaging;

/// <summary>One image of a camera: 16-bit pixels (a camera with fewer bits puts its value in the low bits, <see cref="BitDepth"/> says how many are
/// used), row after row, in native memory. A frame is <b>reference-counted</b>: whoever keeps it beyond the call that gave it to them calls
/// <see cref="Retain"/> and, when done, <see cref="Release"/>; the last release gives the buffer back to the pool (or to the driver, for a frame
/// that the camera's own SDK owns). Never touch the pixels after your release.</summary>
public sealed unsafe class Frame
{
	private readonly FramePool? _pool;
	private readonly Action? _release;
	private ushort* _pixels;
	private int _references;
	private ulong _sum = ulong.MaxValue;

	internal Frame(FramePool? pool, ushort* pixels, int width, int height, Action? release = null)
	{
		_pool = pool;
		_pixels = pixels;
		_release = release;
		Width = width;
		Height = height;
	}

	/// <summary>Number of the frame since the camera was opened, set by the pipeline. It also counts the frames that were lost (the buffer was full, or the
	/// camera reported them lost), so a jump between two frames you got is the number of frames you did not get.</summary>
	public long Sequence { get; internal set; }

	public int Width { get; }
	public int Height { get; }

	/// <summary>How many bits of a pixel the sensor delivers (8 to 16).</summary>
	public int BitDepth { get; internal set; } = 16;

	/// <summary>Seconds since the camera started acquiring, on the computer's monotonic clock (or the camera's own clock, if the driver gives it).</summary>
	public double Timestamp { get; internal set; }

	/// <summary>Whether <see cref="Timestamp"/> comes from the camera's own clock (the driver gave it), not from the arrival on the computer.</summary>
	public bool CameraTime { get; internal set; }

	public ushort* Pointer => _pixels;

	public Span<ushort> Pixels => new(_pixels, Width * Height);

	/// <summary>The sum of all pixels (cached; used to normalise for the power of the light).</summary>
	public ulong Sum
	{
		get
		{
			if (_sum != ulong.MaxValue) return _sum;
			return _sum = SumOf(Pixels);
		}
	}

	/// <summary>All values added up, with vectors (a lane of 32 bits is emptied into the total before it can overflow).</summary>
	public static ulong SumOf(ReadOnlySpan<ushort> span)
	{
		ulong total = 0;
		var i = 0;
		if (System.Numerics.Vector.IsHardwareAccelerated && span.Length >= System.Numerics.Vector<ushort>.Count)
		{
			var width = System.Numerics.Vector<ushort>.Count;
			while (i + width <= span.Length)
			{
				System.Numerics.Vector<uint> lo = default, hi = default;
				var stop = Math.Min(span.Length - width, i + 32768L * width);
				for (; i <= stop; i += width)
				{
					System.Numerics.Vector.Widen(new System.Numerics.Vector<ushort>(span[i..]), out var l, out var h);
					lo += l;
					hi += h;
				}
				for (var k = 0; k < System.Numerics.Vector<uint>.Count; k++) total += lo[k] + (ulong)hi[k];
			}
		}
		for (; i < span.Length; i++) total += span[i];
		return total;
	}

	internal void Reset()
	{
		_sum = ulong.MaxValue;
		Interlocked.Exchange(ref _references, 1);
	}

	/// <summary>Keeps the frame alive for one more holder.</summary>
	public void Retain()
	{
		if (Interlocked.Increment(ref _references) <= 1) throw new InvalidOperationException("The frame was released already");
	}

	public void Release()
	{
		var left = Interlocked.Decrement(ref _references);
		if (left > 0) return;
		if (left < 0) throw new InvalidOperationException("The frame was released too often");
		if (_pool is not null) _pool.Return(this);
		else _release?.Invoke();
	}

	internal void FreeMemory()
	{
		if (_pixels is null) return;
		NativeMemory.AlignedFree(_pixels);
		_pixels = null;
	}

	/// <summary>A frame in memory that the camera's own SDK owns (no copy): <paramref name="release"/> is called when the last holder let go, so the driver can give the
	/// buffer back to the camera.</summary>
	public static Frame External(IntPtr pixels, int width, int height, int bitDepth, Action release)
	{
		var frame = new Frame(null, (ushort*)pixels, width, height, release) { BitDepth = bitDepth };
		frame.Reset();
		return frame;
	}
}

/// <summary>A fixed number of equally sized frames in native memory (aligned, so that SIMD code may read them directly), handed out and taken
/// back without any allocation. When all are in use, <see cref="Rent"/> returns null: the camera outran the consumers (display, recording,
/// processing) and the frame is dropped and counted, never waited for.</summary>
internal sealed unsafe class FramePool : IDisposable
{
	private readonly ConcurrentStack<Frame> _free = new();
	private readonly int _count;
	private volatile bool _disposed;
	private int _peak;

	public FramePool(int count, int width, int height)
	{
		if (count < 1) throw new ArgumentOutOfRangeException(nameof(count));
		_count = count;
		Width = width;
		Height = height;
		var bytes = (nuint)width * (nuint)height * sizeof(ushort);
		for (var i = 0; i < count; i++)
		{
			var memory = (ushort*)NativeMemory.AlignedAlloc(bytes, 64);
			new Span<byte>(memory, (int)bytes).Clear(); // a fresh frame is black, not whatever the memory held
			_free.Push(new Frame(this, memory, width, height));
		}
	}

	public int Width { get; }
	public int Height { get; }
	public int Count => _count;
	public long BytesPerFrame => (long)Width * Height * sizeof(ushort);

	/// <summary>The part of the frames that is in use, 0 to 1 (the camera's buffer level).</summary>
	public double Usage => (double)(_count - _free.Count) / _count;

	/// <summary>The most frames that were in use at once since the last call, 0 to 1 (a burst between two looks at <see cref="Usage"/> shows here).</summary>
	public double TakePeak()
	{
		var inUse = _count - _free.Count;
		return (double)Math.Max(Interlocked.Exchange(ref _peak, inUse), inUse) / _count;
	}

	/// <summary>A frame with one reference (yours), or null when none is free (then the buffer was full: that counts as the peak).</summary>
	public Frame? Rent()
	{
		if (!_free.TryPop(out var frame))
		{
			Volatile.Write(ref _peak, _count);
			return null;
		}
		var inUse = _count - _free.Count;
		if (inUse > Volatile.Read(ref _peak)) Volatile.Write(ref _peak, inUse); // only the camera's thread rents: no race between the read and the write
		frame.Reset();
		return frame;
	}

	internal void Return(Frame frame)
	{
		_free.Push(frame);
		if (_disposed) while (_free.TryPop(out var left)) left.FreeMemory(); // the pool was disposed while this frame was in use
	}

	/// <summary>Frees the buffers that are not in use; those still held by a consumer are freed with their last release.</summary>
	public void Dispose()
	{
		if (_disposed) return;
		_disposed = true;
		while (_free.TryPop(out var frame)) frame.FreeMemory();
	}
}
