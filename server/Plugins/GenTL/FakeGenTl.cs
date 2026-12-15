using System.Diagnostics;
using System.Text;
using LabOrchestra.Plugins.GenTL.GenApi;

namespace LabOrchestra.Plugins.GenTL;

/// <summary>A camera that exists only in memory, with registers and a description like a GigE Vision camera's (standard feature names, a command to start, a converter for the
/// exposure; nodes in groups and bits of a StructReg, as Baumer's cameras have them): it makes the GenApi code and the driver testable without a producer and without hardware. The frames are a gradient that moves with the frame number.</summary>
internal sealed class FakeGenTlSource : IGenTlSource, IPort
{
	public const string DescriptionXml = """
<?xml version="1.0" encoding="utf-8"?>
<RegisterDescription ModelName="Fake" VendorName="LabOrchestra" xmlns="http://www.genicam.org/GenApi/Version_1_0">
  <Category Name="Root"><pFeature>DeviceControl</pFeature><pFeature>ImageFormatControl</pFeature><pFeature>AcquisitionControl</pFeature><pFeature>AnalogControl</pFeature><pFeature>TransportLayerControl</pFeature></Category>
  <Category Name="DeviceControl"><pFeature>DeviceModelName</pFeature></Category>
  <Category Name="ImageFormatControl"><pFeature>WidthMax</pFeature><pFeature>HeightMax</pFeature><pFeature>Width</pFeature><pFeature>Height</pFeature><pFeature>OffsetX</pFeature><pFeature>OffsetY</pFeature><pFeature>PixelFormat</pFeature></Category>
  <Category Name="AcquisitionControl"><pFeature>AcquisitionStart</pFeature><pFeature>AcquisitionStop</pFeature><pFeature>ExposureTime</pFeature><pFeature>AcquisitionFrameRateEnable</pFeature><pFeature>AcquisitionFrameRate</pFeature></Category>
  <Category Name="AnalogControl"><pFeature>Gain</pFeature></Category>
  <Category Name="TransportLayerControl"><pFeature>PayloadSize</pFeature><pFeature>TLParamsLocked</pFeature></Category>

  <Group Comment="Features">
  <StringReg Name="DeviceModelName"><Address>0x100</Address><Length>32</Length><AccessMode>RO</AccessMode></StringReg>
  <Integer Name="WidthMax"><pValue>WidthMaxReg</pValue><ImposedAccessMode>RO</ImposedAccessMode></Integer>
  <Integer Name="HeightMax"><pValue>HeightMaxReg</pValue><ImposedAccessMode>RO</ImposedAccessMode></Integer>
  <Integer Name="Width"><pValue>WidthReg</pValue><Min>20</Min><pMax>WidthLimit</pMax><Inc>12</Inc><pIsLocked>TLParamsLocked</pIsLocked></Integer>
  <Integer Name="Height"><pValue>HeightReg</pValue><Min>16</Min><pMax>HeightLimit</pMax><Inc>2</Inc><pIsLocked>TLParamsLocked</pIsLocked></Integer>
  <Integer Name="OffsetX"><pValue>OffsetXReg</pValue><Min>0</Min><pMax>OffsetXLimit</pMax><Inc>4</Inc><pIsLocked>TLParamsLocked</pIsLocked></Integer>
  <Integer Name="OffsetY"><pValue>OffsetYReg</pValue><Min>0</Min><pMax>OffsetYLimit</pMax><Inc>2</Inc><pIsLocked>TLParamsLocked</pIsLocked></Integer>
  <IntSwissKnife Name="WidthLimit"><pVariable Name="M">WidthMaxReg</pVariable><pVariable Name="O">OffsetXReg</pVariable><Formula>M - O</Formula></IntSwissKnife>
  <IntSwissKnife Name="HeightLimit"><pVariable Name="M">HeightMaxReg</pVariable><pVariable Name="O">OffsetYReg</pVariable><Formula>M - O</Formula></IntSwissKnife>
  <IntSwissKnife Name="OffsetXLimit"><pVariable Name="M">WidthMaxReg</pVariable><pVariable Name="W">WidthReg</pVariable><Formula>M - W</Formula></IntSwissKnife>
  <IntSwissKnife Name="OffsetYLimit"><pVariable Name="M">HeightMaxReg</pVariable><pVariable Name="H">HeightReg</pVariable><Formula>M - H</Formula></IntSwissKnife>
  <Group Comment="Image format">
  <Enumeration Name="PixelFormat"><EnumEntry Name="Mono8"><Value>0x01080001</Value></EnumEntry><EnumEntry Name="Mono12"><Value>0x01100005</Value></EnumEntry><EnumEntry Name="Mono16"><Value>0x01100007</Value></EnumEntry><pValue>PixelFormatReg</pValue><pIsLocked>TLParamsLocked</pIsLocked></Enumeration>
  </Group>
  <Command Name="AcquisitionStart"><pValue>AcquisitionStartReg</pValue><CommandValue>1</CommandValue></Command>
  <Command Name="AcquisitionStop"><pValue>AcquisitionStopReg</pValue><CommandValue>1</CommandValue></Command>
  <Float Name="ExposureTime"><pValue>ExposureConverter</pValue><Min>10</Min><Max>1000000</Max><Unit>us</Unit></Float>
  <Converter Name="ExposureConverter"><pVariable Name="K">Kilo</pVariable><FormulaTo>FROM * 1000</FormulaTo><FormulaFrom>TO / 1000</FormulaFrom><pValue>ExposureNs</pValue></Converter>
  <Integer Name="Kilo"><Value>1000</Value></Integer>
  <Boolean Name="AcquisitionFrameRateEnable"><pValue>FrameRateEnableReg</pValue></Boolean>
  <Float Name="AcquisitionFrameRate"><pValue>FrameRateReg</pValue><Min>0.1</Min><Max>5000</Max><Unit>Hz</Unit></Float>
  <Float Name="Gain"><pValue>GainReg</pValue><Min>0</Min><Max>24</Max><Unit>dB</Unit></Float>
  <Float Name="Tint"><pValue>GainReg</pValue><Min>0</Min><pMax>TintMax</pMax></Float>
  <Float Name="Hue"><pValue>GainReg</pValue><Min>0</Min><pMax>HueMax</pMax></Float>
  <SwissKnife Name="HueMax"><pVariable Name="KNOWN">Kilo</pVariable><Expression Name="DOUBLE">KNOWN * 2</Expression><Formula>DOUBLE + 1</Formula></SwissKnife>
  <SwissKnife Name="TintMax"><pVariable Name="KNOWN">Kilo</pVariable><Formula>KNOWN + UNDECLARED</Formula></SwissKnife>
  <IntSwissKnife Name="PayloadSize"><pVariable Name="W">WidthReg</pVariable><pVariable Name="H">HeightReg</pVariable><pVariable Name="F">PixelFormatReg</pVariable><Formula>W * H * ((F=0x01080001)?(1):((F=0x01100005)?(2):(2)))</Formula></IntSwissKnife>
  <Integer Name="TLParamsLocked"><pValue>LockedReg</pValue><Min>0</Min><Max>1</Max></Integer>
  </Group>

  <IntReg Name="WidthReg"><Address>0x00</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Sign>Unsigned</Sign><Endianess>LittleEndian</Endianess></IntReg>
  <IntReg Name="HeightReg"><Address>0x04</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Sign>Unsigned</Sign><Endianess>LittleEndian</Endianess></IntReg>
  <IntReg Name="OffsetXReg"><Address>0x08</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Sign>Unsigned</Sign><Endianess>LittleEndian</Endianess></IntReg>
  <IntReg Name="OffsetYReg"><Address>0x0C</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Sign>Unsigned</Sign><Endianess>LittleEndian</Endianess></IntReg>
  <IntReg Name="PixelFormatReg"><Address>0x10</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Sign>Unsigned</Sign><Endianess>BigEndian</Endianess></IntReg>
  <IntReg Name="ExposureNs"><Address>0x14</Address><Length>8</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Sign>Unsigned</Sign><Endianess>LittleEndian</Endianess></IntReg>
  <FloatReg Name="GainReg"><Address>0x20</Address><Length>8</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>LittleEndian</Endianess></FloatReg>
  <FloatReg Name="FrameRateReg"><Address>0x28</Address><Length>8</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>LittleEndian</Endianess></FloatReg>
  <IntReg Name="AcquisitionStartReg"><Address>0x30</Address><Length>4</Length><AccessMode>WO</AccessMode><pPort>Device</pPort><Sign>Unsigned</Sign><Endianess>LittleEndian</Endianess></IntReg>
  <IntReg Name="AcquisitionStopReg"><Address>0x34</Address><Length>4</Length><AccessMode>WO</AccessMode><pPort>Device</pPort><Sign>Unsigned</Sign><Endianess>LittleEndian</Endianess></IntReg>
  <Group Comment="Bit registers">
  <StructReg Comment="Locks"><Address>0x38</Address><Length>4</Length><AccessMode>RO</AccessMode><pPort>Device</pPort><Endianess>LittleEndian</Endianess>
    <StructEntry Name="LockedReg"><AccessMode>RW</AccessMode><Sign>Unsigned</Sign><Bit>0</Bit></StructEntry>
    <StructEntry Name="LockedSpareReg"><Bit>1</Bit></StructEntry>
  </StructReg>
  <StructReg Comment="Frame rate"><Address>0x44</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Sign>Unsigned</Sign><Endianess>LittleEndian</Endianess>
    <StructEntry Name="FrameRateEnableReg"><Bit>0</Bit></StructEntry>
  </StructReg>
  </Group>
  <IntReg Name="WidthMaxReg"><Address>0x3C</Address><Length>4</Length><AccessMode>RO</AccessMode><pPort>Device</pPort><Sign>Unsigned</Sign><Endianess>LittleEndian</Endianess></IntReg>
  <IntReg Name="HeightMaxReg"><Address>0x40</Address><Length>4</Length><AccessMode>RO</AccessMode><pPort>Device</pPort><Sign>Unsigned</Sign><Endianess>LittleEndian</Endianess></IntReg>
</RegisterDescription>
""";

