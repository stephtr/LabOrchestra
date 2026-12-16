// The simulated camera: an iSCAT-like picture (faint interference rings, a bright spot that wanders, noise) at 12 bits, made at the size
// the display asks for, in all the views the server has: raw, average, difference (the newest N frames minus the N before), contrast (that
// divided by the reference) and the reference itself. The same spot is what the particle tracker "measures" (a camera scope of the demo).
//
// The background does not change, so it is made once per size and kept; per frame only the spot (a small window of pixels) and the noise
// are added. A processed view is made from the positions the spot had during its frames, and its noise is smaller as the real one is.
import type { StreamFrame, StreamMeta } from '../stream';
import type { SimDevice } from './devices';

/** Where the particle is at time t (seconds), in pixels of a 640 x 480 sensor. */
export const particleAt = (t: number): [number, number] => [320 + 110 * Math.sin(2 * Math.PI * 0.11 * t) + 25 * Math.sin(2 * Math.PI * 0.9 * t), 240 + 80 * Math.cos(2 * Math.PI * 0.17 * t) + 18 * Math.sin(2 * Math.PI * 1.3 * t)];

type Roi = { x: number; y: number; width: number; height: number };
const MAX = 4095;
const NOISE = 22; // counts, one frame
const SPOT = 2200; // counts at the middle of the spot at gain 1
const SPOT_SIZE = 40; // exp(-d2 / SPOT_SIZE), pixels of the sensor squared
const SAMPLES = 8; // positions of the spot a processed view is made from (of its N frames)

// a table of normally distributed numbers: a random start and a stride make each picture's noise, much cheaper than drawing one per pixel
const TABLE = new Float32Array(1 << 16).map(() => { let u = 0; for (let i = 0; i < 6; i++) u += Math.random(); return (u - 3) / 0.7071; });
const noiseAt = (start: number, k: number) => TABLE[(start + k * 7919) & 0xffff]!;

type Geometry = { roi: Roi; binning: number; width: number; height: number; gain: number };
type Background = Geometry & { values: Float32Array };

/** The rings and the base light, without the spot. */
function makeBackground(g: Geometry): Float32Array {
	const values = new Float32Array(g.width * g.height);
	for (let j = 0; j < g.height; j++) {
		const y = g.roi.y + (j + 0.5) * g.binning;
		for (let i = 0; i < g.width; i++) {
			const x = g.roi.x + (i + 0.5) * g.binning;
			const r2 = (x - 320) ** 2 + (y - 240) ** 2;
			values[j * g.width + i] = g.gain * (700 + 160 * Math.cos(r2 / 2600) * Math.exp(-r2 / 90000));
		}
	}
	return values;
}

/** Adds weight x the spot at (cx, cy) to the picture, only where it is more than a hair. */
function addSpot(target: Float32Array, g: Geometry, cx: number, cy: number, weight: number) {
	const reach = Math.sqrt(SPOT_SIZE * 12); // sensor pixels
	const i0 = Math.max(0, Math.floor((cx - reach - g.roi.x) / g.binning)), i1 = Math.min(g.width - 1, Math.ceil((cx + reach - g.roi.x) / g.binning));
	const j0 = Math.max(0, Math.floor((cy - reach - g.roi.y) / g.binning)), j1 = Math.min(g.height - 1, Math.ceil((cy + reach - g.roi.y) / g.binning));
	for (let j = j0; j <= j1; j++) {
		const y = g.roi.y + (j + 0.5) * g.binning;
		for (let i = i0; i <= i1; i++) {
			const x = g.roi.x + (i + 0.5) * g.binning;
			target[j * g.width + i]! += weight * g.gain * SPOT * Math.exp(-((x - cx) ** 2 + (y - cy) ** 2) / SPOT_SIZE);
		}
	}
}

export class CameraSimulation {
	private sequence = 0;
	private levels = new Map<string, [number, number]>(); // automatic levels per view, following the picture
	private background: Background | null = null;
	private reference: Float32Array | null = null;
	private referenceOf = '';
	private start = performance.now();
	constructor(private readonly device: SimDevice) {}

	private backgroundFor(g: Geometry): Float32Array {
		const b = this.background;
		if (b && b.roi.x === g.roi.x && b.roi.y === g.roi.y && b.roi.width === g.roi.width && b.roi.height === g.roi.height && b.width === g.width && b.height === g.height && b.binning === g.binning && b.gain === g.gain) return b.values;
		this.background = { ...g, values: makeBackground(g) };
		return this.background.values;
	}

	/** The reference image: the background of the picture it was taken for (the same region, binning and gain), with little noise. */
	private referenceFor(g: Geometry, background: Float32Array): Float32Array {
		const key = `${g.roi.x},${g.roi.y},${g.roi.width},${g.roi.height},${g.width},${g.height},${g.gain}`;
		if (!this.reference || this.referenceOf !== key) {
			const start = Math.floor(Math.random() * 65536);
			this.reference = background.map((v, k) => v + (NOISE / 10) * noiseAt(start, k));
			this.referenceOf = key;
		}
		return this.reference;
	}

	private frozenAt = 0;

