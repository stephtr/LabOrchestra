/// <summary>
/// Live heterodyne demodulation of one segment of the real scope signal into amplitude and phase PSDs.
///
/// The segment is windowed and mixed with the (tracked) carrier frequency so that the carrier sits exactly at DC,
/// then transformed with a complex FFT Z. With the normalised sidebands U(f) = Z(f)/Z(0) and L(f) = Z(-f)/Z(0)
/// the small-signal model x = Re[V e^{iω_c t} (1 + a + iφ)] gives
///     A_w(f) = W0 (U + L*)/2,   Φ_w(f) = W0 (U − L*)/(2i)
/// (A_w, Φ_w = DFT of the windowed a(t), φ(t), W0 = Σw), i.e. one-sided PSDs
///     S_aa = 2 |A_w|² / (fs Σw²)  [1/Hz],   S_φφ = 2 |Φ_w|² / (fs Σw²)  [rad²/Hz].
///
/// The carrier frequency is tracked per segment: a frequency error δf makes the carrier phase run away within the
/// segment; the phase difference between the window-weighted carrier of the first and second half measures δf and
/// is removed before the FFT, so the carrier does not have to sit on an FFT bin.
/// </summary>
public sealed class Demodulator
{
	public int Length { get; }
	private readonly double[] Re, Im, Cos, Sin;
	private readonly int[] BitReverse;

	public Demodulator(int length)
	{
		if (length < 64 || (length & (length - 1)) != 0)
			throw new ArgumentException($"Demodulation needs a power-of-two segment length (got {length})");
		Length = length;
		Re = new double[length];
		Im = new double[length];
		Cos = new double[length / 2];
		Sin = new double[length / 2];
		for (int k = 0; k < length / 2; k++)
		{
			Cos[k] = Math.Cos(2 * Math.PI * k / length);
			Sin[k] = Math.Sin(2 * Math.PI * k / length);
		}
		BitReverse = new int[length];
		int bits = (int)Math.Log2(length);
		for (int i = 0; i < length; i++)
		{
			int r = 0;
			for (int b = 0; b < bits; b++) r |= ((i >> b) & 1) << (bits - 1 - b);
			BitReverse[i] = r;
		}
	}

	/// <summary>
	/// Demodulates one segment. fNominal: expected carrier (0 = strongest peak). fTrack: carrier estimate of the
	/// previous segment (0 = unknown), updated in place. Writes S_aa and S_φφ for bins 0..M into amplitude/phase
	/// (bin spacing fs/Length) and returns M+1, or 0 if no carrier was found.
	/// </summary>
	public int Process(ReadOnlySpan<float> x, ReadOnlySpan<float> window, double fs, double fNominal, ref double fTrack,
		double[] amplitude, double[] phase)
	{
		int n = Length;
		if (x.Length < n || window.Length < n) throw new ArgumentException("segment or window too short");
		double df = fs / n;

		// window sums and distance between the weighted centres of the two halves
		double w0 = 0, w2 = 0, s1 = 0, c1 = 0, s2 = 0, c2 = 0;
		for (int i = 0; i < n; i++)
		{
			double w = window[i];
			w0 += w;
			w2 += w * w;
			if (i < n / 2) { s1 += w; c1 += w * i; } else { s2 += w; c2 += w * i; }
		}
		double tau = c2 / s2 - c1 / s1;                   // samples

		bool lost = fTrack <= 0 || fTrack >= fs / 2 || (fNominal > 0 && Math.Abs(fTrack - fNominal) > 20 * df);
		if (lost) fTrack = Acquire(x, window, fs, fNominal);
		if (fTrack <= 0) return 0;

		for (int attempt = 0; attempt < 2; attempt++)
		{
			Mix(x, window, fTrack, fs);
			double delta = HalfPhaseOffset(tau, fs);
			if (Math.Abs(delta) < 0.75 * df)
			{
				Rotate(delta, fs);                        // remove the residual carrier frequency
				fTrack += delta;
				break;
			}
			if (attempt == 1) return 0;
			fTrack = Acquire(x, window, fs, fNominal);    // tracking lost → search the peak again
			if (fTrack <= 0) return 0;
		}

		Fft();
		double cRe = Re[0], cIm = Im[0], c2abs = cRe * cRe + cIm * cIm;
		if (!(c2abs > 0)) return 0;

		int m = (int)Math.Floor(Math.Min(fTrack, fs / 2 - fTrack) / df) - 2;
		m = Math.Clamp(m, 8, n / 2 - 1);
		if (amplitude.Length < m + 1 || phase.Length < m + 1) throw new ArgumentException("output arrays too short");
		double scale = 2 * w0 * w0 / (fs * w2);
		for (int k = 1; k <= m; k++)
		{
			// U = Z[k]/C, L = Z[-k]/C
			double uRe = (Re[k] * cRe + Im[k] * cIm) / c2abs, uIm = (Im[k] * cRe - Re[k] * cIm) / c2abs;
			int j = n - k;
			double lRe = (Re[j] * cRe + Im[j] * cIm) / c2abs, lIm = (Im[j] * cRe - Re[j] * cIm) / c2abs;
			// A = (U + L*)/2, Φ = (U − L*)/(2i)
			double aRe = (uRe + lRe) / 2, aIm = (uIm - lIm) / 2;
			double pRe = (uIm + lIm) / 2, pIm = -(uRe - lRe) / 2;
			amplitude[k] = scale * (aRe * aRe + aIm * aIm);
			phase[k] = scale * (pRe * pRe + pIm * pIm);
		}
		// the lowest bins hold the window's main lobe of the carrier itself – not meaningful
		for (int k = 0; k < 4; k++)
		{
			amplitude[k] = amplitude[4];
			phase[k] = phase[4];
		}
		return m + 1;
	}

