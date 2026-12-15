using System.IO.Compression;
using System.Runtime.InteropServices;
using System.Text;
using LabOrchestra.Plugins.GenTL.GenApi;
using LabOrchestra.Sdk;

namespace LabOrchestra.Plugins.GenTL;

/// <summary>A buffer that the camera filled: where its data is and how much (-1: not known), the camera's number of the frame (-1: the producer does not say), and whether
/// the transfer went wrong (parts of the frame are missing).</summary>
/// <summary>A filled buffer. <c>TimestampNs</c>/<c>TimestampTicks</c>: the camera's time of the frame (BUFFER_INFO_TIMESTAMP_NS, or BUFFER_INFO_TIMESTAMP in ticks of
/// <see cref="IGenTlSource.TimestampFrequency"/>), -1 when the producer does not say; 0 counts as not said, since some producers fill it with 0.</summary>
internal readonly record struct GenTlBuffer(IntPtr Handle, IntPtr Data, long Size, long FrameId = -1, bool Incomplete = false, long TimestampNs = -1, long TimestampTicks = -1);

/// <summary>A camera as the driver needs it: its registers, the XML that describes them, and a stream of buffers. The real one is a GenTL producer (a <c>.cti</c> file);
/// the test one is in memory.</summary>
internal interface IGenTlSource : IDisposable
{
	string Xml { get; }
	IPort Port { get; }
	string Description { get; }
	/// <summary>Ticks per second of the camera's time stamps (DEVICE_INFO_TIMESTAMP_FREQUENCY, GenTL 1.4), or 0 when the producer does not say.</summary>
	long TimestampFrequency { get; }
	IGenTlStream OpenStream(long payloadSize, int bufferCount);
}

internal interface IGenTlStream : IDisposable
{
	void Start();
	void Stop();
	/// <summary>The next filled buffer, or null after <paramref name="milliseconds"/>.</summary>
	GenTlBuffer? Wait(int milliseconds);
	void Requeue(GenTlBuffer buffer);
	/// <summary>Frames the producer lost because no buffer was free for them (since the acquisition started), or -1 when it does not say.</summary>
	long Underruns();
	/// <summary>The size of each buffer (bytes): the payload, or the producer's own larger size, rounded up to its alignment.</summary>
	long BufferSize { get; }
}

/// <summary>An error that a GenTL producer reported.</summary>
internal sealed class GenTlException(int code, string message) : IOException(message)
{
	public int Code { get; } = code;
}

/// <summary>
/// A GenTL producer (the <c>.cti</c> file that comes with a camera or with a vendor's software package) called through its C interface (EMVA GenICam GenTL 1.x). Only
/// what a consumer needs is used: transport layer, interface, device, data stream, buffers, new-buffer events and the port that reads the camera's registers.
/// <b>Untested on hardware</b>: the layout of the functions follows the standard, and the camera driver around it is tested with an in-memory camera, not with a producer.
/// </summary>
internal sealed unsafe class GenTlProducer
{
	private const int Success = 0, Timeout = -1011, NoData = -1008, ResourceInUse = -1004, AccessDenied = -1005;
	private readonly IntPtr _library;
	private readonly IntPtr _tl;
	private readonly string _path;
	private readonly Lock _lock = new();
	private readonly Dictionary<string, IntPtr> _interfaces = [];
	private int _users;
	/// <summary>Cameras of this producer that are open. While one is, the device lists are not updated: a producer may rebuild its list under an open handle,
	/// after which the handle cannot be closed and the camera stays taken until the process ends (seen as -1005 at every later open).</summary>
	private int _openCameras;

	// A producer allows one GCInitLib and one TLOpen per process ("multiple open attempt" otherwise), and GCCloseLib ends it for everybody in the process. So every
	// .cti is opened once and shared by the option list and all devices that use it, and kept open. Its interfaces are opened once too
	// (a second TLOpenInterface of the same one may be refused while a camera on it is open).
	private static readonly Lock Shared = new();
	private static readonly Dictionary<string, GenTlProducer> Opened = new(StringComparer.OrdinalIgnoreCase);

