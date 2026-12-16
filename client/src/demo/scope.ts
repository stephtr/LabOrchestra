// The picture of the simulated oscilloscopes: a tone per channel and noise, made for the display stream in the shape the server sends it
// (see the profile Oscilloscope): the time trace, or the spectrum in dBV rms with the averaging of the settings. Like the C# simulated
// oscilloscope: channel n carries a tone at (n + 1) times the frequency of the signal generator, while that is on.
import type { StreamFrame, StreamMeta } from '../stream';
import { particleAt } from './camera';
import type { SimDevice } from './devices';

const SUMS: Record<string, number[]> = {
	rectangular: [1],
	hann: [0.5, 0.5],
	blackman: [0.42, 0.5, 0.08],
	nuttall: [0.355768, 0.487396, 0.144232, 0.012604],
	blackman_nuttall: [0.3635819, 0.4891775, 0.1365995, 0.0106411],
};
const windows = new Map<string, Float64Array>();
function windowOf(name: string, n: number): Float64Array {
	const key = `${name}:${n}`;
	let w = windows.get(key);
	if (!w) {
		const a = SUMS[name] ?? SUMS.blackman!;
		w = new Float64Array(n);
		for (let i = 0; i < n; i++) w[i] = a.reduce((sum, ak, k) => sum + (k % 2 ? -ak : ak) * Math.cos((2 * Math.PI * k * i) / (n - 1)), 0);
		windows.set(key, w);
	}
	return w;
}
/** The equivalent noise bandwidth of one bin of a spectrum: the window's, times sample_rate / n. */
export function resolutionBandwidth(window: string, n: number, sampleRate: number): number {
	const w = windowOf(window, 4096);
	let s1 = 0, s2 = 0;
	for (const x of w) { s1 += x; s2 += x * x; }
	return ((4096 * s2) / (s1 * s1)) * (sampleRate / n);
}

/** In-place radix-2 FFT of a complex signal (re, im: length a power of two). */
function fft(re: Float64Array, im: Float64Array) {
	const n = re.length;
	for (let i = 1, j = 0; i < n; i++) {
		let bit = n >> 1;
		for (; j & bit; bit >>= 1) j ^= bit;
		j ^= bit;
		if (i < j) { [re[i], re[j]] = [re[j]!, re[i]!]; [im[i], im[j]] = [im[j]!, im[i]!]; }
	}
	for (let len = 2; len <= n; len <<= 1) {
		const angle = (-2 * Math.PI) / len;
		const wr = Math.cos(angle), wi = Math.sin(angle);
		for (let i = 0; i < n; i += len) {
			let cr = 1, ci = 0;
			for (let k = 0; k < len / 2; k++) {
				const a = i + k, b = a + len / 2;
				const tr = re[b]! * cr - im[b]! * ci, ti = re[b]! * ci + im[b]! * cr;
				re[b] = re[a]! - tr; im[b] = im[a]! - ti;
				re[a] = re[a]! + tr; im[a] = im[a]! + ti;
				const next = cr * wr - ci * wi;
				ci = cr * wi + ci * wr;
				cr = next;
			}
		}
	}
}

const gauss = () => { let u = 0; for (let i = 0; i < 6; i++) u += Math.random(); return (u - 3) / 0.7071; };
const MOST_POINTS = 32768; // the demo's FFT: a longer one would take the page's time

/** The (min, max) of buckets of `values[from, to)`: `pairs` buckets, two points each, so that no peak is lost. */
function envelope(values: Float32Array | Float64Array, from: number, to: number, pairs: number, out: Float32Array, at: number) {
	for (let b = 0; b < pairs; b++) {
		const lo = from + Math.floor(((to - from) * b) / pairs), hi = Math.max(lo + 1, from + Math.floor(((to - from) * (b + 1)) / pairs));
		let min = Infinity, max = -Infinity;
		for (let i = lo; i < hi; i++) { const v = values[i]!; if (v < min) min = v; if (v > max) max = v; }
		out[at + 2 * b] = min;
		out[at + 2 * b + 1] = max;
	}
}

export class ScopeSimulation {
	private average: Float64Array[] = [];
	private averaged = 0;
	private key = '';
	private sequence = 0;
	private last = performance.now();

	constructor(private readonly device: SimDevice) {}

	reset() { this.average = []; this.averaged = 0; }

	private frozenAt = 0;