	/** The next frame, or null while the camera is stopped; `again` (the client asked for another region or view) shows the last moment once more. */
	frame(params: Record<string, unknown>, again = false): StreamFrame | null {
		const state = this.device.state as {
			is_running: boolean; roi: Roi; sensor_width: number; sensor_height: number; frame_rate: number; has_reference: boolean;
			processing: { frames: number }; exposure: number;
		};
		if (!state.is_running && !again) return null;
		const view = String(params.view ?? 'raw');
		if ((view === 'referenced' || view === 'reference') && !state.has_reference) { this.reference = null; return null; }
		const roi = (params.region as Roi | undefined) ?? state.roi;
		const maxW = Math.max(16, Number(params.max_width) || 1280), maxH = Math.max(16, Number(params.max_height) || 1024);
		const binning = Math.max(1, Math.ceil(Math.max(roi.width / maxW, roi.height / maxH)));
		const width = Math.max(1, Math.floor(roi.width / binning)), height = Math.max(1, Math.floor(roi.height / binning));
		const t = state.is_running ? (this.frozenAt = (performance.now() - this.start) / 1000) : this.frozenAt;
		const exposure = Number(state.exposure) || 10;
		const g: Geometry = { roi, binning, width, height, gain: Math.min(2, 0.4 + exposure / 12) }; // a longer exposure is brighter
		const background = this.backgroundFor(g);
		const n = Math.max(1, Math.round(Number(state.processing?.frames) || 20));
		const rate = Number(state.frame_rate) || 50;
		const noise = (NOISE / Math.sqrt(binning)) * (view === 'raw' ? 1 : 1 / Math.sqrt(n));
		const start = Math.floor(Math.random() * 65536);

		// the picture in counts (raw, average, reference), or in counts of change (difference), or as a fraction of the reference (contrast)
		let values: Float32Array;
		let symmetric = false;
		let histogramRange: [number, number] = [0, MAX];
		if (view === 'reference') {
			values = this.referenceFor(g, background);
		} else if (view === 'differential' || view === 'referenced') {
			values = new Float32Array(width * height);
			// the newest N frames minus the N before: the spot where it is now, minus the spot where it was N frames ago; the background drops out
			const spread = (from: number, sign: number) => { for (let s = 0; s < SAMPLES; s++) { const [px, py] = particleAt(from - (s + 0.5) * (n / SAMPLES) / rate); addSpot(values, g, px, py, sign / SAMPLES); } };
			spread(t, 1);
			spread(t - n / rate, -1);
			const sigma = noise * Math.SQRT2;
			for (let k = 0; k < values.length; k++) values[k]! += sigma * noiseAt(start, k);
			symmetric = true;
			histogramRange = [-4096, 4096];
			if (view === 'referenced') {
				const reference = this.referenceFor(g, background);
				const floor = 0.02 * reference.reduce((m, v) => Math.max(m, v), 0);
				for (let k = 0; k < values.length; k++) values[k] = reference[k]! > floor ? values[k]! / reference[k]! : 0;
				histogramRange = [-1, 1];
			}
		} else {
			values = new Float32Array(background);
			if (view === 'average') for (let s = 0; s < SAMPLES; s++) { const [px, py] = particleAt(t - (s + 0.5) * (n / SAMPLES) / rate); addSpot(values, g, px, py, 1 / SAMPLES); }
			else { const [px, py] = particleAt(t); addSpot(values, g, px, py, 1); }
			for (let k = 0; k < values.length; k++) values[k] = Math.max(0, Math.min(MAX, values[k]! + noise * noiseAt(start, k)));
		}

		// statistics and the histogram over a fixed range, as the server counts them
		const histogram = new Array<number>(256).fill(0);
		const [h0, h1] = histogramRange;
		let min = Infinity, max = -Infinity, sum = 0, saturated = 0;
		for (let k = 0; k < values.length; k++) {
			const v = values[k]!;
			if (v < min) min = v;
			if (v > max) max = v;
			sum += v;
			if (view === 'raw' && v >= MAX) saturated += 1;
			histogram[Math.max(0, Math.min(255, Math.floor(((v - h0) / (h1 - h0)) * 256)))]! += 1;
		}

		// automatic levels follow the picture with a roll-off (a difference or contrast: symmetric around zero); levels asked for stand as they are
		const asked = params.levels as [number, number] | undefined;
		let low: number, high: number;
		if (asked) [low, high] = asked;
		else {
			const want: [number, number] = symmetric ? (() => { const m = Math.max(Math.abs(min), Math.abs(max)) || 1; return [-m, m] as [number, number]; })() : [min, Math.max(min + 1e-9, max)];
			const old = this.levels.get(view) ?? want;
			const next: [number, number] = [old[0] + (want[0] - old[0]) * 0.15, old[1] + (want[1] - old[1]) * 0.15];
			this.levels.set(view, next);
			[low, high] = next;
			if (high - low < 1e-9) high = low + 1e-9;
		}
		const mark = params.mark_saturated === true && view === 'raw';
		const top = mark ? 254 : 255;
		const pixels = new Uint8Array(width * height);
		for (let k = 0; k < pixels.length; k++) {
			const v = values[k]!;
			pixels[k] = mark && v >= MAX ? 255 : Math.max(0, Math.min(top, Math.round(((v - low) / (high - low)) * top)));
		}
		const meta: StreamMeta = {
			dtype: '|u1', shape: [height, width], width, height, depth: 8, view, region: { x: roi.x, y: roi.y, width: width * binning, height: height * binning }, binning,
			sequence: ++this.sequence, timestamp: t, camera_clock: false, frame_rate: state.frame_rate, frames: view === 'raw' || view === 'reference' ? 1 : n,
			low, high, min, max, mean: sum / values.length, saturated, symmetric, bit_depth: 12, sensor_width: state.sensor_width, sensor_height: state.sensor_height,
			histogram, histogram_min: h0, histogram_max: h1, overlays: [],
		};
		return { sequence: this.sequence, meta, data: pixels, bytes: pixels };
	}
}
