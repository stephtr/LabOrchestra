import { THEME_EVENT } from './theme';
import { useContext, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { DockContext, useOwnProp } from './dock';
import { formatSI, formatValue } from './format';
import { StartStop } from './StartStop';
import { callAction, DeviceInfo, useStoreSelect } from './store';
import { Button, Icon, IconButton, Segmented, Select, Slider, StatusBadge, useCloseOnOutside } from './ui';
import { createGlTraces, GlTraces } from './GlTraces';
import { StreamFrame, subscribeStream, StreamSubscription } from './stream';

const COLORS = ['#3b82f6', '#ef4444', '#22c55e', '#f59e0b'];
const FFT_LENGTHS = Array.from({ length: 12 }, (_, i) => 2 ** (i + 9));
const WINDOWS: [string, string][] = [['rectangular', 'Rectangular'], ['hann', 'Hann'], ['blackman', 'Blackman'], ['nuttall', 'Nuttall'], ['blackman_nuttall', 'Blackman-Nuttall']];
const AVERAGING = [0, 50, 100, 200, 500, 1000, 2000, 5000, 10000, -1];
/** 1 kHz, 2 kHz, 5 kHz, ... 10 MHz */
const FREQUENCIES = [3, 4, 5, 6].flatMap((e) => [1, 2, 5].map((m) => m * 10 ** e)).concat(1e7);
/** The value of the list closest to v (on a log scale): the slider shows the step the hardware's rate belongs to (it may take 6000.0024 Hz for 6 kHz). */
const nearest = (values: number[], v: number) => values.reduce((best, x) => (Math.abs(Math.log(x / v)) < Math.abs(Math.log(best / v)) ? x : best), values[0]!);
const averagingText = (ms: number) => (ms < 0 ? '∞' : ms === 0 ? 'off' : ms < 1000 ? `${ms} ms` : `${ms / 1000} s`);
/** How long a channel's meter stays red after its signal reached the range. */
const CLIP_MEMORY_S = 30;
/** The vertical axis of the spectrum in dBV rms (a sine of 1 V rms is 0 dBV; a full ±1 V range is -3 dBV). */
const FFT_DB: [number, number] = [-110, 10];
/** The ranges of a driver that does not list its own (`ranges` in the state, from the model). */
const RANGES = [50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000];


/** Sets the text of an element that is updated at the frame rate: the text node is changed in place (and only when the text differs), where
 *  `textContent = ...` makes a new node every time, which the browser then has to collect (60 per second per readout). */
function setText(element: HTMLElement, text: string) {
	const node = element.firstChild;
	if (node instanceof Text) {
		if (node.data !== text) node.data = text;
	} else element.textContent = text;
}

function niceTicks(min: number, max: number, count: number): number[] {
	const span = max - min;
	if (!(span > 0)) return [min];
	const rough = span / count;
	const base = 10 ** Math.floor(Math.log10(rough));
	const step = [1, 2, 5, 10].map((m) => m * base).find((s) => s >= rough) ?? rough;
	const ticks: number[] = [];
	for (let t = Math.ceil(min / step) * step; t <= max + step * 1e-9; t += step) ticks.push(t);
	return ticks;
}

const AXIS_WIDTH = 58;
/** The plot area inside the canvas: the margins hold the axes (one for the spectrum; in the time trace the first two channels left, the rest right). */
function plotLayout(width: number, height: number, isFft: boolean, channelCount: number) {
	const leftAxes = isFft ? 1 : Math.max(1, Math.min(2, channelCount));
	const rightAxes = isFft ? 0 : Math.max(0, channelCount - 2);
	const left = 4 + AXIS_WIDTH * leftAxes, right = rightAxes ? 4 + AXIS_WIDTH * rightAxes : 10, top = 8, bottom = 24;
	return { left, right, top, bottom, plotW: width - left - right, plotH: height - top - bottom, leftAxes, rightAxes };
}

/** What a vertical zoom has made of the axes: the visible part of each (volts per channel, dB for the spectrum), by key (`fft` or the channel). */
type YViews = Record<string, { min: number; max: number }>;
/** How many times the span of an axis the wheel can zoom out to where the range is not a limit of the instrument (see `zoomAxis`). */
const MOST_ZOOM_OUT = 100;

/** The vertical axis of each channel: its range and middle in its unit, and the unit (undefined: volts). */
type Axes = { ranges: number[]; offsets: number[]; units: (string | undefined)[] };

/** The unit of a spectrum's axis: dB of the channels' unit (dBV for volts; dB when they differ or are plain numbers). */
function spectrumUnit(units: (string | undefined)[]): string {
	const unit = units[0] ?? 'V';
	return units.every((u) => (u ?? 'V') === unit) && unit !== '1' ? `dB${unit.length > 2 ? ` ${unit}` : unit}` : 'dB';
}

/** `ranges`: the range of each channel in its unit (volts unless `units` says another), counted from its `offsets` (the middle of its axis). The vertical axes are fixed (as in the old version), never fitted to the data: a spectrum
 * whose peak grows or shrinks would otherwise make the whole plot jump. Spectrum: one axis in dB. Time trace: every channel has its own axis
 * of its own range (as on a real oscilloscope: the same divisions, each channel scaled to its range), labelled in the channel's colour;
 * the first two axes are on the left, the others on the right. */
function draw(canvas: HTMLCanvasElement, frame: StreamFrame, view: { min: number; max: number } | null, { ranges, offsets, units }: Axes, gl: GlTraces | null, yViews: YViews, offset = 0) {
	const ratio = window.devicePixelRatio || 1;
	const width = canvas.clientWidth;
	const height = canvas.clientHeight;
	if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
		canvas.width = Math.round(width * ratio);
		canvas.height = Math.round(height * ratio);
	}
	const context = canvas.getContext('2d')!;
	context.setTransform(ratio, 0, 0, ratio, 0, 0);
	context.clearRect(0, 0, width, height); // the background is the canvas' own, so that the plot follows the theme
	const style = getComputedStyle(canvas);
	const [gridColor, textColor] = [style.borderTopColor, style.color];

	const { meta, data } = frame;
	const channels: number[] = meta.channels;
	const length: number = meta.length;
	const isFft = meta.mode === 'fft';
	const { left, right, top, bottom, plotW, plotH } = plotLayout(width, height, isFft, channels.length);
	const xMin: number = view?.min ?? meta.x_min;
	const xMax: number = view?.max ?? meta.x_max;
	/** the visible part of the axis of the row-th channel (the spectrum has one for all) */
	const yRange = (row: number): [number, number] => {
		if (isFft) return yViews.fft ? [yViews.fft.min, yViews.fft.max] : FFT_DB;
		const channel = channels[row]!;
		const full = ranges[channel] || 1, middle = offsets[channel] ?? 0;
		return yViews[channel] ? [yViews[channel]!.min, yViews[channel]!.max] : [middle - full, middle + full];
	};
	/** the vertical position of a value of the row-th channel in the frame */
	const yOf = (value: number, row: number) => {
		const [lo, hi] = yRange(row);
		return top + plotH - ((value - lo) / (hi - lo)) * plotH;
	};

	context.font = '11px system-ui, sans-serif';
	context.strokeStyle = gridColor;
	context.fillStyle = textColor;
	context.lineWidth = 1;
	const shift = isFft ? -offset : 0; // the labels of a spectrum say the frequency minus the offset (the data and the zoom stay as measured)
	for (const t of niceTicks(xMin + shift, xMax + shift, 8)) {
		const x = left + ((t - shift - xMin) / (xMax - xMin)) * plotW;
		context.beginPath(); context.moveTo(x, top); context.lineTo(x, top + plotH); context.stroke();
		context.textAlign = 'center';
		// centred under its line, but moved inward where it would stick out of the canvas ("1 MHz" at the right end)
		const label = formatSI(t, isFft ? 'Hz' : 's');
		const half = context.measureText(label).width / 2 + 2;
		context.fillText(label, Math.min(Math.max(x, half), width - half), height - 8);
	}
	if (isFft) {
		const [lo, hi] = yRange(0);
		for (const t of niceTicks(lo, hi, 6)) {
			const y = yOf(t, 0);
			context.beginPath(); context.moveTo(left, y); context.lineTo(left + plotW, y); context.stroke();
			context.textAlign = 'right';
			context.fillText(`${Number(t.toPrecision(4))} ${spectrumUnit(channels.map((c) => units[c]))}`, left - 6, y + 4);
		}
	} else {
		// the same horizontal lines for all channels (a quarter of the height apart), each axis says what they mean for its channel
		const fractions = [0, 0.25, 0.5, 0.75, 1];
		for (const f of fractions) {
			const y = top + plotH - f * plotH;
			context.beginPath(); context.moveTo(left, y); context.lineTo(left + plotW, y); context.stroke();
		}
		channels.forEach((channel, k) => {
			const onLeft = k < 2;
			const side = onLeft ? k : k - 2; // 0: next to the plot
			const [lo, hi] = yRange(k);
			context.fillStyle = COLORS[channel % COLORS.length]!;
			context.textAlign = onLeft ? 'right' : 'left';
			const x = onLeft ? left - 6 - AXIS_WIDTH * side : left + plotW + 6 + AXIS_WIDTH * side;
			for (const f of fractions) context.fillText(formatValue(lo + f * (hi - lo), units[channel]), x, top + plotH - f * plotH + 4);
		});
	}
	const dx = (meta.x_max - meta.x_min) / Math.max(1, length - 1);
	if (gl) {
		// the graphics card draws the traces (on the canvas below this one); here its points are made: x and y from -1 to 1 within the plot
		const lines = channels.map((channel, row) => {
			const points = gl.points(row, length * 2);
			for (let i = 0; i < length; i++) {
				points[2 * i] = ((meta.x_min + i * dx - xMin) / (xMax - xMin)) * 2 - 1;
				points[2 * i + 1] = 1 - ((yOf(data[row * length + i]!, row) - top) / plotH) * 2;
			}
			return { color: COLORS[channel % COLORS.length]!, points };
		});
		gl.render(lines, { left, top, width: plotW, height: plotH }, { width, height, ratio });
	} else {
		context.save();
		context.beginPath();
		context.rect(left, top, plotW, plotH);
		context.clip();
		channels.forEach((channel, row) => {
			context.strokeStyle = COLORS[channel % COLORS.length]!;
			context.lineWidth = 1.2;
			context.beginPath();
			for (let i = 0; i < length; i++) {
				const x = left + ((meta.x_min + i * dx - xMin) / (xMax - xMin)) * plotW;
				const y = yOf(data[row * length + i]!, row);
				if (i === 0) context.moveTo(x, y); else context.lineTo(x, y);
			}
			context.stroke();
		});
		context.restore();
	}
	context.strokeStyle = gridColor;
	context.strokeRect(left, top, plotW, plotH);
}