	/** The next frame for a client with these parameters, or null while the acquisition is stopped; `again`: the client asked for another range or mode while stopped, so the last moment is drawn once more. */
	frame(params: Record<string, unknown>, again = false): StreamFrame | null {
		const state = this.device.state as {
			is_running: boolean; display_mode: string; fft_length: number; sample_rate: number; fft_window_function: string; fft_averaging_duration: number;
			channels: { is_active: boolean; range: number }[]; generator?: { channels: { frequency: number; power: number; is_on: boolean }[] };
		};
		if (!state.is_running && !again) return null;
		const now = performance.now();
		const dt = state.is_running ? Math.min(0.2, (now - this.last) / 1000) : 0;
		this.last = now;
		const mode = (params.mode as string) || state.display_mode;
		const rate = state.sample_rate;
		const n = Math.min(state.fft_length, MOST_POINTS);
		const channels = state.channels.flatMap((c, i) => (c.is_active ? [i] : []));
		if (channels.length === 0) return null;
		const g = state.generator?.channels[0];
		const tone = g?.is_on ? g.frequency : 0;
		const amplitude = tone > 0 ? Math.sqrt(2 * 50 * 1e-3) * 10 ** ((g?.power ?? 0) / 20) : 0;
		const end = state.is_running ? (this.frozenAt = now / 1000) : this.frozenAt || now / 1000;
		// the samples of the newest window, per channel
		// the particle tracker is a scope of a camera's frames: x, y, the brightest pixel and the sum, one value per frame
		const tracker = this.device.info.schema?.class === 'ParticleTracker';
		const samples = channels.map((c) => {
			if (tracker) {
				const x = new Float64Array(n);
				for (let i = 0; i < n; i++) {
					const [px, py] = particleAt(end - (n - 1 - i) / rate);
					x[i] = [px + 0.15 * gauss(), py + 0.15 * gauss(), 2000 + 40 * gauss(), 52000 + 600 * gauss(), 1][c] ?? 0;
				}
				return x;
			}
			const range = state.channels[c]!.range / 1000;
			const f = Math.min(tone * (c + 1), rate / 4);
			const noise = 0.001 * range;
			const x = new Float64Array(n);
			for (let i = 0; i < n; i++) {
				const t = end - (n - 1 - i) / rate;
				x[i] = Math.max(-range, Math.min(range, (amplitude > 0 ? amplitude * Math.sin(2 * Math.PI * f * t) : 0) + noise * gauss()));
			}
			return x;
		});
		const recent = Math.min(n, Math.max(1, Math.round(0.15 * rate)));
		const peaks = samples.map((x) => { let m = 0; for (let i = n - recent; i < n; i++) m = Math.max(m, Math.abs(x[i]!)); return m * 1000; });
		const maxPoints = Math.max(64, Number(params.max_points) || 2000);
		const unit = mode === 'fft' ? 'dBV' : 'V';
		let rows: Float64Array[];
		let step: number; // the spacing of the axis per point of the full data
		let full: [number, number];
		if (mode === 'fft') {
			const w = windowOf(state.fft_window_function, n);
			let sum = 0;
			for (const v of w) sum += v;
			const bins = n / 2 + 1;
			const reset = `${n}:${state.fft_window_function}:${channels.join()}`;
			if (reset !== this.key) { this.key = reset; this.reset(); }
			const tau = state.fft_averaging_duration / 1000;
			const alpha = tau < 0 ? 1 / (this.averaged + 1) : tau === 0 ? 1 : 1 - Math.exp(-dt / tau);
			rows = samples.map((x, row) => {
				const re = new Float64Array(n), im = new Float64Array(n);
				for (let i = 0; i < n; i++) re[i] = x[i]! * w[i]!;
				fft(re, im);
				const power = new Float64Array(bins);
				for (let k = 0; k < bins; k++) power[k] = ((re[k]! ** 2 + im[k]! ** 2) * (k === 0 || k === n / 2 ? 1 : 2)) / (sum * sum); // one-sided, in V² rms
				const previous = this.average[row];
				if (!previous || previous.length !== bins) this.average[row] = power;
				else for (let k = 0; k < bins; k++) previous[k] = previous[k]! + alpha * (power[k]! - previous[k]!);
				return this.average[row]!.map((p) => 10 * Math.log10(p + 1e-30));
			});
			this.averaged += 1;
			step = rate / n;
			full = [0, rate / 2];
		} else {
			rows = samples;
			step = 1 / rate;
			full = [0, (n - 1) / rate];
		}
		const length = rows[0]!.length;
		const x0 = Math.max(full[0], Number(params.x_min ?? full[0])), x1 = Math.min(full[1], Number(params.x_max ?? full[1]));
		const from = Math.max(0, Math.min(length - 2, Math.floor((x0 - full[0]) / step))), to = Math.max(from + 2, Math.min(length, Math.ceil((x1 - full[0]) / step) + 1));
		const shown = to - from;
		const thin = shown > maxPoints;
		const pairs = Math.floor(maxPoints / 2);
		const outLength = thin ? pairs * 2 : shown;
		const data = new Float32Array(rows.length * outLength);
		rows.forEach((row, i) => {
			if (thin) envelope(row, from, to, pairs, data, i * outLength);
			else for (let k = 0; k < shown; k++) data[i * outLength + k] = row[from + k]!;
		});
		const meta: StreamMeta = {
			dtype: '<f4', shape: [rows.length, outLength], mode, channels, length: outLength,
			x_min: full[0] + from * step, x_max: full[0] + (to - 1) * step, x_extent: full, x_unit: mode === 'fft' ? 'Hz' : 's', unit,
			envelope: thin, sample_rate: rate, fft_length: n, resolution_bandwidth: resolutionBandwidth(state.fft_window_function, n, rate),
			peaks, clipped_ago: channels.map(() => null),
		};
		return { sequence: ++this.sequence, meta, data, bytes: new Uint8Array(data.buffer) };
	}
}