	private readonly byte[] _memory = new byte[0x200];
	private volatile bool _acquiring;
	private readonly int _width, _height;

	public FakeGenTlSource(int width, int height, double frameRate)
	{
		(_width, _height) = (width, height);
		Set32(0x00, (uint)width); Set32(0x04, (uint)height);
		Set32(0x3C, (uint)width); Set32(0x40, (uint)height);
		_memory[0x10] = 0x01; _memory[0x11] = 0x10; _memory[0x12] = 0x00; _memory[0x13] = 0x05; // PixelFormat Mono12 (big endian register)
		BitConverter.GetBytes(10_000_000UL).CopyTo(_memory, 0x14); // 10 ms in ns
		BitConverter.GetBytes(0.0).CopyTo(_memory, 0x20);
		BitConverter.GetBytes(frameRate).CopyTo(_memory, 0x28);
		Set32(0x44, 1); // AcquisitionFrameRateEnable on
		Encoding.ASCII.GetBytes($"Fake GenICam {width}x{height}").CopyTo(_memory, 0x100);
	}

	private void Set32(int at, uint value) => BitConverter.GetBytes(value).CopyTo(_memory, at);
	private uint Get32(int at) => BitConverter.ToUInt32(_memory, at);

	public string Xml => FlirNames ? DescriptionXml.Replace("AcquisitionFrameRateEnable<", "AcquisitionFrameRateEnabled<").Replace("\"AcquisitionFrameRateEnable\"", "\"AcquisitionFrameRateEnabled\"") : DescriptionXml;