	/// <summary>The producer of this <c>.cti</c>, opened if nobody in this process has it open yet. Give it back with <see cref="Release"/>.</summary>
	public static GenTlProducer Acquire(string path)
	{
		var full = Path.GetFullPath(path);
		lock (Shared)
		{
			if (!Opened.TryGetValue(full, out var producer)) Opened[full] = producer = new GenTlProducer(full);
			producer._users++;
			return producer;
		}
	}

	/// <summary>Lets go of a producer from <see cref="Acquire"/>. <b>It stays open for the life of the process</b>: producers are made to be initialised once
	/// (GCInitLib, TLOpen, interfaces), and one that was closed and loaded again in the same process hung the start of a camera (Baumer).</summary>
	public void Release()
	{
		lock (Shared) _users--;
	}

	// the exported functions (cdecl on every 64 bit system)
	private readonly delegate* unmanaged[Cdecl]<int> _gcInitLib, _gcCloseLib;
	private readonly delegate* unmanaged[Cdecl]<int*, byte*, nuint*, int> _gcGetLastError;
	private readonly delegate* unmanaged[Cdecl]<IntPtr*, int> _tlOpen;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, int> _tlClose, _ifClose, _devClose, _dsClose;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, byte*, ulong, int> _tlUpdateInterfaceList, _ifUpdateDeviceList;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, uint*, int> _tlGetNumInterfaces, _ifGetNumDevices, _devGetNumDataStreams;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, uint, byte*, nuint*, int> _tlGetInterfaceId, _ifGetDeviceId, _devGetDataStreamId;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, byte*, IntPtr*, int> _tlOpenInterface;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, byte*, int, IntPtr*, int> _ifOpenDevice;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, IntPtr*, int> _devGetPort;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, byte*, IntPtr*, int> _devOpenDataStream;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, long, byte*, nuint*, int> _gcReadPort, _gcWritePort;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, byte*, nuint*, int> _gcGetPortUrl;
	// DSAnnounceBuffer(hDataStream, pBuffer, iSize, pPrivate, phBuffer): five arguments (the fourth was missing, so the handle went nowhere and stayed 0)
	private readonly delegate* unmanaged[Cdecl]<IntPtr, IntPtr, nuint, IntPtr, IntPtr*, int> _dsAnnounceBuffer;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, IntPtr, int> _dsQueueBuffer;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, int, ulong, int> _dsStartAcquisition;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, int, int> _dsStopAcquisition, _dsFlushQueue;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, IntPtr, IntPtr*, IntPtr*, int> _dsRevokeBuffer;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, IntPtr, int, int*, byte*, nuint*, int> _dsGetBufferInfo;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, int, int*, byte*, nuint*, int> _dsGetInfo, _devGetInfo;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, int, IntPtr*, int> _gcRegisterEvent;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, int, int> _gcUnregisterEvent;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, byte*, nuint*, ulong, int> _eventGetData;
	private readonly delegate* unmanaged[Cdecl]<IntPtr, int> _eventKill;

