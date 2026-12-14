using System.Diagnostics.CodeAnalysis;

namespace LabOrchestra.Sdk.Imaging;

/// <summary>What a stage of the pipeline does with a new frame when its queue is full.</summary>
internal enum WhenFull
{
	/// <summary>The new frame is not taken (a recording keeps what it has, so that its file has as few holes as possible).</summary>
	SkipNewest,
	/// <summary>The oldest queued frame is let go for the new one (an analysis that should stay close to the present).</summary>
	SkipOldest,
}

/// <summary>
/// The queue of one stage of the pipeline (recording, processing, an analysis): the camera's thread puts every frame in (<see cref="Offer"/>, which never
/// waits), the stage's own thread takes them out in order (<see cref="TryTake"/>). The queue holds at most <see cref="Limit"/> frames of the camera's
/// buffer; a frame it cannot hold is skipped for this stage and counted, and the camera goes on. With every frame the stage learns how many frames of the
/// camera it did not get since the one before (skipped here, or lost before the pipeline because the buffer was full or the camera lost them):
/// <see cref="Frame.Sequence"/> counts every frame of the camera.
/// </summary>
internal sealed class FrameQueue : IFrameConsumer, IDisposable
{
	private readonly Queue<Frame> _frames = new();
	private readonly object _lock = new();
	private readonly WhenFull _whenFull;
	private readonly int _width, _height;
	private bool _completed;
	private long _offered, _skipped, _lastTaken;
	private int _peak;

	public FrameQueue(string name, int limit, WhenFull whenFull, int width, int height)
	{
		(Name, Limit, _whenFull, _width, _height) = (name, Math.Max(1, limit), whenFull, width, height);
	}

	/// <summary>The stage's name in the state (<c>recording</c>, <c>processing</c>, or the id of the device that attached an analysis).</summary>
	public string Name { get; }

	/// <summary>The most frames of the camera's buffer this stage may hold.</summary>
	public int Limit { get; }

	public int Queued { get { lock (_lock) return _frames.Count; } }

	/// <summary>Frames given to the queue (also those it skipped).</summary>
	public long Offered => Interlocked.Read(ref _offered);

	/// <summary>Frames the queue skipped: it was full, or the frame had another size than the stage was made for.</summary>
	public long Skipped => Interlocked.Read(ref _skipped);

	/// <summary>The part of the offered frames that were skipped, 0 to 1.</summary>
	public double SkippedShare => Offered is var o and > 0 ? (double)Skipped / o : 0;

	/// <summary>The most frames the queue held since the last call (and starts the next interval with what it holds now).</summary>
	public int TakePeak()
	{
		lock (_lock)
		{
			var peak = _peak;
			_peak = _frames.Count;
			return peak;
		}
	}

	/// <summary>On the camera's thread: keeps the frame for the stage (retained), or skips it. Never waits.</summary>
	public void Offer(Frame frame)
	{
		Frame? letGo = null;
		lock (_lock)
		{
			if (_completed) return;
			Interlocked.Increment(ref _offered);
			if (frame.Width != _width || frame.Height != _height)
			{
				Interlocked.Increment(ref _skipped);
				return;
			}
			if (_frames.Count >= Limit)
			{
				Interlocked.Increment(ref _skipped);
				if (_whenFull == WhenFull.SkipNewest) return;
				letGo = _frames.Dequeue();
			}
			frame.Retain();
			_frames.Enqueue(frame);
			if (_frames.Count > _peak) _peak = _frames.Count;
			Monitor.Pulse(_lock);
		}
		letGo?.Release();
	}

	/// <summary>On the stage's thread: the next frame (retained for the caller, who releases it) and <paramref name="missed"/>, the frames of the camera between it
	/// and the frame taken before (0 for the first). False when nothing came within <paramref name="timeoutMs"/>, or the queue is completed and empty
	/// (<see cref="IsDone"/>).</summary>
	public bool TryTake(int timeoutMs, [NotNullWhen(true)] out Frame? frame, out long missed)
	{
		lock (_lock)
		{
			if (_frames.Count == 0 && !_completed) Monitor.Wait(_lock, timeoutMs);
			if (_frames.Count == 0)
			{
				(frame, missed) = (null, 0);
				return false;
			}
			frame = _frames.Dequeue();
		}
		missed = _lastTaken == 0 ? 0 : Math.Max(0, frame.Sequence - _lastTaken - 1);
		_lastTaken = frame.Sequence;
		return true;
	}

	/// <summary>Whether no frame will come any more: <see cref="Complete"/> was called and the queue is empty.</summary>
	public bool IsDone { get { lock (_lock) return _completed && _frames.Count == 0; } }

	/// <summary>Takes no new frames; what is queued can still be taken.</summary>
	public void Complete()
	{
		lock (_lock)
		{
			_completed = true;
			Monitor.PulseAll(_lock);
		}
	}

	/// <summary>Lets go of every queued frame (the stage gave up, or it is disposed).</summary>
	public void Clear()
	{
		List<Frame> frames;
		lock (_lock)
		{
			frames = [.. _frames];
			_frames.Clear();
		}
		foreach (var frame in frames) frame.Release();
	}

	public void Dispose()
	{
		Complete();
		Clear();
	}
}