	/// <summary>FLIR's name of the frame rate switch, AcquisitionFrameRateEnabled.</summary>
	internal bool FlirNames { get; set; }
	public IPort Port => this;
	public string Description => "fake";

	/// <summary>Time stamps in ticks of 8 ns, as older GigE cameras give them (and no BUFFER_INFO_TIMESTAMP_NS), so that the conversion is what is tested.</summary>
	public long TimestampFrequency => 125_000_000;
	internal bool Acquiring => _acquiring;
	internal int Width => (int)Get32(0x00);
	internal int Height => (int)Get32(0x04);
	internal bool Mono8 => _memory[0x11] == 0x08;
	/// <summary>The rate frames come at: AcquisitionFrameRate, or with AcquisitionFrameRateEnable off one frame per exposure (free running).</summary>
	internal double FrameRate { get { lock (_memory) return (Get32(0x44) & 1) != 0 ? BitConverter.ToDouble(_memory, 0x28) : Math.Min(5000, 1e9 / Math.Max(1, BitConverter.ToUInt64(_memory, 0x14))); } }
	internal double ExposureMs { get { lock (_memory) return BitConverter.ToUInt64(_memory, 0x14) / 1e6; } }

	public void Read(long address, Span<byte> buffer)
	{
		lock (_memory) _memory.AsSpan((int)address, buffer.Length).CopyTo(buffer);
	}

	public void Write(long address, ReadOnlySpan<byte> data)
	{
		lock (_memory)
		{
			if (address is 0x3C or 0x40) throw new IOException("Read-only register");
			data.CopyTo(_memory.AsSpan((int)address));
			if (address == 0x30) _acquiring = true;
			if (address == 0x34) _acquiring = false;
		}
	}

