using System.Collections.Concurrent;
using System.Diagnostics;
using System.Runtime.InteropServices;

namespace LabOrchestra.Sdk.Imaging;

/// <summary>Writes the frames of a camera into a .npy file of shape (N, height, width), 16 bit unsigned, straight from the native memory of the frames. Like
/// <see cref="NpyWriter{T}"/> the number of frames is put into the header when the writer is disposed (or repaired from the file size after a crash).</summary>
internal sealed unsafe class NpyFrameWriter : IDisposable
{
	private readonly Stream _stream;
	private readonly int _width, _height;
	private bool _disposed;

	public NpyFrameWriter(Stream stream, int width, int height)
	{
		(_stream, _width, _height) = (stream, width, height);
		_stream.Write(NpyFile.Header("<u2", 0, height, width));
	}

	public long Count { get; private set; }

	public void Flush() => _stream.Flush();

	public void Write(Frame frame)
	{
		if (frame.Width != _width || frame.Height != _height) throw new ArgumentException("The frame has another size than the file");
		_stream.Write(new ReadOnlySpan<byte>(frame.Pointer, _width * _height * 2));
		Count++;
	}

	public void Dispose()
	{
		if (_disposed) return;
		_disposed = true;
		_stream.Flush();
		_stream.Seek(0, SeekOrigin.Begin);
		_stream.Write(NpyFile.Header("<u2", Count, _height, _width));
		_stream.Dispose();
	}
}

/// <summary>The recording of a camera: a consumer of the frames with its own writer thread. The driver's thread only puts the frame into a queue (it never waits:
/// a full queue is a counted drop); the thread writes the frames, and their times (seconds from the start of the recording) into a second file only when
/// the camera gives them (its own clock): otherwise frame n is at n / frame rate, like the samples of an oscilloscope (the arrival on the computer jitters),
/// and the mean rate over the recording is measured here for a camera that runs freely.</summary>
internal sealed class FrameRecorder : IFrameConsumer, IDisposable
{
	private readonly ConcurrentQueue<Frame> _queue = new();
	private readonly SemaphoreSlim _signal = new(0);
	private readonly NpyFrameWriter _frames;
	private readonly Func<Stream> _createTimes;
	private NpyWriter<double>? _times;
	private bool _timesDecided;
	private readonly Func<Frame, double> _time;
	private readonly int _capacity, _width, _height;
	private readonly Thread _thread;
	private volatile bool _stopping;
	private int _queued;
	private long _dropped, _bytes, _written;
	private Exception? _error;

	public FrameRecorder(Stream frames, Func<Stream> createTimes, int width, int height, int capacity, Func<Frame, double> time)
	{
		(_width, _height, _capacity, _time, _createTimes) = (width, height, Math.Max(1, capacity), time, createTimes);
		_frames = new NpyFrameWriter(frames, width, height);
		_frames.Flush(); // the header is on disk at once, so that the file is never empty after a crash
		_thread = new Thread(Loop) { Name = "camera recording", IsBackground = true };
		_thread.Start();
	}

	public long Dropped => Interlocked.Read(ref _dropped);
	public long Written => Interlocked.Read(ref _written);
	/// <summary>Bytes written since the last call (for the rate).</summary>
	public long TakeBytes() => Interlocked.Exchange(ref _bytes, 0);
	public Exception? Error => _error;

	// the frames that arrived (also those the recording lost) and the times of the first and the last: the mean frame rate
	private long _arrived;
	private double _firstTime, _lastTime;

	/// <summary>Frames per second over the recording (0 with fewer than two frames).</summary>
	public double MeanFrameRate => _arrived > 1 && _lastTime > _firstTime ? (_arrived - 1) / (_lastTime - _firstTime) : 0;

	public void Offer(Frame frame)
	{
		if (_stopping || _error is not null) return;
		if (_arrived++ == 0) _firstTime = frame.Timestamp;
		_lastTime = frame.Timestamp;
		if (frame.Width != _width || frame.Height != _height || Volatile.Read(ref _queued) >= _capacity)
		{
			Interlocked.Increment(ref _dropped);
			return;
		}
		frame.Retain();
		_queue.Enqueue(frame);
		Interlocked.Increment(ref _queued);
		_signal.Release();
	}

	private void Loop()
	{
		var times = new double[256];
		var n = 0;
		try
		{
			while (true)
			{
				if (!_queue.TryDequeue(out var frame))
				{
					if (n > 0) Flush(times, ref n);
					if (_stopping && _queue.IsEmpty) break;
					_signal.Wait(20);
					continue;
				}
				Interlocked.Decrement(ref _queued);
				try
				{
					if (!_timesDecided)
					{
						_timesDecided = true;
						if (frame.CameraTime) { _times = new NpyWriter<double>(_createTimes()); _times.Flush(); }
					}
					times[n] = _time(frame);
					_frames.Write(frame);
					n++;
					Interlocked.Add(ref _bytes, (long)_width * _height * 2);
					Interlocked.Increment(ref _written);
				}
				finally { frame.Release(); }
				if (n == times.Length) Flush(times, ref n);
			}
		}
		catch (Exception e)
		{
			_error = e; // a full disk, a lost network drive: the recording stops, what was written stays
			while (_queue.TryDequeue(out var frame)) frame.Release();
		}
		finally
		{
			try { if (n > 0) Flush(times, ref n); } catch (Exception e) { _error ??= e; } // the last frame times: a failure is the recording's error, not silence
		}
	}

	private void Flush(double[] times, ref int n)
	{
		if (_times is { } writer)
		{
			writer.Write(times.AsSpan(0, n));
			writer.Flush();
		}
		n = 0;
	}

	/// <summary>Stops taking frames, writes what is queued, finishes the files.</summary>
	public void Dispose()
	{
		_stopping = true;
		_signal.Release();
		_thread.Join();
		while (_queue.TryDequeue(out var frame)) frame.Release();
		_frames.Dispose();
		_times?.Dispose();
	}
}
