import { useContext, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { DockContext } from './dock';
import { callAction, DeviceInfo } from './store';
import { Button, Icon, IconButton, Segmented, Select, StatusBadge } from './ui';
import { StepSlider } from './StepSlider';
import { StreamFrame, subscribeStream, StreamSubscription } from './stream';

const COLORS = ['#3b82f6', '#ef4444', '#22c55e', '#f59e0b'];
const FFT_LENGTHS = Array.from({ length: 12 }, (_, i) => 2 ** (i + 9));
const WINDOWS: [string, string][] = [['rectangular', 'Rectangular'], ['hann', 'Hann'], ['blackman', 'Blackman'], ['nuttall', 'Nuttall'], ['blackman-nuttall', 'Blackman-Nuttall']];
const AVERAGING = [0, 50, 100, 200, 500, 1000, 2000, 5000, 10000, -1];
/** 1 kHz, 2 kHz, 5 kHz, ... 10 MHz */
const FREQUENCIES = [3, 4, 5, 6].flatMap((e) => [1, 2, 5].map((m) => m * 10 ** e)).concat(1e7);
const averagingText = (ms: number) => (ms < 0 ? '∞' : ms === 0 ? 'off' : ms < 1000 ? `${ms} ms` : `${ms / 1000} s`);
/** How long a channel's meter stays red after its signal reached the range. */
const CLIP_MEMORY_S = 30;
const RANGES = [50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000];

/** 1.5e6 -> "1.5 MHz", 2e-4 -> "200 µs" */
export function formatSI(value: number, unit: string): string {
	if (value === 0 || !Number.isFinite(value)) return `${value} ${unit}`;
	const prefixes = ['p', 'n', 'µ', 'm', '', 'k', 'M', 'G'];
	const exponent = Math.max(-4, Math.min(3, Math.floor(Math.log10(Math.abs(value)) / 3)));
	const scaled = value / 10 ** (exponent * 3);
	return `${Number(scaled.toPrecision(4))} ${prefixes[exponent + 4]}${unit}`;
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

function draw(canvas: HTMLCanvasElement, frame: StreamFrame, view: { min: number; max: number } | null) {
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
	const left = 62, right = 10, top = 8, bottom = 24;
	const plotW = width - left - right;
	const plotH = height - top - bottom;
	const xMin: number = view?.min ?? meta.x_min_decimated;
	const xMax: number = view?.max ?? meta.x_max_decimated;
	let yMin = Infinity, yMax = -Infinity;
	for (let i = 0; i < data.length; i++) {
		const v = data[i]!;
		if (v < yMin) yMin = v;
		if (v > yMax) yMax = v;
	}
	if (!(yMax > yMin)) [yMin, yMax] = [yMin - 1, yMax + 1];
	const pad = 0.05 * (yMax - yMin);
	[yMin, yMax] = [yMin - pad, yMax + pad];

	context.font = '11px system-ui, sans-serif';
	context.strokeStyle = gridColor;
	context.fillStyle = textColor;
	context.lineWidth = 1;
	for (const t of niceTicks(xMin, xMax, 8)) {
		const x = left + ((t - xMin) / (xMax - xMin)) * plotW;
		context.beginPath(); context.moveTo(x, top); context.lineTo(x, top + plotH); context.stroke();
		context.textAlign = 'center';
		context.fillText(formatSI(t, isFft ? 'Hz' : 's'), x, height - 8);
	}
	for (const t of niceTicks(yMin, yMax, 6)) {
		const y = top + plotH - ((t - yMin) / (yMax - yMin)) * plotH;
		context.beginPath(); context.moveTo(left, y); context.lineTo(left + plotW, y); context.stroke();
		context.textAlign = 'right';
		context.fillText(isFft ? `${Number(t.toPrecision(4))} dB` : formatSI(t, 'V'), left - 6, y + 4);
	}
	const dx = (meta.x_max_decimated - meta.x_min_decimated) / Math.max(1, length - 1);
	context.save();
	context.beginPath();
	context.rect(left, top, plotW, plotH);
	context.clip();
	channels.forEach((channel, row) => {
		context.strokeStyle = COLORS[channel % COLORS.length]!;
		context.lineWidth = 1.2;
		context.beginPath();
		for (let i = 0; i < length; i++) {
			const x = left + ((meta.x_min_decimated + i * dx - xMin) / (xMax - xMin)) * plotW;
			const y = top + plotH - ((data[row * length + i]! - yMin) / (yMax - yMin)) * plotH;
			if (i === 0) context.moveTo(x, y); else context.lineTo(x, y);
		}
		context.stroke();
	});
	context.restore();
	context.strokeStyle = gridColor;
	context.strokeRect(left, top, plotW, plotH);
}

/** The oscilloscope: spectrum or time trace from the display stream, with the controls of the instrument. */
export function OscilloscopeWidget({ id, instanceId, info }: { id: string; /** the device */ instanceId?: string; info: DeviceInfo }) {
	const dock = useContext(DockContext);
	const state = (info.state ?? {}) as Record<string, any>;
	const ready = info.status === 'ready' || info.status === 'degraded';
	const canvas = useRef<HTMLCanvasElement>(null);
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
	rangesRef.current = ((state.channels ?? []) as { range_in_millivolts: number }[]).map((c) => c.range_in_millivolts / 1000);
	const call = (action: string, ...args: unknown[]) => callAction(id, action, args).then(() => setError(null), (e: Error) => setError(e.message));

	/** The peak of each channel against its range, linear (400 mV in a 500 mV range fills 80 %); the highest level of the
	 * last 1.5 s stays as a mark. Grey (calm), amber from 70 %, red at the range (the signal is clipped) and for 30 s after. */
	function showLevels(channels: number[], peaks: number[] | undefined, clippedAgo: (number | null)[] | undefined) {
		const now = performance.now();
		rangesRef.current.forEach((range, c) => {
			const at = channels.indexOf(c);
			const ratio = at >= 0 && peaks?.[at] != null && range > 0 ? peaks[at]! / range : 0;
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

	useEffect(() => {
		if (!ready) return;
		const subscription = subscribeStream(id, 'display', {}, (frame) => {
			lastFrame.current = frame;
			frames.current += 1;
			const el = canvas.current;
			if (!el) return;
			draw(el, frame, viewRef.current);
			showLevels(frame.meta.channels, frame.meta.peaks, frame.meta.clipped_ago);
			el.dataset.mode = frame.meta.mode;
			el.dataset.channels = frame.meta.channels.join(',');
			el.dataset.fftLength = String(frame.meta.fft_length);
			el.dataset.length = String(frame.meta.length);
			if (counter.current) counter.current.textContent = String(frames.current);
			if (range.current) range.current.textContent = `${formatSI(viewRef.current?.min ?? frame.meta.x_min_decimated, frame.meta.mode === 'fft' ? 'Hz' : 's')} to ${formatSI(viewRef.current?.max ?? frame.meta.x_max_decimated, frame.meta.mode === 'fft' ? 'Hz' : 's')}`;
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
			if (frame) draw(el, frame, viewRef.current);
		};
		const observer = new ResizeObserver(repaint);
		observer.observe(el);
		const media = [window.matchMedia('(prefers-color-scheme: dark)'), window.matchMedia(`(resolution: ${window.devicePixelRatio || 1}dppx)`)];
		media.forEach((m) => m.addEventListener('change', repaint));
		return () => {
			observer.disconnect();
			media.forEach((m) => m.removeEventListener('change', repaint));
		};
	}, []);

	// the zoom: the server renders just the part that is asked for
	useEffect(() => {
		stream.current?.update(view ? { x_min: view.min, x_max: view.max } : {});
	}, [view]);

	useEffect(() => setView(null), [state.display_mode]);

	function zoom(event: React.WheelEvent<HTMLCanvasElement>) {
		const frame = lastFrame.current;
		if (!frame) return;
		const rect = event.currentTarget.getBoundingClientRect();
		const fraction = Math.min(1, Math.max(0, (event.clientX - rect.left - 62) / (rect.width - 72)));
		const [lo, hi] = view ? [view.min, view.max] : [frame.meta.x_min, frame.meta.x_max];
		const at = lo + fraction * (hi - lo);
		const factor = event.deltaY < 0 ? 0.7 : 1 / 0.7;
		const next = { min: Math.max(frame.meta.x_min, at - (at - lo) * factor), max: Math.min(frame.meta.x_max, at + (hi - at) * factor) };
		setView(next.max - next.min >= frame.meta.x_max - frame.meta.x_min ? null : next);
	}

	const drag = useRef<{ x: number; min: number; max: number } | null>(null);
	function startDrag(event: React.MouseEvent<HTMLCanvasElement>) {
		const frame = lastFrame.current;
		if (!frame || !view) return;
		drag.current = { x: event.clientX, min: view.min, max: view.max };
	}
	function moveDrag(event: React.MouseEvent<HTMLCanvasElement>) {
		const frame = lastFrame.current;
		if (!drag.current || !frame) return;
		const span = drag.current.max - drag.current.min;
		let shift = -((event.clientX - drag.current.x) / (event.currentTarget.clientWidth - 72)) * span;
		shift = Math.min(frame.meta.x_max - drag.current.max, Math.max(frame.meta.x_min - drag.current.min, shift));
		setView({ min: drag.current.min + shift, max: drag.current.max + shift });
	}

	const channels: { channel_active: boolean; range_in_millivolts: number; coupling?: string }[] = state.channels ?? [];
	const [channelPanel, setChannelPanel] = useState<{ channel: number; anchor: DOMRect } | null>(null);
	const [settings, setSettings] = useState(false);
	const active = channels.filter((c) => c.channel_active).length;
	const volts = (mV: number) => (mV >= 1000 ? `${mV / 1000} V` : `${mV} mV`);
	return (
		<section data-testid={`device-${id}`} className="flex h-full min-h-0 gap-1.5 bg-ground p-1.5">
			<div className={`flex flex-none flex-col gap-2 overflow-y-auto ${instanceId && dock?.count(instanceId) ? 'w-40' : 'w-32'}`}>
				{/* as in the old version: Start at the top of the column, as tall as a channel's button and as the toolbar beside it */}
				<Button data-testid="osc-run" variant={state.running ? 'default' : 'primary'} icon={state.running ? 'stop' : 'play'} className="!h-10 w-full flex-none !rounded-lg" disabled={!ready} onClick={() => void call(state.running ? 'stop' : 'start')}>
					{state.running ? 'Stop' : 'Start'}
				</Button>
				{channels.map((ch, i) => {
					const color = COLORS[i % COLORS.length];
					const open = channelPanel?.channel === i;
					return (
						// as in the old version: a button per channel with its colour along the left edge (faint when off), and an arrow to its settings
						<div key={i} className="flex flex-none gap-px">
							<button data-testid={`osc-channel-${i}`} aria-pressed={ch.channel_active} disabled={!ready} onClick={() => void call('set_channel_active', i, !ch.channel_active)}
								className={`relative h-10 min-w-0 flex-1 overflow-hidden rounded-l-lg border-l-[6px] bg-raised text-sm transition-colors hover:bg-hover disabled:opacity-40 ${ch.channel_active ? 'text-ink' : 'text-faint'}`}
								style={{ borderLeftColor: ch.channel_active ? color : `${color}40` }}
								title={`${ch.channel_active ? 'Switch channel off' : 'Switch channel on'}${ch.coupling ? ` (${ch.coupling} coupling)` : ''}`}>
								{/* one line: the channel, and its range at the right end (without the ±, which the panel shows: so that 500 mV fits) */}
								<span className="flex w-full items-baseline justify-between gap-1 px-2">
									<span className="font-medium">C{i + 1}</span>
									<span className={`truncate text-xs tabular-nums ${ch.channel_active ? 'text-muted' : 'text-faint'}`} title={`Range ±${volts(ch.range_in_millivolts)}`}>{volts(ch.range_in_millivolts)}</span>
								</span>
								{/* the level meter along the bottom: how much of the range the signal uses */}
								<span data-testid={`osc-meter-${i}`} className={`pointer-events-none absolute inset-x-0 bottom-0 h-[2px] transition-opacity ${ch.channel_active && state.running ? '' : 'opacity-0'}`}>
									<span ref={(el) => { meters.current[i] = el; }} className="lo-meter absolute inset-y-0 left-0" style={{ width: 0 }} />
									<span ref={(el) => { holds.current[i] = el; }} className="absolute inset-y-0 w-[2px] -translate-x-full bg-muted" style={{ left: 0, opacity: 0 }} />
								</span>
							</button>
							<button type="button" aria-label={`Settings of channel ${i + 1}`} title={`Settings of channel ${i + 1}`} aria-expanded={open} disabled={!ready} data-channel-settings
								className={`flex h-10 w-8 flex-none items-center justify-center rounded-r-lg text-muted transition-colors hover:bg-hover hover:text-ink disabled:opacity-40 ${open ? 'bg-hover text-ink' : 'bg-raised'}`}
								onClick={(e) => setChannelPanel(open ? null : { channel: i, anchor: e.currentTarget.getBoundingClientRect() })}>
								<Icon name="chevron-right" size={16} />
							</button>
						</div>
					);
				})}
				{channelPanel && channels[channelPanel.channel] && (
					<ChannelSettings key={channelPanel.channel} channel={channelPanel.channel} ch={channels[channelPanel.channel]!} anchor={channelPanel.anchor} ready={ready} call={call} volts={volts} onClose={() => setChannelPanel(null)} />
				)}
				{instanceId && dock?.render(instanceId)}
			</div>
			<div className="flex min-h-0 min-w-0 flex-1 flex-col gap-2">
				<div className="flex min-h-10 flex-none flex-wrap items-center gap-1.5">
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
											onClick={() => setSettings(!settings)}>
											<Icon name="chevron-down" size={14} />
										</button>
									),
								},
							]} />
						{settings && state.display_mode === 'fft' && <FftSettings state={state} ready={ready} call={call} onClose={() => setSettings(false)} />}
					</span>
					<StatusBadge status={info.status} testId={`status-${id}`} hidden={ready} />
					<span className="flex-1" />
					{state.overruns > 0 && <span className="inline-flex items-center gap-1 text-xs text-warn" title="The FFT cannot keep up: some samples are left out of the spectrum"><Icon name="warning" size={12} /> {state.overruns} overruns</span>}
					{state.recording_overruns > 0 && <span className="inline-flex items-center gap-1 text-xs text-bad"><Icon name="warning" size={12} /> {state.recording_overruns} overruns in the recording: samples lost!</span>}
					{state.recording && <span className="inline-flex items-center gap-1 text-xs text-bad"><Icon name="record" size={10} /> recording</span>}
					{view && <Button variant="ghost" className="!h-7 !px-2 text-xs" title="Show the whole range (or double click the plot)" onClick={() => setView(null)}>Reset zoom</Button>}
					<span className="pr-1 text-xs tabular-nums text-faint">
						<span ref={range} data-testid="osc-range" className={view ? '' : 'sr-only'} />
						<span ref={counter} data-testid="osc-frames" className="hidden">0</span>
					</span>
				</div>
				<div className="relative min-h-0 min-w-0 flex-1">
					<canvas
						ref={canvas}
						data-testid="osc-canvas"
						className="absolute inset-0 h-full w-full cursor-crosshair rounded-lg border-line bg-plot text-muted"
						onWheel={zoom}
						onMouseDown={startDrag}
						onMouseMove={moveDrag}
						onMouseUp={() => (drag.current = null)}
						onMouseLeave={() => (drag.current = null)}
						onDoubleClick={() => setView(null)}
					/>
					{ready && (!state.running || active === 0) && (
						<span className="pointer-events-none absolute inset-0 flex items-center justify-center text-sm text-faint">{!state.running ? 'Stopped' : 'No channel is on'}</span>
					)}
				</div>
				{error && <p role="alert" className="flex-none text-sm text-bad">{error}</p>}
				{info.error && <pre className="max-h-24 flex-none overflow-auto rounded-md bg-bad/10 p-2 text-xs text-bad">{info.error}</pre>}
			</div>
		</section>
	);
}

/** The FFT settings under the arrow next to "FFT": a panel as in the old version (sliders for the steps, the window function below). */
function FftSettings({ state, ready, call, onClose }: { state: Record<string, any>; ready: boolean; call: (action: string, ...args: unknown[]) => Promise<unknown>; onClose: () => void }) {
	const panel = useRef<HTMLDivElement>(null);
	useCloseOnOutside(panel, '[data-testid="osc-settings"]', onClose);
	return (
		<div ref={panel} role="dialog" aria-label="FFT settings" data-testid="osc-fft-settings" className="absolute left-0 top-full z-30 mt-1 flex w-72 flex-col gap-4 rounded-lg border border-line bg-panel p-3 shadow-lg">
			<div className="text-sm font-semibold">FFT settings</div>
			<StepSlider label="Frequency" testId="osc-fft-frequency" disabled={!ready} values={FREQUENCIES} value={state.fft_frequency ?? 1e6} format={(f) => formatSI(f, 'Hz')} marks={[1e3, 1e6]} onCommit={(f) => void call('set_fft_frequency', f)} />
			<StepSlider label="Averaging duration" testId="osc-fft-averaging" disabled={!ready} values={AVERAGING} value={state.fft_averaging_duration_ms ?? 200} format={averagingText} marks={[0, 100, 1000, 10000, -1]} onCommit={(ms) => void call('set_fft_averaging_duration', ms)} />
			<StepSlider label="Bin count" testId="osc-fft-length" disabled={!ready} values={FFT_LENGTHS} value={state.fft_length ?? 8192} format={(n) => String(n)} onCommit={(n) => void call('set_fft_bin_count', n)} />
			<label className="flex flex-col gap-1 text-sm">
				Window function
				<Select aria-label="Window function" disabled={!ready} value={state.fft_window_function ?? 'blackman'} onChange={(e) => void call('set_fft_window_function', e.target.value)}>
					{WINDOWS.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
				</Select>
			</label>
		</div>
	);
}

/** Closes a floating panel on a click elsewhere (not on the button that opened it, which toggles it itself) and on Escape. */
function useCloseOnOutside(panel: React.RefObject<HTMLElement | null>, opener: string, onClose: () => void) {
	const close = useRef(onClose);
	close.current = onClose;
	useEffect(() => {
		const away = (e: PointerEvent) => { if (e.target instanceof Element && !panel.current?.contains(e.target) && !e.target.closest(opener)) close.current(); };
		const key = (e: KeyboardEvent) => { if (e.key === 'Escape') close.current(); };
		document.addEventListener('pointerdown', away, true);
		document.addEventListener('keydown', key);
		return () => { document.removeEventListener('pointerdown', away, true); document.removeEventListener('keydown', key); };
	}, [panel, opener]);
}

/** The settings of one channel, beside its button (as in the old version): range and coupling. On the page's body, so the channel column does not clip it. */
function ChannelSettings({ channel, ch, anchor, ready, call, volts, onClose }: { channel: number; ch: { range_in_millivolts: number; coupling?: string }; anchor: DOMRect; ready: boolean; call: (action: string, ...args: unknown[]) => Promise<unknown>; volts: (mV: number) => string; onClose: () => void }) {
	const panel = useRef<HTMLDivElement>(null);
	useCloseOnOutside(panel, '[data-channel-settings]', onClose);
	const ranges = RANGES.includes(ch.range_in_millivolts) ? RANGES : [...RANGES, ch.range_in_millivolts].sort((a, b) => a - b);
	return createPortal(
		<div ref={panel} role="dialog" aria-label={`Settings of channel ${channel + 1}`} data-testid={`osc-channel-settings-${channel}`}
			style={{ position: 'fixed', left: anchor.right + 6, top: Math.min(anchor.top, window.innerHeight - 190) }}
			className="z-50 flex w-72 flex-col gap-4 rounded-lg border border-line bg-panel p-3 shadow-lg">
			<div className="text-sm font-semibold">C{channel + 1} settings</div>
			<StepSlider label="Range" testId={`osc-range-${channel}`} disabled={!ready} values={ranges} value={ch.range_in_millivolts} format={(mV) => `± ${volts(mV)}`} marks={[100, 1000, 10000]} markFormat={volts} onCommit={(mV) => void call('set_range', channel, mV)} />
			{ch.coupling && (
				<div className="flex flex-col gap-1 text-sm">
					Coupling
					<Segmented label="Coupling" disabled={!ready} value={ch.coupling} onChange={(c) => void call('set_coupling', channel, c)}
						options={[{ value: 'AC', label: 'AC', testId: `osc-coupling-${channel}-ac` }, { value: 'DC', label: 'DC', testId: `osc-coupling-${channel}-dc` }]} />
				</div>
			)}
		</div>,
		document.body,
	);
}