/** The oscilloscope: spectrum or time trace from the display stream, with the controls of the instrument. */
export function OscilloscopeWidget({ id, instanceId, info, frequencyOffset = 0, props = {} }: { id: string; /** the device */ instanceId?: string; info: DeviceInfo; /** Hz subtracted from the frequencies of the spectrum (for example the frequency of a local oscillator): f' = f - offset */ frequencyOffset?: number; /** the instance's props (its own settings are kept there) */ props?: Record<string, unknown> }) {
	const recording = useStoreSelect((s) => s.recording.active === true); // the record switch refuses a change while one runs
	// the column can be folded to a strip (Start/Stop, the record switch, the channels with their level meters), kept in the view
	const [columnShut, setColumnShut] = useOwnProp(instanceId, props, 'column_collapsed', false);
	const dock = useContext(DockContext);
	const state = (info.state ?? {}) as Record<string, any>;
	const ready = info.status === 'ready' || info.status === 'degraded';
	const canvas = useRef<HTMLCanvasElement>(null);
	const glCanvas = useRef<HTMLCanvasElement>(null);
	const gl = useRef<GlTraces | null>(null);
	const yViews = useRef<YViews>({});
	const offsetRef = useRef(frequencyOffset);
	offsetRef.current = frequencyOffset;
	const [zoomedY, setZoomedY] = useState(false); // only for the button that undoes it
	const stream = useRef<StreamSubscription | null>(null);
	const lastFrame = useRef<StreamFrame | null>(null);
	const frames = useRef(0);
	const counter = useRef<HTMLSpanElement>(null);
	const range = useRef<HTMLSpanElement>(null);
	const [view, setView] = useState<{ min: number; max: number } | null>(null);
	const viewRef = useRef(view);
	viewRef.current = view;
	const [error, setError] = useState<string | null>(null);

	// the level meters (one per channel): written straight into the DOM at the frame rate, not through React
	const meters = useRef<(HTMLSpanElement | null)[]>([]);
	const holds = useRef<(HTMLSpanElement | null)[]>([]);
	const held = useRef<{ level: number; at: number }[]>([]);
	const rangesRef = useRef<number[]>([]);
	// an empty `ranges` says the driver has no range to choose: its axes are its own (a value measured on a camera's frames), so there is no range to show,
	// no level against it, no input to clip, and the plot may zoom out past the axis it started with
	const hasRange = !(Array.isArray(state.ranges) && state.ranges.length === 0);
	const axesRef = useRef<Axes>({ ranges: [], offsets: [], units: [] });
	{
		const list = (state.channels ?? []) as { range: number; offset?: number; unit?: string }[];
		rangesRef.current = list.map((c) => c.range / 1000);
		axesRef.current = { ranges: rangesRef.current, offsets: list.map((c) => c.offset ?? 0), units: list.map((c) => c.unit) };
	}
	const call = (action: string, ...args: unknown[]) => callAction(id, action, args).then(() => setError(null), (e: Error) => setError(e.message));
	/** An action of one channel (an input, `set_range`, `set_active`, `set_coupling`): the channel goes apart from the arguments. */
	const callOn = (channel: number, action: string, ...args: unknown[]) => callAction(id, action, args, channel).then(() => setError(null), (e: Error) => setError(e.message));

	/** The peak of each channel against its range, linear (400 mV in a 500 mV range fills 80 %); the highest level of the
	 * last 1.5 s stays as a mark. Grey (calm), amber from 70 %, red at the range (the signal is clipped) and for 30 s after. */
	function showLevels(channels: number[], peaks: number[] | undefined, clippedAgo: (number | null)[] | undefined) {
		const now = performance.now();
		rangesRef.current.forEach((range, c) => {
			const at = channels.indexOf(c);
			const ratio = at >= 0 && peaks?.[at] != null && range > 0 ? peaks[at]! / (range * 1000) : 0; // the peaks are in mV, the ranges here in V
			const level = Math.min(1, Math.max(0, ratio));
			const hold = held.current[c] ?? { level: 0, at: 0 };
			if (level >= hold.level || now - hold.at > 1500) held.current[c] = { level, at: now };
			// clipped within the last 30 s (the server keeps the time, so a short clip between two frames is not missed): red until then
			const ago = at >= 0 ? clippedAgo?.[at] : null;
			const clipped = ago != null && ago < CLIP_MEMORY_S;
			const tone = clipped || ratio >= 0.99 ? 'bad' : ratio >= 0.7 ? 'warn' : 'good';
			const bar = meters.current[c];
			if (bar) {
				bar.style.width = `${level * 100}%`;
				bar.dataset.tone = tone;
				bar.parentElement!.title = at >= 0 ? `Peak ${Math.round(ratio * 100)} % of the range (${ratio > 0 ? (20 * Math.log10(ratio)).toFixed(1) : '−∞'} dB)${clipped ? `\nClipped ${Math.round(ago!)} s ago: the signal reached the range` : ''}` : '';
			}
			const mark = holds.current[c];
			if (mark) {
				mark.style.left = `${held.current[c]!.level * 100}%`;
				mark.style.opacity = held.current[c]!.level > 0 ? '1' : '0';
			}
		});
	}

	// the graphics card draws the traces when there is WebGL (else the 2D canvas does)
	useEffect(() => {
		gl.current = glCanvas.current ? createGlTraces(glCanvas.current) : null;
		return () => { gl.current?.dispose(); gl.current = null; };
	}, []);

	useEffect(() => {
		if (!ready) return;
		const subscription = subscribeStream(id, 'display', {}, (frame) => {
			lastFrame.current = frame;
			frames.current += 1;
			const el = canvas.current;
			if (!el) return;
			draw(el, frame, viewRef.current, axesRef.current, gl.current, yViews.current, offsetRef.current);
			showLevels(frame.meta.channels, frame.meta.peaks, frame.meta.clipped_ago);
			el.dataset.mode = frame.meta.mode;
			el.dataset.channels = frame.meta.channels.join(',');
			el.dataset.fftLength = String(frame.meta.fft_length);
			el.dataset.length = String(frame.meta.length);
			if (counter.current) setText(counter.current, String(frames.current));
			if (range.current) setText(range.current, `${formatSI((viewRef.current?.min ?? frame.meta.x_min) + (frame.meta.mode === 'fft' ? -offsetRef.current : 0), frame.meta.mode === 'fft' ? 'Hz' : 's')} to ${formatSI((viewRef.current?.max ?? frame.meta.x_max) + (frame.meta.mode === 'fft' ? -offsetRef.current : 0), frame.meta.mode === 'fft' ? 'Hz' : 's')}`);
		});
		stream.current = subscription;
		return () => {
			subscription.close();
			stream.current = null;
		};
	}, [id, ready]);

	// Without new frames (acquisition stopped) nothing would draw again: a change of the canvas' size (window, split, dock), of the screen's pixel
	// ratio or of the theme must repaint the last frame, or the browser just stretches the old bitmap.
	useEffect(() => {
		const el = canvas.current;
		if (!el) return;
		const repaint = () => {
			const frame = lastFrame.current;
			if (frame) draw(el, frame, viewRef.current, axesRef.current, gl.current, yViews.current, offsetRef.current);
		};
		const observer = new ResizeObserver(repaint);
		observer.observe(el);
		const media = [window.matchMedia('(prefers-color-scheme: dark)'), window.matchMedia(`(resolution: ${window.devicePixelRatio || 1}dppx)`)];
		media.forEach((m) => m.addEventListener('change', repaint));
		window.addEventListener(THEME_EVENT, repaint);
		return () => {
			observer.disconnect();
			media.forEach((m) => m.removeEventListener('change', repaint));
			window.removeEventListener(THEME_EVENT, repaint);
		};
	}, []);

	// the zoom: the server renders just the part that is asked for
	useEffect(() => {
		stream.current?.update(view ? { x_min: view.min, x_max: view.max } : {});
	}, [view]);

	useEffect(() => { setView(null); yViews.current = {}; setZoomedY(false); }, [state.display_mode]);
	// a new range of a channel: what was zoomed on its axis (in volts) no longer fits
	const rangeKey = rangesRef.current.map((r, c) => `${r}@${axesRef.current.offsets[c]}`).join(',');
	const lastRanges = useRef(rangeKey);
	useEffect(() => {
		const before = lastRanges.current.split(','), now = rangeKey.split(',');
		now.forEach((r, c) => { if (before[c] !== r) delete yViews.current[String(c)]; });
		lastRanges.current = rangeKey;
		setZoomedY(Object.keys(yViews.current).length > 0);
		redraw();
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [rangeKey]);

	const redraw = () => {
		const el = canvas.current, frame = lastFrame.current;
		if (el && frame) draw(el, frame, viewRef.current, axesRef.current, gl.current, yViews.current, offsetRef.current);
		if (el) el.dataset.yZoomed = Object.keys(yViews.current).join(',');
	};
	useEffect(redraw, [frequencyOffset]); // also while stopped
	/** Which vertical axis is under the pointer (`fft`, or the channel), if any. */
	function axisAt(event: { clientX: number; clientY: number; currentTarget: HTMLCanvasElement }): { key: string; row: number; full: [number, number] } | null {
		const frame = lastFrame.current;
		if (!frame) return null;
		const rect = event.currentTarget.getBoundingClientRect();
		const isFft = frame.meta.mode === 'fft';
		const channels: number[] = frame.meta.channels;
		const layout = plotLayout(rect.width, rect.height, isFft, channels.length);
		const { left, plotW } = layout;
		const x = event.clientX - rect.left;
		if (x >= left && x <= left + plotW) return null;
		if (isFft) return x < left ? { key: 'fft', row: 0, full: FFT_DB } : null;
		const k = x < left ? Math.floor((left - 1 - x) / AXIS_WIDTH) : 2 + Math.floor((x - (left + plotW)) / AXIS_WIDTH);
		const channel = channels[k];
		if (channel === undefined || (x < left && k >= layout.leftAxes) || (x >= left + plotW && k < 2)) return null;
		const full = rangesRef.current[channel] || 1, middle = axesRef.current.offsets[channel] ?? 0;
		return { key: String(channel), row: k, full: [middle - full, middle + full] };
	}
	/** Stores the visible part of an axis; the whole range, unshifted, is no view at all. */
	function setYView(key: string, full: [number, number], lo: number, hi: number) {
		const eps = (full[1] - full[0]) * 1e-9;
		if (Math.abs(lo - full[0]) < eps && Math.abs(hi - full[1]) < eps) delete yViews.current[key];
		else yViews.current[key] = { min: lo, max: hi };
	}
	function zoomAxis(event: React.WheelEvent<HTMLCanvasElement>, axis: { key: string; full: [number, number] }) {
		const rect = event.currentTarget.getBoundingClientRect();
		const { top, plotH } = plotLayout(rect.width, rect.height, lastFrame.current!.meta.mode === 'fft', lastFrame.current!.meta.channels.length);
		const fraction = Math.min(1, Math.max(0, 1 - (event.clientY - rect.top - top) / plotH)); // 0: bottom
		const [lo, hi] = yViews.current[axis.key] ? [yViews.current[axis.key]!.min, yViews.current[axis.key]!.max] : axis.full;
		const at = lo + fraction * (hi - lo);
		const factor = event.deltaY < 0 ? 0.7 : 1 / 0.7;
		const fullSpan = axis.full[1] - axis.full[0];
		// an input's range is a limit of the instrument: zooming out stops at it (where it sits is up to the panning). A driver without a range to choose
		// (an empty `ranges`: values measured on a camera's frames) has no such limit, and the plot may show what lies outside the axis it started with
		const span = Math.min(fullSpan * (hasRange ? 1 : MOST_ZOOM_OUT), (hi - lo) * factor);
		const next = { min: at - fraction * span, max: at + (1 - fraction) * span };
		setYView(axis.key, axis.full, next.min, next.max);
		setZoomedY(Object.keys(yViews.current).length > 0);
		redraw();
	}
	function resetY(key?: string) {
		if (key) delete yViews.current[key];
		else yViews.current = {};
		setZoomedY(Object.keys(yViews.current).length > 0);
		redraw();
	}
	function zoom(event: React.WheelEvent<HTMLCanvasElement>) {
		const frame = lastFrame.current;
		if (!frame) return;
		const axis = axisAt(event);
		if (axis) return zoomAxis(event, axis); // the wheel over a vertical axis zooms that axis
		const rect = event.currentTarget.getBoundingClientRect();
		const layout = plotLayout(rect.width, rect.height, frame.meta.mode === 'fft', frame.meta.channels.length);
		const fraction = Math.min(1, Math.max(0, (event.clientX - rect.left - layout.left) / layout.plotW));
		const [lo, hi] = view ? [view.min, view.max] : [frame.meta.x_extent[0], frame.meta.x_extent[1]];
		const at = lo + fraction * (hi - lo);
		const factor = event.deltaY < 0 ? 0.7 : 1 / 0.7;
		const next = { min: Math.max(frame.meta.x_extent[0], at - (at - lo) * factor), max: Math.min(frame.meta.x_extent[1], at + (hi - at) * factor) };
		setView(next.max - next.min >= frame.meta.x_extent[1] - frame.meta.x_extent[0] ? null : next);
	}

	/** A double click puts back what the axis under it shows: a vertical axis its own range, the frequency (time) axis along the bottom only the horizontal zoom, the plot itself everything. */
	function doubleClick(event: React.MouseEvent<HTMLCanvasElement>) {
		const frame = lastFrame.current;
		const axis = axisAt(event);
		if (axis) return resetY(axis.key);
		if (frame) {
			const rect = event.currentTarget.getBoundingClientRect();
			const { top, plotH } = plotLayout(rect.width, rect.height, frame.meta.mode === 'fft', frame.meta.channels.length);
			if (event.clientY - rect.top > top + plotH) return setView(null); // below the plot: the horizontal axis
		}
		setView(null);
		resetY();
	}

	/** Dragging the plot moves the traces: sideways when the time axis is zoomed, and up or down on every vertical axis (as in the old version,
	 * without a limit: like the position knob of an oscilloscope; "Reset zoom" or a double click brings them back). Dragging on one vertical axis moves just that axis. */
	const drag = useRef<{ x: number; y: number; min: number; max: number; sideways: boolean; axes: { key: string; full: [number, number]; lo: number; hi: number }[] } | null>(null);
	function startDrag(event: React.MouseEvent<HTMLCanvasElement>) {
		const frame = lastFrame.current;
		if (!frame || event.button !== 0) return;
		const axis = axisAt(event);
		const isFft = frame.meta.mode === 'fft';
		const all: { key: string; full: [number, number] }[] = isFft
			? [{ key: 'fft', full: FFT_DB }]
			: frame.meta.channels.map((c: number) => {
				const full = rangesRef.current[c] || 1, middle = axesRef.current.offsets[c] ?? 0;
				return { key: String(c), full: [middle - full, middle + full] as [number, number] };
			});
		const moved = (axis ? all.filter((a) => a.key === axis.key) : all).map((a) => {
			const current = yViews.current[a.key];
			return { ...a, lo: current?.min ?? a.full[0], hi: current?.max ?? a.full[1] };
		});
		drag.current = { x: event.clientX, y: event.clientY, min: view?.min ?? 0, max: view?.max ?? 0, sideways: !!view && !axis, axes: moved };
	}
	function moveDrag(event: React.MouseEvent<HTMLCanvasElement>) {
		const frame = lastFrame.current;
		const start = drag.current;
		if (!start || !frame) return;
		const layout = plotLayout(event.currentTarget.clientWidth, event.currentTarget.clientHeight, frame.meta.mode === 'fft', frame.meta.channels.length);
		if (start.sideways) {
			const span = start.max - start.min;
			let shift = -((event.clientX - start.x) / layout.plotW) * span;
			shift = Math.min(frame.meta.x_extent[1] - start.max, Math.max(frame.meta.x_extent[0] - start.min, shift));
			setView({ min: start.min + shift, max: start.max + shift });
		}
		const dy = (event.clientY - start.y) / layout.plotH; // down: the window onto the values moves up
		for (const a of start.axes) setYView(a.key, a.full, a.lo + dy * (a.hi - a.lo), a.hi + dy * (a.hi - a.lo));
		setZoomedY(Object.keys(yViews.current).length > 0);
		redraw();
	}

	const channels: { is_active: boolean; range: number; coupling?: string; unit?: string }[] = state.channels ?? [];
	const [channelPanel, setChannelPanel] = useState<{ channel: number; anchor: DOMRect } | null>(null);
	const [settings, setSettings] = useState(false);
	/** where the arrow is: the FFT settings open under it, on the body, so that the pane does not clip them */
	const [settingsAnchor, setSettingsAnchor] = useState<DOMRect | null>(null);
	const active = channels.filter((c) => c.is_active).length;
	const volts = (mV: number) => (mV >= 1000 ? `${mV / 1000} V` : `${mV} mV`);
	/** A range in thousandths of the channel's unit (mV for volts), as text. */
	const rangeText = (c: number) => (milli: number) => (channels[c]?.unit ? formatValue(milli / 1000, channels[c]!.unit) : volts(milli));
	return (
		<section data-testid={`device-${id}`} className="flex h-full min-h-0 gap-1.5 bg-ground p-1.5">
			{columnShut ? (
				<div data-testid="osc-column-collapsed" className="flex w-10 flex-none flex-col gap-2 overflow-y-auto">
					<StartStop narrow recording={recording} state={state} ready={ready} call={call} testId="osc-run" recordTestId="osc-record-data" />
					{channels.map((ch, i) => {
						const color = COLORS[i % COLORS.length];
						return (
							<button key={i} data-testid={`osc-channel-${i}`} aria-pressed={ch.is_active} disabled={!ready} onClick={() => void callOn(i, 'set_active', !ch.is_active)}
								className={`relative h-10 w-full flex-none overflow-hidden rounded-lg border-l-[5px] bg-raised text-xs font-medium transition-colors hover:bg-hover disabled:opacity-40 ${ch.is_active ? 'text-ink' : 'text-faint'}`}
								style={{ borderLeftColor: ch.is_active ? color : `${color}40` }}
								title={`C${i + 1}${hasRange ? `, ±${rangeText(i)(ch.range)}` : ''}: ${ch.is_active ? 'switch off' : 'switch on'}`}>
								C{i + 1}
								{hasRange && <span data-testid={`osc-meter-${i}`} className={`pointer-events-none absolute inset-x-0 bottom-0 h-[2px] transition-opacity ${ch.is_active && state.is_running ? '' : 'opacity-0'}`}>
									<span ref={(el) => { meters.current[i] = el; }} className="lo-meter absolute inset-y-0 left-0" style={{ width: 0 }} />
									<span ref={(el) => { holds.current[i] = el; }} className="absolute inset-y-0 w-[2px] -translate-x-full bg-muted" style={{ left: 0, opacity: 0 }} />
								</span>}
							</button>
						);
					})}
					<button type="button" data-testid="osc-column-toggle" aria-expanded={false} aria-label="Show the channels and their settings" title="Show the channels and their settings"
						className="flex h-10 w-full flex-none items-center justify-center rounded-lg bg-raised text-muted transition-colors hover:bg-hover hover:text-ink"
						onClick={() => setColumnShut(false)}>
						<Icon name="sidebar" size={18} />
					</button>
				</div>
			) : (
			<div data-testid="osc-column" className={`flex flex-none flex-col gap-2 overflow-y-auto ${instanceId && dock?.count(instanceId) ? 'w-40' : 'w-32'}`}>
				{/* as in the old version: Start at the top of the column, as tall as a channel's button and as the toolbar beside it */}
				<StartStop recording={recording} state={state} ready={ready} call={call} testId="osc-run" recordTestId="osc-record-data" />
				{channels.map((ch, i) => {
					const color = COLORS[i % COLORS.length];
					const open = channelPanel?.channel === i;
					// what the driver offers: a range to choose (an empty `ranges` says there is none: the axis is the driver's, zoomed in the plot with the
					// wheel over it) and a coupling (a channel without one has none); a channel with neither has no settings
					const input = hasRange || !!ch.coupling;
					return (
						// as in the old version: a button per channel with its colour along the left edge (faint when off), and an arrow to its settings
						<div key={i} className="flex flex-none gap-px">
							<button data-testid={`osc-channel-${i}`} aria-pressed={ch.is_active} disabled={!ready} onClick={() => void callOn(i, 'set_active', !ch.is_active)}
								className={`relative h-10 min-w-0 flex-1 overflow-hidden ${input ? 'rounded-l-lg' : 'rounded-lg'} border-l-[6px] bg-raised text-sm transition-colors hover:bg-hover disabled:opacity-40 ${ch.is_active ? 'text-ink' : 'text-faint'}`}
								style={{ borderLeftColor: ch.is_active ? color : `${color}40` }}
								title={`${ch.is_active ? 'Switch channel off' : 'Switch channel on'}${ch.coupling ? ` (${ch.coupling} coupling)` : ''}`}>
								{/* one line: the channel, and its range at the right end (without the ±, which the panel shows: so that 500 mV fits) */}
								<span className="flex w-full items-baseline justify-between gap-1 px-2">
									<span className="font-medium">C{i + 1}</span>
									{hasRange && <span className={`truncate text-xs tabular-nums ${ch.is_active ? 'text-muted' : 'text-faint'}`} title={`Range ±${rangeText(i)(ch.range)}`}>{rangeText(i)(ch.range)}</span>}
								</span>
								{/* the level meter along the bottom: how much of the range the signal uses */}
								{hasRange && <span data-testid={`osc-meter-${i}`} className={`pointer-events-none absolute inset-x-0 bottom-0 h-[2px] transition-opacity ${ch.is_active && state.is_running ? '' : 'opacity-0'}`}>
									<span ref={(el) => { meters.current[i] = el; }} className="lo-meter absolute inset-y-0 left-0" style={{ width: 0 }} />
									<span ref={(el) => { holds.current[i] = el; }} className="absolute inset-y-0 w-[2px] -translate-x-full bg-muted" style={{ left: 0, opacity: 0 }} />
								</span>}
							</button>
							{input && <button type="button" aria-label={`Settings of channel ${i + 1}`} title={`Settings of channel ${i + 1}`} aria-expanded={open} disabled={!ready} data-channel-settings
								className={`flex h-10 w-8 flex-none items-center justify-center rounded-r-lg text-muted transition-colors hover:bg-hover hover:text-ink disabled:opacity-40 ${open ? 'bg-hover text-ink' : 'bg-raised'}`}
								onClick={(e) => setChannelPanel(open ? null : { channel: i, anchor: e.currentTarget.getBoundingClientRect() })}>
								<Icon name="chevron-right" size={16} />
							</button>}
						</div>
					);
				})}
				{channelPanel && channels[channelPanel.channel] && (
					<ChannelSettings key={channelPanel.channel} channel={channelPanel.channel} ch={channels[channelPanel.channel]!} chooseRange={hasRange} offered={Array.isArray(state.ranges) && state.ranges.length > 0 ? (state.ranges as number[]) : RANGES} anchor={channelPanel.anchor} ready={ready} call={(action, ...args) => callOn(channelPanel.channel, action, ...args)} volts={rangeText(channelPanel.channel)} onClose={() => setChannelPanel(null)} />
				)}
				{instanceId && dock?.render(instanceId)}
			</div>
			)}
			<div className="flex min-h-0 min-w-0 flex-1 flex-col gap-2">
				<div className="flex min-h-10 flex-none flex-wrap items-center gap-1.5 pr-8">{/* (room for the widget's settings button in the corner) */}
					{/* on the plot's side of the column, never on the outer edge, where the dashboard's gutter is */}
					{!columnShut && (
						<button type="button" data-testid="osc-column-toggle" aria-expanded={true} aria-label="Fold the channels to a strip"
							title="Fold the channels to a strip (switching them on and off, and the level meters, stay)"
							className="flex size-10 flex-none items-center justify-center rounded-lg text-muted transition-colors hover:bg-hover hover:text-ink"
							onClick={() => setColumnShut(true)}>
							<Icon name="sidebar" size={18} />
						</button>
					)}
					<span className="relative inline-flex items-center gap-1">
						<Segmented tall label="Display" disabled={!ready} value={state.display_mode}
							// FFT once more starts the averaging anew (as in the old version)
							onChange={(mode) => void call(mode === 'fft' && state.display_mode === 'fft' ? 'reset_fft_storage' : 'set_display_mode', ...(mode === 'fft' && state.display_mode === 'fft' ? [] : [mode]))}
							options={[
								{ value: 'time', label: 'Time trace', testId: 'osc-mode-time' },
								{
									value: 'fft', label: 'FFT', testId: 'osc-mode-fft', title: state.display_mode === 'fft' ? 'Start the averaging anew' : 'Show the spectrum',
									// the arrow to the FFT settings belongs to FFT: joined to it, "FFT ▾"
									addon: state.display_mode === 'fft' && (
										<button type="button" data-testid="osc-settings" aria-label="FFT settings" title="FFT settings" aria-expanded={settings} disabled={!ready}
											className={`flex h-9 w-7 items-center justify-center rounded-r border-l border-line text-muted hover:text-ink disabled:opacity-40 ${settings ? 'text-ink' : ''}`}
											onClick={(e) => { setSettingsAnchor(e.currentTarget.getBoundingClientRect()); setSettings(!settings); }}>
											<Icon name="chevron-down" size={14} />
										</button>
									),
								},
							]} />
						{settings && settingsAnchor && state.display_mode === 'fft' && <FftSettings anchor={settingsAnchor} state={state} ready={ready} call={call} onClose={() => setSettings(false)} />}
					</span>
					<StatusBadge status={info.status} testId={`status-${id}`} hidden={ready} />
					<span className="flex-1" />
					{state.overruns > 0 && <span className="inline-flex items-center gap-1 text-xs text-warn" title="The FFT cannot keep up: some samples are left out of the spectrum"><Icon name="warning" size={12} /> {state.overruns} overruns</span>}
					{state.recording_overruns > 0 && <span className="inline-flex items-center gap-1 text-xs text-bad"><Icon name="warning" size={12} /> {state.recording_overruns} overruns in the recording: samples lost!</span>}
					{state.is_recording && <span className="inline-flex items-center gap-1 text-xs text-bad"><Icon name="record" size={10} /> recording</span>}
					{(view || zoomedY) && <Button variant="ghost" className="!h-7 !px-2 text-xs" title="Show the whole range and put the traces back (or double click the plot; double click an axis to reset just that one)" onClick={() => { setView(null); resetY(); }}>Reset zoom</Button>}
					<span className="pr-1 text-xs tabular-nums text-faint">
						<span ref={range} data-testid="osc-range" className={view ? '' : 'sr-only'} />
						<span ref={counter} data-testid="osc-frames" className="hidden">0</span>
					</span>
				</div>
				<div className="relative min-h-0 min-w-0 flex-1 rounded-lg bg-plot">
					{/* the traces (WebGL) lie below the axes, which are drawn on the 2D canvas above, so the page's colours (theme) stay with the 2D canvas */}
					<canvas ref={glCanvas} data-testid="osc-gl" className={`pointer-events-none absolute inset-0 h-full w-full rounded-lg`} />
					<canvas
						ref={canvas}
						data-testid="osc-canvas"
						className={`absolute inset-0 h-full w-full cursor-grab active:cursor-grabbing rounded-lg border-line text-muted`}
						onWheel={zoom}
						onMouseDown={startDrag}
						onMouseMove={moveDrag}
						onMouseUp={() => (drag.current = null)}
						onMouseLeave={() => (drag.current = null)}
						onDoubleClick={doubleClick}
					/>
					{ready && (!state.is_running || active === 0) && (
						<span className="pointer-events-none absolute inset-0 flex items-center justify-center">
							{active > 0 && !state.is_running && state.stop_reason ? (
								// it stopped by itself (its camera stopped, too many frames missing): why, until the next start
								<span data-testid="osc-stop-reason" role="alert" className="mx-6 flex max-w-xl items-start gap-2 rounded-lg border border-warn/40 bg-panel/90 px-3 py-2 text-sm text-ink shadow-sm">
									<span className="mt-0.5 flex-none text-warn"><Icon name="warning" size={16} /></span>
									<span>Stopped: {String(state.stop_reason)} <span className="text-muted">· press Start</span></span>
								</span>
							) : (
								<span data-testid="osc-state" className="rounded-full border border-line bg-panel/80 px-3 py-1 text-sm text-muted shadow-sm">
									{active === 0 ? 'Switch on a channel to start' : 'Stopped · press Start'}
								</span>
							)}
						</span>
					)}
				</div>
				{error && <p role="alert" className="flex-none text-sm text-bad">{error}</p>}
				{info.error && <pre className="max-h-24 flex-none overflow-auto rounded-md bg-bad/10 p-2 text-xs text-bad">{info.error}</pre>}
			</div>
		</section>
	);
}

/** The FFT settings under the arrow next to "FFT": a panel as in the old version (sliders for the steps, the window function below). */
function FftSettings({ anchor, state, ready, call, onClose }: { anchor: DOMRect; state: Record<string, any>; ready: boolean; call: (action: string, ...args: unknown[]) => Promise<unknown>; onClose: () => void }) {
	const panel = useRef<HTMLDivElement>(null);
	useCloseOnOutside(panel, '[data-testid="osc-settings"]', onClose);
	// under the arrow, right edge at the arrow's; kept inside the window
	const left = Math.max(8, Math.min(anchor.right - 288, window.innerWidth - 288 - 8));
	const top = Math.max(8, Math.min(anchor.bottom + 4, window.innerHeight - 380));
	return createPortal(
		<div ref={panel} role="dialog" aria-label="FFT settings" data-testid="osc-fft-settings" style={{ position: 'fixed', left, top }} className="z-50 flex w-72 flex-col gap-4 rounded-lg border border-line bg-panel p-3 shadow-lg">
			<div className="text-sm font-semibold">FFT settings</div>
			<Slider showLabel label="Frequency" testId="osc-fft-frequency" disabled={!ready} values={FREQUENCIES} value={nearest(FREQUENCIES, (state.sample_rate ?? 2e6) / 2)} format={(f) => formatSI(f, 'Hz')} marks={[1e3, 1e6]} onCommit={(f) => call('set_sample_rate', 2 * f)} />
			<Slider showLabel label="Averaging duration" testId="osc-fft-averaging" disabled={!ready} values={AVERAGING} value={state.fft_averaging_duration ?? 200} format={averagingText} marks={[0, 100, 1000, 10000, -1]} onCommit={(ms) => call('set_fft_averaging_duration', ms)} />
			<Slider showLabel label="Bin count" testId="osc-fft-length" disabled={!ready} values={FFT_LENGTHS} value={state.fft_length ?? 8192} format={(n) => String(n)} onCommit={(n) => call('set_fft_length', n)} />
			<label className="flex flex-col gap-1 text-sm">
				Window function
				<Select aria-label="Window function" disabled={!ready} value={state.fft_window_function ?? 'blackman'} onChange={(e) => void call('set_fft_window_function', e.target.value)}>
					{WINDOWS.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
				</Select>
			</label>
			{state.fft_resolution_bandwidth != null && (
				<div className="text-xs text-muted tabular-nums" data-testid="osc-fft-rbw" title="The noise bandwidth of one bin: a tone reads its rms amplitude in dBV whatever it is, noise reads its power in this bandwidth">
					Resolution bandwidth {formatSI(state.fft_resolution_bandwidth, 'Hz', 3)}
				</div>
			)}
		</div>,
		document.body,
	);
}


/** The settings of one channel, beside its button (as in the old version): range and coupling. On the page's body, so the channel column does not clip it. */
function ChannelSettings({ channel, ch, offered, chooseRange, anchor, ready, call, volts, onClose }: { channel: number; ch: { range: number; coupling?: string }; offered: number[]; /** false: the driver has no range to choose */ chooseRange: boolean; anchor: DOMRect; ready: boolean; /** an action of this channel, without the channel */ call: (action: string, ...args: unknown[]) => Promise<unknown>; volts: (mV: number) => string; onClose: () => void }) {
	const panel = useRef<HTMLDivElement>(null);
	useCloseOnOutside(panel, '[data-channel-settings]', onClose);
	const ranges = offered.includes(ch.range) ? offered : [...offered, ch.range].sort((a, b) => a - b);
	return createPortal(
		<div ref={panel} role="dialog" aria-label={`Settings of channel ${channel + 1}`} data-testid={`osc-channel-settings-${channel}`}
			style={{ position: 'fixed', left: anchor.right + 6, top: Math.min(anchor.top, window.innerHeight - 190) }}
			className="z-50 flex w-72 flex-col gap-4 rounded-lg border border-line bg-panel p-3 shadow-lg">
			<div className="text-sm font-semibold">C{channel + 1} settings</div>
			{chooseRange && <Slider showLabel label="Range" testId={`osc-range-${channel}`} disabled={!ready} values={ranges} value={ch.range} format={(mV) => `± ${volts(mV)}`} marks={[100, 1000, 10000]} markFormat={volts} onCommit={(mV) => call('set_range', mV)} />}
			{ch.coupling && (
				<div className="flex flex-col gap-1 text-sm">
					Coupling
					<Segmented label="Coupling" disabled={!ready} value={ch.coupling} onChange={(c) => void call('set_coupling', c)}
						options={[{ value: 'AC', label: 'AC', testId: `osc-coupling-${channel}-ac` }, { value: 'DC', label: 'DC', testId: `osc-coupling-${channel}-dc` }]} />
				</div>
			)}
		</div>,
		document.body,
	);
}