	private GenTlProducer(string path)
	{
		_path = path;
		_library = NativeLibrary.Load(path);
		nint Export(string name) => NativeLibrary.TryGetExport(_library, name, out var p) ? p : throw new GenTlException(-1003, $"The producer {Path.GetFileName(path)} does not offer {name}");
		_gcInitLib = (delegate* unmanaged[Cdecl]<int>)Export("GCInitLib");
		_gcCloseLib = (delegate* unmanaged[Cdecl]<int>)Export("GCCloseLib");
		_gcGetLastError = (delegate* unmanaged[Cdecl]<int*, byte*, nuint*, int>)Export("GCGetLastError");
		_tlOpen = (delegate* unmanaged[Cdecl]<IntPtr*, int>)Export("TLOpen");
		_tlClose = (delegate* unmanaged[Cdecl]<IntPtr, int>)Export("TLClose");
		_ifClose = (delegate* unmanaged[Cdecl]<IntPtr, int>)Export("IFClose");
		_devClose = (delegate* unmanaged[Cdecl]<IntPtr, int>)Export("DevClose");
		_dsClose = (delegate* unmanaged[Cdecl]<IntPtr, int>)Export("DSClose");
		_tlUpdateInterfaceList = (delegate* unmanaged[Cdecl]<IntPtr, byte*, ulong, int>)Export("TLUpdateInterfaceList");
		_ifUpdateDeviceList = (delegate* unmanaged[Cdecl]<IntPtr, byte*, ulong, int>)Export("IFUpdateDeviceList");
		_tlGetNumInterfaces = (delegate* unmanaged[Cdecl]<IntPtr, uint*, int>)Export("TLGetNumInterfaces");
		_ifGetNumDevices = (delegate* unmanaged[Cdecl]<IntPtr, uint*, int>)Export("IFGetNumDevices");
		_devGetNumDataStreams = (delegate* unmanaged[Cdecl]<IntPtr, uint*, int>)Export("DevGetNumDataStreams");
		_tlGetInterfaceId = (delegate* unmanaged[Cdecl]<IntPtr, uint, byte*, nuint*, int>)Export("TLGetInterfaceID");
		_ifGetDeviceId = (delegate* unmanaged[Cdecl]<IntPtr, uint, byte*, nuint*, int>)Export("IFGetDeviceID");
		_devGetDataStreamId = (delegate* unmanaged[Cdecl]<IntPtr, uint, byte*, nuint*, int>)Export("DevGetDataStreamID");
		_tlOpenInterface = (delegate* unmanaged[Cdecl]<IntPtr, byte*, IntPtr*, int>)Export("TLOpenInterface");
		_ifOpenDevice = (delegate* unmanaged[Cdecl]<IntPtr, byte*, int, IntPtr*, int>)Export("IFOpenDevice");
		_devGetPort = (delegate* unmanaged[Cdecl]<IntPtr, IntPtr*, int>)Export("DevGetPort");
		_devOpenDataStream = (delegate* unmanaged[Cdecl]<IntPtr, byte*, IntPtr*, int>)Export("DevOpenDataStream");
		_gcReadPort = (delegate* unmanaged[Cdecl]<IntPtr, long, byte*, nuint*, int>)Export("GCReadPort");
		_gcWritePort = (delegate* unmanaged[Cdecl]<IntPtr, long, byte*, nuint*, int>)Export("GCWritePort");
		_gcGetPortUrl = (delegate* unmanaged[Cdecl]<IntPtr, byte*, nuint*, int>)Export("GCGetPortURL");
		_dsAnnounceBuffer = (delegate* unmanaged[Cdecl]<IntPtr, IntPtr, nuint, IntPtr, IntPtr*, int>)Export("DSAnnounceBuffer");
		_dsQueueBuffer = (delegate* unmanaged[Cdecl]<IntPtr, IntPtr, int>)Export("DSQueueBuffer");
		_dsStartAcquisition = (delegate* unmanaged[Cdecl]<IntPtr, int, ulong, int>)Export("DSStartAcquisition");
		_dsStopAcquisition = (delegate* unmanaged[Cdecl]<IntPtr, int, int>)Export("DSStopAcquisition");
		_dsFlushQueue = (delegate* unmanaged[Cdecl]<IntPtr, int, int>)Export("DSFlushQueue");
		_dsRevokeBuffer = (delegate* unmanaged[Cdecl]<IntPtr, IntPtr, IntPtr*, IntPtr*, int>)Export("DSRevokeBuffer");
		_dsGetBufferInfo = (delegate* unmanaged[Cdecl]<IntPtr, IntPtr, int, int*, byte*, nuint*, int>)Export("DSGetBufferInfo");
		_dsGetInfo = (delegate* unmanaged[Cdecl]<IntPtr, int, int*, byte*, nuint*, int>)Export("DSGetInfo");
		_devGetInfo = NativeLibrary.TryGetExport(_library, "DevGetInfo", out var devGetInfo) ? (delegate* unmanaged[Cdecl]<IntPtr, int, int*, byte*, nuint*, int>)devGetInfo : null;
		_gcRegisterEvent = (delegate* unmanaged[Cdecl]<IntPtr, int, IntPtr*, int>)Export("GCRegisterEvent");
		_gcUnregisterEvent = (delegate* unmanaged[Cdecl]<IntPtr, int, int>)Export("GCUnregisterEvent");
		_eventGetData = (delegate* unmanaged[Cdecl]<IntPtr, byte*, nuint*, ulong, int>)Export("EventGetData");
		_eventKill = (delegate* unmanaged[Cdecl]<IntPtr, int>)Export("EventKill");
		try
		{
			var init = _gcInitLib();
			if (init != ResourceInUse) Check(init); // already initialised in this process (by a host before us): use it
			IntPtr tl;
			Check(_tlOpen(&tl));
			_tl = tl;
		}
		catch
		{
			NativeLibrary.Free(_library);
			throw;
		}
	}

