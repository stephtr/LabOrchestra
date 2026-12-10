import { useEffect, useRef, useState } from 'react';
import { Field } from './compact';
import { callAction, DeviceInfo } from './store';
import { StreamFrame, subscribeStream, StreamSubscription } from './stream';
import { Button, Dialog, DialogBody, Input, Segmented, Select, StatusBadge } from './ui';

type Region = { x: number; y: number; w: number; h: number };
type Feature = { name: string; type: string; access: string; value: unknown; min?: number | null; max?: number | null; unit?: string | null; category?: string | null; description?: string | null; options?: string[] | null };
const VIEWS = [['raw', 'Raw'], ['average', 'Average'], ['differential', 'Differential'], ['referenced', 'Referenced'], ['reference', 'Reference']] as const;

/** The picture of a camera: raw or processed (average, differential, referenced), zoomed by the wheel and moved by dragging (the server sends only the region and the
 *  resolution that is shown), with the levels, the reference and the camera's own features. */
export function CameraWidget({ id, info }: { id: string; info: DeviceInfo }) {
	const state = (info.state ?? {}) as Record<string, any>;
	const processing = (state.processing ?? {}) as { mode?: string; frames?: number; normalize_power?: boolean; skipped?: number };
	const ready = info.status === 'ready' || info.status === 'degraded';
	const sensor = { w: Number(state.roi?.width ?? state.sensor_width ?? 0), h: Number(state.roi?.height ?? state.sensor_height ?? 0) };
	const box = useRef<HTMLDivElement>(null);
	const canvas = useRef<HTMLCanvasElement>(null);
	const readout = useRef<HTMLSpanElement>(null);
	const histogram = useRef<HTMLCanvasElement>(null);
	const axis = useRef<{ from: number; to: number } | null>(null);
	const shown = useRef<HTMLSpanElement>(null);
	const stream = useRef<StreamSubscription | null>(null);
	const last = useRef<StreamFrame | null>(null);
	const count = useRef({ n: 0, at: performance.now() });
	const [view, setView] = useState<(typeof VIEWS)[number][0]>('raw');
	const [region, setRegion] = useState<Region | null>(null);
	const [auto, setAuto] = useState(true);
	const [levels, setLevels] = useState<[number, number]>([0, 4095]);
	const [marked, setMarked] = useState(true);
	const [size, setSize] = useState({ w: 640, h: 480 });
	const [error, setError] = useState<string | null>(null);
	const [features, setFeatures] = useState(false);
	const call = (action: string, ...args: unknown[]) => callAction(id, action, args).then(() => setError(null), (e: Error) => setError(e.message));
	const frameRegion = region ?? { x: 0, y: 0, w: sensor.w, h: sensor.h };

	const params = () => ({
		view,
		...(region ? { region: [region.x, region.y, region.w, region.h] } : {}),
		max_width: size.w, max_height: size.h,
		...(auto ? {} : { levels }),
		mark_saturated: marked && view === 'raw',
	});
	const paramsRef = useRef(params);
	paramsRef.current = params;

	// the canvas is as large as the room (in device pixels): the server bins the image to fit, nothing larger is sent
	useEffect(() => {
		const element = box.current;
		if (!element) return;
		const observer = new ResizeObserver(() => {
			const r = element.getBoundingClientRect();
			const ratio = window.devicePixelRatio || 1;
			setSize({ w: Math.max(16, Math.round(r.width * ratio)), h: Math.max(16, Math.round(r.height * ratio)) });
		});
		observer.observe(element);
		return () => observer.disconnect();
	}, []);

	useEffect(() => {
		if (!ready) return;
		stream.current = subscribeStream(id, 'image', paramsRef.current(), (frame) => {
			last.current = frame;
			draw(canvas.current, box.current, frame);
			axis.current = drawHistogram(histogram.current, frame);
			count.current.n++;
			const now = performance.now();
			if (now - count.current.at > 1000) {
				if (shown.current) shown.current.textContent = `${((count.current.n * 1000) / (now - count.current.at)).toFixed(0)} shown`;
				count.current = { n: 0, at: now };
			}
		});
		return () => stream.current?.close();
	}, [id, ready]);
	useEffect(() => { stream.current?.update(params()); }, [view, region, auto, levels, marked, size]); // eslint-disable-line react-hooks/exhaustive-deps

	// a changed readout region of the camera changes the image's coordinates: show everything again
	useEffect(() => setRegion(null), [state.roi?.width, state.roi?.height]);

	function pixelAt(event: { clientX: number; clientY: number }) {
		const el = canvas.current, frame = last.current;
		if (!el || !frame) return null;
		const rect = el.getBoundingClientRect();
		const fx = (event.clientX - rect.left) / rect.width, fy = (event.clientY - rect.top) / rect.height;
		const m = frame.meta, region = (m.region as number[]) ?? [0, 0, m.width, m.height];
		const ix = Math.floor(fx * m.width), iy = Math.floor(fy * m.height);
		if (ix < 0 || iy < 0 || ix >= m.width || iy >= m.height) return null;
		const grey = frame.bytes[iy * m.width + ix] ?? 0;
		const low = Number(m.low ?? 0), high = Number(m.high ?? 255);
		return { x: Math.floor(region[0]! + (ix + 0.5) * (m.binning ?? 1)), y: Math.floor(region[1]! + (iy + 0.5) * (m.binning ?? 1)), value: low + (grey / 255) * (high - low), fx, fy };
	}

	function wheel(event: React.WheelEvent) {
		const p = pixelAt(event);
		if (!p || !sensor.w) return;
		const factor = event.deltaY < 0 ? 0.8 : 1.25;
		const r = frameRegion;
		const w = Math.min(sensor.w, Math.max(16, Math.round(r.w * factor))), h = Math.min(sensor.h, Math.max(16, Math.round(r.h * factor)));
		const x = Math.round(Math.min(sensor.w - w, Math.max(0, p.x - p.fx * w))), y = Math.round(Math.min(sensor.h - h, Math.max(0, p.y - p.fy * h)));
		setRegion(w >= sensor.w && h >= sensor.h ? null : { x, y, w, h });
	}

	// choosing the levels on the histogram: the nearer of the two lines follows the pointer; a double click goes back to automatic levels
	const histDrag = useRef<0 | 1 | null>(null);
	const lineValue = (event: { clientX: number }) => {
		const el = histogram.current, a = axis.current;
		if (!el || !a) return null;
		const rect = el.getBoundingClientRect();
		return a.from + Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width)) * (a.to - a.from);
	};
	const current = (): [number, number] => (auto && last.current ? [Number(last.current.meta.low ?? levels[0]), Number(last.current.meta.high ?? levels[1])] : levels);
	const nearest = (event: { clientX: number }): 0 | 1 => {
		const v = lineValue(event) ?? 0, [low, high] = current();
		return Math.abs(v - low) <= Math.abs(v - high) ? 0 : 1;
	};
	const setLevel = (which: 0 | 1, event: { clientX: number }) => {
		const v = lineValue(event);
		if (v === null) return;
		const [low, high] = current();
		const next: [number, number] = which === 0 ? [Math.min(v, high - 1e-9), high] : [low, Math.max(v, low + 1e-9)];
		setAuto(false);
		setLevels([Number(next[0].toPrecision(6)), Number(next[1].toPrecision(6))]);
	};

	const drag = useRef<{ x: number; y: number; region: Region } | null>(null);
	function move(event: React.PointerEvent) {
		const p = pixelAt(event);
		if (readout.current) readout.current.textContent = p ? `x ${p.x}  y ${p.y}  ≈ ${Number(p.value.toPrecision(5))}` : '';
		const d = drag.current, el = canvas.current;
		if (!d || !el) return;
		const rect = el.getBoundingClientRect();
		const dx = ((event.clientX - d.x) / rect.width) * d.region.w, dy = ((event.clientY - d.y) / rect.height) * d.region.h;
		setRegion({ ...d.region, x: Math.round(Math.min(sensor.w - d.region.w, Math.max(0, d.region.x - dx))), y: Math.round(Math.min(sensor.h - d.region.h, Math.max(0, d.region.y - dy))) });
	}

	const running = state.running === true;
	const referencing = view === 'referenced' || view === 'reference';
	return (
		<div data-testid={`camera-${id}`} className="flex h-full min-h-64 flex-col gap-2 p-2">
			<div className="flex flex-wrap items-center gap-2">
				<Button variant={running ? 'default' : 'primary'} data-testid="camera-start" disabled={!ready} onClick={() => void call(running ? 'stop' : 'start')}>{running ? 'Stop' : 'Start'}</Button>
				<label className="flex items-center gap-1 text-xs text-muted">Exposure
					<Field testId="camera-exposure" label="Exposure in milliseconds" suffix="ms" value={state.exposure} format={(v) => String(Number(v.toPrecision(4)))} parse={parseFloat} onCommit={(v) => void call('set_exposure', v)} />
				</label>
				<Segmented label="Image" value={view} onChange={(v) => { setView(v); if (v !== 'raw' && v !== 'reference' && processing.mode !== v) void call('set_processing', v, processing.frames ?? 20, processing.normalize_power ?? false); }} options={VIEWS.filter(([v]) => v !== 'reference' || state.has_reference).map(([value, label]) => ({ value, label }))} />
				{view !== 'raw' && view !== 'reference' && (
					<>
						<label className="flex items-center gap-1 text-xs text-muted">Frames
							<Field testId="camera-frames" label="Frames of the average or of each half of the difference" value={processing.frames} format={String} parse={(t) => Math.round(parseFloat(t))} onCommit={(v) => void call('set_processing', processing.mode === 'none' ? view : processing.mode, v, processing.normalize_power ?? false)} className="w-16 rounded-md" />
						</label>
						<label className="flex items-center gap-1 text-xs text-muted"><input type="checkbox" checked={processing.normalize_power ?? false} onChange={(e) => void call('set_processing', processing.mode === 'none' ? view : processing.mode, processing.frames ?? 20, e.target.checked)} />Normalise power</label>
					</>
				)}
				{referencing || view === 'differential' ? (
					<>
						<Button data-testid="camera-take-reference" disabled={!running} title="Makes the reference image of the next 100 frames" onClick={() => void call('take_reference', 100)}>Take reference</Button>
						{state.has_reference === true && <Button onClick={() => void call('clear_reference')}>Clear</Button>}
					</>
				) : null}
				<span className="flex-1" />
				<label className="flex items-center gap-1 text-xs text-muted"><input type="checkbox" checked={auto} onChange={(e) => setAuto(e.target.checked)} />Auto levels</label>
				{!auto && (
					<span className="flex items-center gap-1">
						<Input aria-label="Black level" className="!w-20" type="number" value={levels[0]} onChange={(e) => setLevels([Number(e.target.value), levels[1]])} />
						<Input aria-label="White level" className="!w-20" type="number" value={levels[1]} onChange={(e) => setLevels([levels[0], Number(e.target.value)])} />
					</span>
				)}
				{view === 'raw' && <label className="flex items-center gap-1 text-xs text-muted"><input type="checkbox" checked={marked} onChange={(e) => setMarked(e.target.checked)} />Mark saturated</label>}
				{region && <Button onClick={() => setRegion(null)}>Reset zoom</Button>}
				<Button data-testid="camera-features" onClick={() => setFeatures(true)}>All features</Button>
			</div>
			<canvas
				ref={histogram}
				data-testid="camera-histogram"
				height={56}
				width={1024}
				className="h-14 w-full flex-none cursor-ew-resize rounded-md bg-plot"
				title="The values in the picture. Drag the black and the white line to set the levels"
				onPointerDown={(e) => { histDrag.current = nearest(e); (e.target as HTMLElement).setPointerCapture(e.pointerId); }}
				onPointerMove={(e) => { if (histDrag.current !== null) setLevel(histDrag.current, e); }}
				onPointerUp={() => { histDrag.current = null; }}
				onDoubleClick={() => setAuto(true)}
			/>
			<div ref={box} className="relative min-h-0 flex-1 overflow-hidden rounded-md bg-plot">
				<canvas
					ref={canvas}
					data-testid="camera-canvas"
					className="absolute inset-0 m-auto cursor-crosshair"
					style={{ imageRendering: 'pixelated' }}
					onWheel={wheel}
					onPointerDown={(e) => { drag.current = { x: e.clientX, y: e.clientY, region: frameRegion }; (e.target as HTMLElement).setPointerCapture(e.pointerId); }}
					onPointerUp={() => { drag.current = null; }}
					onPointerMove={move}
					onPointerLeave={() => { if (readout.current) readout.current.textContent = ''; }}
					onDoubleClick={() => setRegion(null)}
				/>
				{!ready && <div className="absolute inset-0 grid place-items-center text-sm text-muted">The camera is {info.status}</div>}
			</div>
			<div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs tabular-nums text-muted">
				<StatusBadge status={running ? 'running' : 'stopped'} />
				<span>{Number(state.frame_rate ?? 0).toFixed(state.frame_rate >= 100 ? 0 : 1)} fps acquired</span>
				<span ref={shown}>0 shown</span>
				<span className={state.frames_dropped > 0 ? 'text-warn' : ''}>{state.frames_dropped ?? 0} dropped</span>
				<span title="How full the camera's buffer is" className={state.buffer_usage > 0.8 ? 'text-warn' : ''}>buffer {Math.round((state.buffer_usage ?? 0) * 100)} %</span>
				{state.recording === true && <span className={state.recording_dropped > 0 ? 'text-bad' : 'text-bad'}>● {state.recording_frames} frames, {state.recording_rate} MB/s{state.recording_dropped > 0 ? `, ${state.recording_dropped} lost` : ''}</span>}
				{processing.mode && processing.mode !== 'none' && (processing.skipped ?? 0) > 0 && <span className="text-warn" title="The processing could not keep up with the frames">processing skips {processing.skipped} %</span>}
				<span className="flex-1" />
				<span ref={readout} data-testid="camera-readout" />
				{error && <span className="text-bad" title={error}>{error.slice(0, 80)}</span>}
			</div>
			{features && <FeaturesDialog id={id} onClose={() => setFeatures(false)} />}
		</div>
	);
}

