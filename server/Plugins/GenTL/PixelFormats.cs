namespace LabOrchestra.Plugins.GenTL;

/// <summary>The monochrome pixel formats of GenICam's naming convention (PFNC) turned into 16 bit values (what the frames of the pipeline hold).</summary>
internal static unsafe class PixelFormats
{
	/// <summary>The significant bits of a format, or 0 if it is not a monochrome format that this driver reads.</summary>
	public static int BitDepth(string format) => format switch
	{
		"Mono8" => 8, "Mono10" or "Mono10p" or "Mono10Packed" => 10, "Mono12" or "Mono12p" or "Mono12Packed" => 12,
		"Mono14" or "Mono14p" => 14, "Mono16" => 16, _ => 0,
	};

	/// <summary>How many bytes <paramref name="pixels"/> pixels take in the format.</summary>
	public static long Bytes(string format, long pixels) => format switch
	{
		"Mono8" => pixels,
		"Mono10" or "Mono12" or "Mono14" or "Mono16" => pixels * 2,
		"Mono10p" or "Mono10Packed" => (pixels * 10 + 7) / 8,
		"Mono12p" or "Mono12Packed" => (pixels * 12 + 7) / 8,
		"Mono14p" => (pixels * 14 + 7) / 8,
		_ => throw new NotSupportedException($"The pixel format {format} is not supported (monochrome formats are: Mono8, Mono10, Mono12, Mono14, Mono16 and the packed Mono10p, Mono12p, Mono14p, Mono12Packed)"),
	};

	public static void ToMono16(byte* source, long sourceBytes, string format, Span<ushort> destination)
	{
		var pixels = destination.Length;
		if (sourceBytes < Bytes(format, pixels)) throw new InvalidDataException($"The buffer has {sourceBytes} bytes, {Bytes(format, pixels)} are needed for {pixels} pixels of {format}");
		switch (format)
		{
			case "Mono8":
				for (var i = 0; i < pixels; i++) destination[i] = source[i];
				break;
			case "Mono10": case "Mono12": case "Mono14": case "Mono16":
				new ReadOnlySpan<byte>(source, pixels * 2).CopyTo(System.Runtime.InteropServices.MemoryMarshal.AsBytes(destination));
				break;
			case "Mono12Packed": // GigE Vision: byte 0 holds the high 8 bits of pixel 0, byte 1 the low 4 bits of both, byte 2 the high 8 bits of pixel 1
				for (var i = 0; i + 1 < pixels + 1; i += 2)
				{
					var o = i / 2 * 3;
					destination[i] = (ushort)((source[o] << 4) | (source[o + 1] & 0xF));
					if (i + 1 < pixels) destination[i + 1] = (ushort)((source[o + 2] << 4) | (source[o + 1] >> 4));
				}
				break;
			case "Mono10p": case "Mono12p": case "Mono14p": case "Mono10Packed":
			{
				var bits = BitDepth(format);
				long bit = 0;
				for (var i = 0; i < pixels; i++, bit += bits) // little-endian bit stream, the first pixel in the lowest bits
				{
					var o = (int)(bit >> 3);
					var shift = (int)(bit & 7);
					uint word = (uint)(source[o] | (o + 1 < sourceBytes ? source[o + 1] << 8 : 0) | (o + 2 < sourceBytes ? source[o + 2] << 16 : 0));
					destination[i] = (ushort)((word >> shift) & ((1u << bits) - 1));
				}
				break;
			}
			default: throw new NotSupportedException($"The pixel format {format} is not supported");
		}
	}
}