	/// <summary>A text the producer wrote into a buffer: up to the first NUL, within the size it reported and the buffer's length (some producers report the
	/// buffer's size, not the text's).</summary>
	private static string Text(byte* buffer, nuint size, int capacity)
	{
		var length = (int)Math.Min((ulong)size, (ulong)capacity);
		var span = new ReadOnlySpan<byte>(buffer, length);
		var end = span.IndexOf((byte)0);
		return Encoding.UTF8.GetString(end < 0 ? span : span[..end]).Trim();
	}

	/// <summary>An interface, opened the first time it is asked for and kept open until the producer closes.</summary>
	private IntPtr Interface(string interfaceId)
	{
		lock (_lock)
		{
			if (_interfaces.TryGetValue(interfaceId, out var handle)) return handle;
			IntPtr opened;
			fixed (byte* id = Encoding.UTF8.GetBytes(interfaceId + "\0")) Check(_tlOpenInterface(_tl, id, &opened));
			return _interfaces[interfaceId] = opened;
		}
	}

	private void Check(int code, string? hint = null)
	{
		if (code == Success) return;
		var message = $"error {code}";
		try
		{
			int last;
			var buffer = stackalloc byte[512];
			var size = (nuint)512;
			if (_gcGetLastError(&last, buffer, &size) == Success && Text(buffer, size, 512) is { Length: > 0 } text) message = $"{text} (error {code})";
		}
		catch { }
		throw new GenTlException(code, $"{hint}The GenTL producer reported: {message}");
	}

	private delegate int NameAt(uint index, byte* buffer, nuint* size);

	private static string Name(NameAt get, uint index)
	{
		var buffer = stackalloc byte[512];
		var size = (nuint)512;
		var code = get(index, buffer, &size);
		if (code != Success) throw new GenTlException(code, $"The GenTL producer could not name entry {index} (error {code})");
		return Text(buffer, size, 512);
	}

	/// <summary>All cameras the producer sees: <c>interface id</c> and <c>device id</c>.</summary>
	public List<(string Interface, string Device)> Devices()
	{
		lock (_lock)
		{
			var found = new List<(string, string)>();
			byte changed;
			var update = Volatile.Read(ref _openCameras) == 0;
			if (update) Check(_tlUpdateInterfaceList(_tl, &changed, 1000));
			uint interfaces;
			Check(_tlGetNumInterfaces(_tl, &interfaces));
			for (uint i = 0; i < interfaces; i++)
			{
				var interfaceId = Name((idx, b, s) => _tlGetInterfaceId(_tl, idx, b, s), i);
				IntPtr hInterface;
				try { hInterface = Interface(interfaceId); }
				catch (GenTlException) { continue; }
				if (update && _ifUpdateDeviceList(hInterface, &changed, 1000) != Success) continue;
				uint devices;
				if (_ifGetNumDevices(hInterface, &devices) != Success) continue;
				for (uint d = 0; d < devices; d++) found.Add((interfaceId, Name((idx, b, s) => _ifGetDeviceId(hInterface, idx, b, s), d)));
			}
			return found;
		}
	}