/** The distribution of the values of the picture (log height, so that a few bright pixels do not flatten it) with the two level lines; returns the values the axis spans. */
function drawHistogram(el: HTMLCanvasElement | null, frame: StreamFrame): { from: number; to: number } | null {
	const bins = frame.meta.histogram as number[] | undefined;
	if (!el || !bins) return null;
	const context = el.getContext('2d');
	if (!context) return null;
	const low = Number(frame.meta.low ?? frame.meta.histogram_min), high = Number(frame.meta.high ?? frame.meta.histogram_max);
	const hmin = Number(frame.meta.histogram_min), hmax = Number(frame.meta.histogram_max);
	const from = hmin, to = hmax, span = to - from || 1; // fixed: the whole range, so that the picture does not move
	const style = getComputedStyle(el);
	const { width, height } = el;
	context.clearRect(0, 0, width, height);
	const peak = Math.log1p(Math.max(...bins, 1));
	context.fillStyle = style.color || '#888';
	context.globalAlpha = 0.55;
	const x0 = 0, bar = width / bins.length;
	bins.forEach((count, i) => {
		const h = (Math.log1p(count) / peak) * (height - 4);
		context.fillRect(x0 + i * bar, height - h, Math.ceil(bar), h);
	});
	context.globalAlpha = 1;
	for (const [value, colour] of [[low, '#9ca3af'], [high, '#f3f4f6']] as const) {
		const x = Math.min(width - 2, Math.max(1, ((value - from) / span) * width));
		context.fillStyle = colour;
		context.fillRect(Math.round(x) - 1, 0, 3, height);
		context.strokeStyle = '#0006';
		context.strokeRect(Math.round(x) - 1.5, 0.5, 4, height - 1);
	}
	return { from, to };
}