	public IGenTlStream OpenStream(long payloadSize, int bufferCount) => new FakeStream(this, payloadSize, bufferCount);

	/// <summary>Every n-th frame is lost on the way, as a GigE camera's frame is when packets go missing: its number is skipped (0: none).</summary>
	internal int LoseEvery { get; set; }

	/// <summary>Every n-th frame that is due is skipped before it is numbered: the frame numbers run on, the clock shows the gap (0: none).</summary>
	internal int SkipEvery { get; set; }

	/// <summary>The frame before every n-th one is stamped 0.35 periods early, the n-th one 0.35 periods late: jitter of the time stamps, nothing lost (0: none).</summary>
	internal int JitterEvery { get; set; }

	public void Dispose() { }

	private sealed unsafe class FakeStream : IGenTlStream
	{
		private readonly FakeGenTlSource _source;
		private readonly Queue<(IntPtr Handle, IntPtr Memory)> _free = new();
		private readonly List<IntPtr> _all = [];
		private readonly long _payload;
		public long BufferSize => _payload;
		private long _frame;
		private long _next;
		private long _due, _id, _underruns; // frames that were due (the clock), the camera's number of the frame (every frame due takes one, unless skipped before numbering), those lost for want of a free buffer

		public FakeStream(FakeGenTlSource source, long payload, int count)
		{
			(_source, _payload) = (source, payload);
			for (var i = 0; i < count; i++)
			{
				var memory = (IntPtr)System.Runtime.InteropServices.NativeMemory.AlignedAlloc((nuint)payload, 64);
				_all.Add(memory);
				_free.Enqueue((memory, memory));
			}
		}

		public void Start() => _next = Stopwatch.GetTimestamp();
		public void Stop() { }

		public GenTlBuffer? Wait(int milliseconds)
		{
			var deadline = Stopwatch.GetTimestamp() + milliseconds * Stopwatch.Frequency / 1000;
			var period = (long)(Stopwatch.Frequency / Math.Max(0.1, _source.FrameRate));
			if (!_source.Acquiring) { Thread.Sleep(Math.Min(milliseconds, 10)); return null; }
			if (_next == 0) _next = Stopwatch.GetTimestamp();
			while (Stopwatch.GetTimestamp() < _next)
			{
				if (Stopwatch.GetTimestamp() > deadline) return null;
				Thread.Sleep(1);
			}
			_next += period;
			var due = ++_due;
			if (_source.SkipEvery > 0 && due % _source.SkipEvery == 0) return null; // skipped before it got a number: only the clock shows it
			var id = ++_id;
			if (_source.LoseEvery > 0 && id % _source.LoseEvery == 0) return null; // lost on the way: the next frame's number shows the gap
			(IntPtr Handle, IntPtr Memory) buffer;
			lock (_free)
			{
				if (!_free.TryDequeue(out buffer)) { Interlocked.Increment(ref _underruns); return null; } // none free: this frame is lost, as a camera would
			}
			Fill((byte*)buffer.Memory);
			// the camera's clock: started long before this acquisition, exactly one period per frame that was due
			var slots = due + (_source.JitterEvery > 0 ? (due % _source.JitterEvery) switch { 0 => 0.35, var r when r == _source.JitterEvery - 1 => -0.35, _ => 0.0 } : 0.0);
			var ticks = 1_000_000_000_000L + (long)Math.Round(slots * 125_000_000.0 / Math.Max(0.1, _source.FrameRate));
			return new GenTlBuffer(buffer.Handle, buffer.Memory, _payload, id, TimestampTicks: ticks);
		}

		private void Fill(byte* memory)
		{
			var w = _source.Width;
			var h = _source.Height;
			var mono8 = _source.Mono8;
			var n = _frame++;
			for (var y = 0; y < h; y++)
				for (var x = 0; x < w; x++)
				{
					var value = (x * 8 + y * 2 + (int)(n * 16)) & 0xFFF;
					if (mono8) memory[y * w + x] = (byte)(value >> 4);
					else ((ushort*)memory)[y * w + x] = (ushort)value;
				}
		}

		public void Requeue(GenTlBuffer buffer) { lock (_free) _free.Enqueue((buffer.Handle, buffer.Data)); }

		public long Underruns() => Interlocked.Read(ref _underruns);

		public void Dispose()
		{
			foreach (var memory in _all) System.Runtime.InteropServices.NativeMemory.AlignedFree((void*)memory);
		}
	}
}