	public IGenTlSource Open(string interfaceId, string deviceId) => new Source(this, interfaceId, deviceId);

	private sealed class Source : IGenTlSource, IPort
	{
		private readonly GenTlProducer _p;
		private readonly IntPtr _device, _port;
		private readonly string _id;

		public Source(GenTlProducer producer, string interfaceId, string deviceId)
		{
			_p = producer;
			_id = deviceId;
			IntPtr hDevice, hPort;
			var hInterface = producer.Interface(interfaceId);
			int opened;
			fixed (byte* id = Encoding.UTF8.GetBytes(deviceId + "\0")) opened = producer._ifOpenDevice(hInterface, id, 3 /* control access */, &hDevice);
			if (opened is AccessDenied or ResourceInUse)
				producer.Check(opened, "The camera is in use by another process: the vendor's viewer (SpinView, Baumer Camera Explorer), a second device of this server on the same camera, " +
					"or an earlier LabOrchestra.Server that has not ended (Task Manager). End it, or unplug the camera and plug it in again; the device connects again by itself. ");
			producer.Check(opened);
			_device = hDevice;
			Interlocked.Increment(ref producer._openCameras);
			try
			{
				producer.Check(producer._devGetPort(hDevice, &hPort));
				_port = hPort;
				Xml = ReadXml();
			}
			catch
			{
				// a camera left open refuses every later open: close it again
				Close();
				throw;
			}
		}

		private bool _closed;

		private void Close()
		{
			if (_closed) return;
			_closed = true;
			Interlocked.Decrement(ref _p._openCameras);
			_p.Check(_p._devClose(_device), "Closing the camera failed, so it may stay taken until the server is restarted. ");
		}

		public string Xml { get; }
		public IPort Port => this;
		public string Description => _id;

		public long TimestampFrequency
		{
			get
			{
				// DEVICE_INFO_TIMESTAMP_FREQUENCY (9, UINT64)
				if (_p._devGetInfo == null) return 0;
				int type;
				ulong frequency = 0;
				var length = (nuint)8;
				return _p._devGetInfo(_device, 9, &type, (byte*)&frequency, &length) == Success && length == 8 ? (long)(frequency & long.MaxValue) : 0;
			}
		}

		public void Read(long address, Span<byte> buffer)
		{
			fixed (byte* b = buffer) { var size = (nuint)buffer.Length; _p.Check(_p._gcReadPort(_port, address, b, &size)); }
		}

		public void Write(long address, ReadOnlySpan<byte> data)
		{
			fixed (byte* b = data) { var size = (nuint)data.Length; _p.Check(_p._gcWritePort(_port, address, b, &size)); }
		}