/** Draws an 8-bit grey image (255 of a raw image with marked saturation in red) as it came from the server. */
function draw(el: HTMLCanvasElement | null, room: HTMLElement | null, frame: StreamFrame) {
	if (!el) return;
	const { width, height } = frame.meta as { width: number; height: number };
	if (!width || !height || frame.bytes.length < width * height) return;
	if (el.width !== width || el.height !== height) { el.width = width; el.height = height; }
	// as large as the room allows, with the shape of the image
	if (room) {
		const fit = Math.min(room.clientWidth / width, room.clientHeight / height);
		el.style.width = `${Math.floor(width * fit)}px`;
		el.style.height = `${Math.floor(height * fit)}px`;
	}
	const context = el.getContext('2d');
	if (!context) return;
	const image = context.createImageData(width, height);
	const out = image.data;
	const mark = frame.meta.view === 'raw';
	for (let i = 0, n = width * height; i < n; i++) {
		const g = frame.bytes[i]!;
		const o = i * 4;
		if (g === 255 && mark && frame.meta.saturated > 0) { out[o] = 255; out[o + 1] = 40; out[o + 2] = 40; }
		else { out[o] = g; out[o + 1] = g; out[o + 2] = g; }
		out[o + 3] = 255;
	}
	context.putImageData(image, 0, 0);
}

