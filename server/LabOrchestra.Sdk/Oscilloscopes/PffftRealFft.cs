using System.Runtime.InteropServices;
using Microsoft.Extensions.Logging;

namespace LabOrchestra.Sdk.Oscilloscopes;

/// <summary>pffft (SIMD, single precision) through P/Invoke. Buffers are aligned native memory; the input is filled in place.</summary>
internal sealed unsafe class PffftRealFft : IRealFft, IDisposable
{
	[DllImport("pffft")] private static extern nint pffft_new_setup(int n, int transform);
	[DllImport("pffft")] private static extern void pffft_destroy_setup(nint setup);
	[DllImport("pffft")] private static extern nint pffft_aligned_malloc(nuint bytes);
	[DllImport("pffft")] private static extern void pffft_aligned_free(nint pointer);
	[DllImport("pffft")] private static extern void pffft_transform_ordered(nint setup, nint input, nint output, nint work, int direction);

	private readonly nint _setup, _input, _output, _work;
	private readonly int _n;

	// once, before any instance: a static constructor runs once and other threads wait for it (a flag let a second device starting at the same time
	// call pffft before the first had installed the resolver, and it fell back to the managed FFT)
	static PffftRealFft() => InstallResolver();

	public PffftRealFft(int n)
	{
		_n = n;
		_setup = pffft_new_setup(n, 0);
		if (_setup == 0) throw new ArgumentException($"pffft does not support the FFT length {n}");
		_input = pffft_aligned_malloc((nuint)n * sizeof(float));
		_output = pffft_aligned_malloc((nuint)n * sizeof(float));
		_work = pffft_aligned_malloc((nuint)n * sizeof(float));
	}

	public int Size => _n;
	public Span<float> Input => new((void*)_input, _n);

	public void Power(Span<float> power, float scale)
	{
		pffft_transform_ordered(_setup, _input, _output, _work, 0);
		var o = (float*)_output;
		power[0] = o[0] * o[0] * scale; // ordered format: DC and Nyquist share the first pair
		power[_n / 2] = o[1] * o[1] * scale;
		for (var k = 1; k < _n / 2; k++) power[k] = (o[2 * k] * o[2 * k] + o[2 * k + 1] * o[2 * k + 1]) * scale;
	}

	public void Dispose()
	{
		pffft_destroy_setup(_setup);
		pffft_aligned_free(_input);
		pffft_aligned_free(_output);
		pffft_aligned_free(_work);
	}

	private static void InstallResolver()
	{
		// the server brings pffft (the plugins share the server's SDK, so they share its pffft): next to the SDK, or in the server's plugins folder, where the
		// server's build and the release put it; a plugin author's own build has none, and the managed FFT is used
		var assembly = typeof(PffftRealFft).Assembly;
		var folder = Path.GetDirectoryName(assembly.Location) ?? AppContext.BaseDirectory;
		NativeLibrary.SetDllImportResolver(assembly, (name, _, _) =>
		{
			if (name != "pffft") return 0;
			var file = OperatingSystem.IsWindows() ? "pffft.dll" : OperatingSystem.IsMacOS() ? "libpffft.dylib" : "libpffft.so";
			foreach (var path in new[] { Path.Combine(folder, file), Path.Combine(folder, "plugins", file) })
				if (File.Exists(path) && NativeLibrary.TryLoad(path, out var handle)) return handle;
			return 0;
		});
	}
}

internal static class FftFactory
{
	private static int _reported;

	/// <summary>pffft where it is available (built next to the plugin), otherwise the managed FFT (about 30 times slower).</summary>
	public static IRealFft Create(int n, ILogger? log = null)
	{
		if (n >= 32 && Environment.GetEnvironmentVariable("LABORCHESTRA_MANAGED_FFT") is null)
		{
			try { return new PffftRealFft(n); }
			catch (Exception e) when (e is DllNotFoundException or EntryPointNotFoundException or BadImageFormatException or ArgumentException)
			{
				if (Interlocked.Exchange(ref _reported, 1) == 0) log?.LogWarning("pffft is not available ({Message}); using the slower managed FFT", e.Message);
			}
		}
		return new ManagedRealFft(n);
	}
}