		/// <summary>The description file of the camera: its address is in the URL of the port (<c>local:///name.xml;0x1000;0x4000</c>, or a file).</summary>
		private string ReadXml()
		{
			var buffer = stackalloc byte[2048];
			var size = (nuint)2048;
			_p.Check(_p._gcGetPortUrl(_port, buffer, &size));
			var url = Text(buffer, size, 2048);
			byte[] content;
			if (url.StartsWith("local:", StringComparison.OrdinalIgnoreCase))
			{
				var parts = url[(url.IndexOf("//", StringComparison.Ordinal) + 2)..].Split('?')[0].Split(';');
				if (parts.Length < 3) throw new GenTlException(-1009, $"The camera's description address '{url}' is not understood");
				var address = Convert.ToInt64(parts[1].Trim().Replace("0x", "", StringComparison.OrdinalIgnoreCase), 16);
				var length = Convert.ToInt32(parts[2].Trim().Replace("0x", "", StringComparison.OrdinalIgnoreCase), 16);
				content = new byte[length];
				Read(address, content);
				if (parts[0].EndsWith(".zip", StringComparison.OrdinalIgnoreCase) || (content.Length > 1 && content[0] == 'P' && content[1] == 'K'))
				{
					using var zip = new ZipArchive(new MemoryStream(content));
					using var entry = zip.Entries[0].Open();
					using var text = new MemoryStream();
					entry.CopyTo(text);
					content = text.ToArray();
				}
			}
			else if (url.StartsWith("file:", StringComparison.OrdinalIgnoreCase)) content = File.ReadAllBytes(new Uri(url).LocalPath);
			else throw new GenTlException(-1003, $"The camera's description is at '{url}', which is not supported (local: and file: are)");
			var xml = Encoding.UTF8.GetString(content).TrimEnd('\0', ' ', '\r', '\n');
			return xml.TrimStart('﻿');
		}

		public IGenTlStream OpenStream(long payloadSize, int bufferCount)
		{
			var buffer = stackalloc byte[512];
			var size = (nuint)512;
			uint streams;
			_p.Check(_p._devGetNumDataStreams(_device, &streams));
			if (streams == 0) throw new GenTlException(-1003, "The camera has no data stream");
			_p.Check(_p._devGetDataStreamId(_device, 0, buffer, &size));
			IntPtr hStream;
			_p.Check(_p._devOpenDataStream(_device, buffer, &hStream));
			return new Stream(_p, hStream, payloadSize, bufferCount);
		}

		public void Dispose() => Close();
	}

	private sealed class Stream : IGenTlStream
	{
		private readonly GenTlProducer _p;
		private readonly IntPtr _stream, _event;
		private readonly List<(IntPtr Handle, IntPtr Memory)> _buffers = [];

		public Stream(GenTlProducer producer, IntPtr stream, long payload, int count)
		{
			(_p, _stream) = (producer, stream);
			try
			{
				IntPtr hEvent;
				producer.Check(producer._gcRegisterEvent(stream, 1 /* EVENT_NEW_BUFFER */, &hEvent));
				_event = hEvent;
				// the producer's own size of a buffer, which may be larger than the camera's PayloadSize: a USB3 Vision producer reads the last
				// part of a frame in whole packets of 1024 bytes, and Spinnaker refused to start (GC_ERR_NO_DATA, -1008) with buffers of a
				// region whose bytes were no multiple of 1024 (GenTL.h v1.5: STREAM_INFO_PAYLOAD_SIZE 7, SIZET; STREAM_INFO_BUF_ALIGNMENT 13,
				// SIZET; STREAM_INFO_BUF_ANNOUNCE_MIN 12, SIZET). A buffer larger than needed is harmless: the filled size says what is in it.
				payload = Math.Max(payload, Info(7));
				var alignment = Info(13) is var a and > 4096 && (a & (a - 1)) == 0 ? a : 4096;
				payload = (payload + alignment - 1) / alignment * alignment;
				count = (int)Math.Max(count, Math.Min(Info(12), 4096));
				BufferSize = payload;
				for (var i = 0; i < count; i++)
				{
					var memory = (IntPtr)NativeMemory.AlignedAlloc((nuint)payload, (nuint)alignment);
					IntPtr handle;
					var code = producer._dsAnnounceBuffer(stream, memory, (nuint)payload, IntPtr.Zero, &handle);
					if (code != Success) { NativeMemory.AlignedFree((void*)memory); producer.Check(code); }
					_buffers.Add((handle, memory));
					producer.Check(producer._dsQueueBuffer(stream, handle));
				}
			}
			catch
			{
				// a stream left open refuses the next attempt ("resource in use")
				Dispose();
				throw;
			}
		}