/** Every setting of the camera by name (the GenICam features, or what the vendor's driver offers), to read and to change. */
function FeaturesDialog({ id, onClose }: { id: string; onClose: () => void }) {
	const [features, setFeatures] = useState<Feature[] | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [filter, setFilter] = useState('');
	const load = () => callAction(id, 'list_features', []).then((r) => setFeatures(r as Feature[]), (e: Error) => setError(e.message));
	useEffect(() => { void load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
	const set = (name: string, value: unknown) => callAction(id, 'set_feature', [name, value]).then(() => { setError(null); return load(); }, (e: Error) => setError(e.message));
	const shown = (features ?? []).filter((f) => `${f.name} ${f.category ?? ''}`.toLowerCase().includes(filter.toLowerCase()));
	return (
		<Dialog title="All features" testId="camera-features-dialog" onClose={onClose} width="max-w-3xl">
			{() => (
				<DialogBody>
					<Input data-autofocus placeholder="Search" value={filter} onChange={(e) => setFilter(e.target.value)} />
					{error && <p className="text-sm text-bad">{error}</p>}
					{!features && !error && <p className="text-sm text-muted">Reading the camera…</p>}
					<table className="w-full text-sm">
						<tbody>
							{shown.map((f) => (
								<tr key={f.name} className="border-b border-line align-top">
									<td className="py-1 pr-3"><div className="font-medium">{f.name}</div><div className="text-xs text-faint" title={f.description ?? undefined}>{f.category ?? ''}</div></td>
									<td className="py-1"><FeatureValue feature={f} onSet={(v) => void set(f.name, v)} /></td>
									<td className="py-1 pl-2 text-xs text-faint">{f.unit ?? ''}{f.min != null && f.max != null ? ` ${f.min} … ${f.max}` : ''}</td>
								</tr>
							))}
						</tbody>
					</table>
				</DialogBody>
			)}
		</Dialog>
	);
}

function FeatureValue({ feature, onSet }: { feature: Feature; onSet: (value: unknown) => void }) {
	const [draft, setDraft] = useState<string | null>(null);
	const writable = feature.access.includes('w');
	if (feature.type === 'command') return <Button disabled={!writable} onClick={() => onSet(true)}>Run</Button>;
	if (feature.type === 'bool') return <input type="checkbox" disabled={!writable} checked={feature.value === true} onChange={(e) => onSet(e.target.checked)} />;
	if (feature.type === 'enum' && feature.options) {
		return <Select disabled={!writable} value={String(feature.value)} onChange={(e) => onSet(e.target.value)}>{feature.options.map((o) => <option key={o}>{o}</option>)}</Select>;
	}
	const numeric = feature.type === 'int' || feature.type === 'float';
	const commit = () => {
		if (draft === null) return;
		const v = numeric ? Number(draft) : draft;
		setDraft(null);
		if (!numeric || Number.isFinite(v as number)) onSet(v);
	};
	return <Input className="!w-48" disabled={!writable} value={draft ?? String(feature.value ?? '')} onChange={(e) => setDraft(e.target.value)} onBlur={commit} onKeyDown={(e) => e.key === 'Enter' && commit()} />;
}