	/// <summary>Coarse carrier search: strongest peak (near fNominal, if given), sub-bin by log-parabola.</summary>
	private double Acquire(ReadOnlySpan<float> x, ReadOnlySpan<float> window, double fs, double fNominal)
	{
		int n = Length;
		double df = fs / n;
		double fMix = fNominal > 0 ? fNominal : 0;
		Mix(x, window, fMix, fs);
		Fft();
		int from, to;
		if (fNominal > 0) { from = -12; to = 12; }        // around the nominal carrier (bins relative to fMix)
		else { from = 16; to = n / 2 - 16; }               // whole positive half of the real spectrum
		int best = 0;
		double bestP = -1;
		for (int k = from; k <= to; k++)
		{
			double p = Power(k);
			if (p > bestP) { bestP = p; best = k; }
		}
		if (!(bestP > 0)) return 0;
		double ym = Math.Log(Power(best - 1) + 1e-300), y0 = Math.Log(bestP), yp = Math.Log(Power(best + 1) + 1e-300);
		double denominator = ym - 2 * y0 + yp;
		double offset = denominator < 0 ? 0.5 * (ym - yp) / denominator : 0;
		double f = fMix + (best + Math.Clamp(offset, -0.5, 0.5)) * df;
		return f > 0 && f < fs / 2 ? f : 0;
	}

	private double Power(int k)
	{
		int i = ((k % Length) + Length) % Length;
		return Re[i] * Re[i] + Im[i] * Im[i];
	}

	/// <summary>Re + i·Im = x · w · e^{-i 2π f t}</summary>
	private void Mix(ReadOnlySpan<float> x, ReadOnlySpan<float> window, double f, double fs)
	{
		double theta = 2 * Math.PI * f / fs;
		double stepRe = Math.Cos(theta), stepIm = -Math.Sin(theta);
		double rotRe = 1, rotIm = 0;
		for (int i = 0; i < Length; i++)
		{
			if ((i & 255) == 0)                            // re-sync the recurrence to keep it exact
			{
				rotRe = Math.Cos(theta * i);
				rotIm = -Math.Sin(theta * i);
			}
			double v = x[i] * (double)window[i];
			Re[i] = v * rotRe;
			Im[i] = v * rotIm;
			double r = rotRe * stepRe - rotIm * stepIm;
			rotIm = rotRe * stepIm + rotIm * stepRe;
			rotRe = r;
		}
	}

	/// <summary>Residual carrier frequency from the phase advance between the two halves of the segment.</summary>
	private double HalfPhaseOffset(double tau, double fs)
	{
		double aRe = 0, aIm = 0, bRe = 0, bIm = 0;
		int half = Length / 2;
		for (int i = 0; i < half; i++) { aRe += Re[i]; aIm += Im[i]; }
		for (int i = half; i < Length; i++) { bRe += Re[i]; bIm += Im[i]; }
		double dphi = Math.Atan2(bIm * aRe - bRe * aIm, bRe * aRe + bIm * aIm);
		return dphi * fs / (2 * Math.PI * tau);
	}

	/// <summary>Multiply by e^{-i 2π δ t}.</summary>
	private void Rotate(double delta, double fs)
	{
		double theta = 2 * Math.PI * delta / fs;
		for (int i = 0; i < Length; i++)
		{
			double c = Math.Cos(theta * i), s = -Math.Sin(theta * i);
			double r = Re[i] * c - Im[i] * s;
			Im[i] = Re[i] * s + Im[i] * c;
			Re[i] = r;
		}
	}

	/// <summary>In-place forward complex FFT (radix 2), X[k] = Σ x[n] e^{-i 2π k n / N}.</summary>
	private void Fft()
	{
		int n = Length;
		for (int i = 0; i < n; i++)
		{
			int j = BitReverse[i];
			if (j > i)
			{
				(Re[i], Re[j]) = (Re[j], Re[i]);
				(Im[i], Im[j]) = (Im[j], Im[i]);
			}
		}
		for (int size = 2; size <= n; size <<= 1)
		{
			int half = size >> 1, step = n / size;
			for (int start = 0; start < n; start += size)
			{
				for (int k = 0; k < half; k++)
				{
					double wr = Cos[k * step], wi = -Sin[k * step];
					int a = start + k, b = a + half;
					double tr = Re[b] * wr - Im[b] * wi, ti = Re[b] * wi + Im[b] * wr;
					Re[b] = Re[a] - tr;
					Im[b] = Im[a] - ti;
					Re[a] += tr;
					Im[a] += ti;
				}
			}
		}
	}
}