		/// <summary>A SIZET of DSGetInfo, or 0 when the producer does not give it.</summary>
		private long Info(int command)
		{
			int type;
			nuint value = 0;
			var length = (nuint)sizeof(nuint);
			return _p._dsGetInfo(_stream, command, &type, (byte*)&value, &length) == Success && length == (nuint)sizeof(nuint) ? (long)value : 0;
		}

		public long BufferSize { get; private set; }

		public void Start() => _p.Check(_p._dsStartAcquisition(_stream, 0, ulong.MaxValue));
		public void Stop() { _p._dsStopAcquisition(_stream, 0 /* ACQ_STOP_FLAGS_DEFAULT */); _p._dsFlushQueue(_stream, 4 /* ACQ_QUEUE_ALL_DISCARD */); }

		public GenTlBuffer? Wait(int milliseconds)
		{
			var data = stackalloc byte[16]; // EVENT_NEW_BUFFER_DATA: the buffer handle and the user pointer
			var size = (nuint)16;
			var code = _p._eventGetData(_event, data, &size, (ulong)milliseconds);
			if (code is Timeout or NoData) return null;
			_p.Check(code);
			var handle = *(IntPtr*)data;
			var buffer = _buffers.First(b => b.Handle == handle);
			// (numbers of GenTL.h, v1.5): BUFFER_INFO_SIZE_FILLED (9, SIZET), BUFFER_INFO_FRAMEID (16, UINT64), BUFFER_INFO_IS_INCOMPLETE (7, BOOL8)
			int type;
			ulong filled = 0, id = 0;
			byte incomplete = 0;
			var length = (nuint)sizeof(nuint);
			var filledSize = _p._dsGetBufferInfo(_stream, handle, 9, &type, (byte*)&filled, &length) == Success ? (long)filled : -1;
			length = 8;
			var frameId = _p._dsGetBufferInfo(_stream, handle, 16, &type, (byte*)&id, &length) == Success && length == 8 ? (long)(id & long.MaxValue) : -1;
			length = 1;
			var broken = _p._dsGetBufferInfo(_stream, handle, 7, &type, &incomplete, &length) == Success && incomplete != 0;
			// BUFFER_INFO_TIMESTAMP_NS (28, UINT64, GenTL 1.4), else BUFFER_INFO_TIMESTAMP (3, UINT64, ticks of the device's clock)
			ulong ns = 0, ticks = 0;
			length = 8;
			var timestampNs = _p._dsGetBufferInfo(_stream, handle, 28, &type, (byte*)&ns, &length) == Success && length == 8 && ns != 0 ? (long)(ns & long.MaxValue) : -1;
			length = 8;
			var timestampTicks = timestampNs < 0 && _p._dsGetBufferInfo(_stream, handle, 3, &type, (byte*)&ticks, &length) == Success && length == 8 && ticks != 0 ? (long)(ticks & long.MaxValue) : -1;
			return new GenTlBuffer(handle, buffer.Memory, filledSize, frameId, broken, timestampNs, timestampTicks);
		}

		public void Requeue(GenTlBuffer buffer) => _p._dsQueueBuffer(_stream, buffer.Handle);

		public long Underruns()
		{
			// STREAM_INFO_NUM_UNDERRUN (2, UINT64): buffers (frames) lost because the input pool was empty
			int type;
			ulong count = 0;
			var length = (nuint)8;
			return _p._dsGetInfo(_stream, 2, &type, (byte*)&count, &length) == Success && length == 8 ? (long)(count & long.MaxValue) : -1;
		}

		private bool _disposed;

		public void Dispose()
		{
			if (_disposed) return;
			_disposed = true;
			if (_event != IntPtr.Zero)
			{
				try { _p._eventKill(_event); } catch { }
				try { _p._gcUnregisterEvent(_stream, 1); } catch { }
			}
			foreach (var (handle, memory) in _buffers)
			{
				IntPtr a, b;
				_p._dsRevokeBuffer(_stream, handle, &a, &b);
				NativeMemory.AlignedFree((void*)memory);
			}
			_buffers.Clear();
			_p._dsClose(_stream);
		}
	}
}
