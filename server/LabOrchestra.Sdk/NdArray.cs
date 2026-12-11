using System.Globalization;
using System.Runtime.InteropServices;

namespace LabOrchestra.Sdk;

/// <summary>
/// An array of numbers in an action's result (an image, a spectrum): a Python script gets a numpy array of it with this shape, other clients the
/// dictionary <c>{"ndarray": {"dtype", "shape", "data"}}</c>. Compact on the wire (the bytes as they are), unlike a list of numbers.
/// At most <see cref="MaxBytes"/> of data: return a part of anything larger (and record what is needed whole).
/// </summary>
/// <example><code>[Action] public NdArray GetSpectrum() => NdArray.Of&lt;float&gt;(_latest, _latest.Length);</code></example>
public sealed class NdArray
{
	/// <summary>The most bytes of data an array may have (16 MB): a message to a client carries at most 16 MiB, and the result needs some of it for
	/// itself. Larger results would also hold up everything else sent to that client, such as the reply to a stop.</summary>
	public const int MaxBytes = 16_000_000;

	/// <summary>A size in bytes as people read it (<c>16.8 MB</c>), for the messages of actions that refuse a part too large.</summary>
	public static string Megabytes(long bytes) => (bytes / 1e6).ToString("0.#", CultureInfo.InvariantCulture) + " MB";

	/// <summary>The type of an element as numpy writes it: byte order, kind and size (<c>&lt;u2</c> is an unsigned 16-bit number, little endian).</summary>
	public string Dtype { get; }

	/// <summary>The length of each axis, the first one outermost (an image is height, width).</summary>
	public IReadOnlyList<int> Shape { get; }

	/// <summary>The elements, the last axis fastest (an image row by row).</summary>
	public byte[] Data { get; }

	/// <param name="dtype">The element type as numpy writes it (<c>&lt;u2</c>, <c>&lt;f4</c>, <c>|u1</c>).</param>
	/// <param name="shape">The length of each axis.</param>
	/// <param name="data">The elements; their number of bytes must fit the shape and the element size.</param>
	public NdArray(string dtype, IReadOnlyList<int> shape, byte[] data)
	{
		var size = dtype.Length >= 3 && int.TryParse(dtype.AsSpan(2), out var s) ? s : throw new ArgumentException($"'{dtype}' is not a numpy element type such as <u2 or <f4");
		if (shape.Any(n => n < 0)) throw new ArgumentException("The length of an axis cannot be negative");
		var count = shape.Aggregate(1L, (a, n) => a * n);
		if (count * size != data.Length) throw new ArgumentException($"{data.Length} bytes do not fit the shape ({string.Join(", ", shape)}) of {size}-byte elements");
		if (data.Length > MaxBytes) throw new ArgumentException($"An array of {Megabytes(data.Length)} is larger than a result can be ({Megabytes(MaxBytes)}): ask for a part");
		(Dtype, Shape, Data) = (dtype, shape.ToArray(), data);
	}

	/// <summary>An array of the given elements (byte, sbyte, short, ushort, int, uint, long, ulong, float or double) with the given shape; the elements are copied.</summary>
	public static NdArray Of<T>(ReadOnlySpan<T> values, params int[] shape) where T : unmanaged
	{
		var dtype = default(T) switch
		{
			byte => "|u1", sbyte => "|i1", ushort => "<u2", short => "<i2", uint => "<u4", int => "<i4", ulong => "<u8", long => "<i8", float => "<f4", double => "<f8",
			_ => throw new ArgumentException($"An array of {typeof(T).Name} cannot be sent: only numbers"),
		};
		if (!BitConverter.IsLittleEndian) throw new PlatformNotSupportedException("Arrays are sent little endian");
		return new NdArray(dtype, shape.Length == 0 ? [values.Length] : shape, MemoryMarshal.AsBytes(values).ToArray());
	}
}
