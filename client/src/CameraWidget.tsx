import { useInWindow } from './WidgetWindow';
import { ReactNode, useContext, useEffect, useRef, useState } from 'react';
import { OwnPropsContext, useOwnProp } from './dock';
import { StartStop } from './StartStop';
import { RoiLimits, snapRoi } from './roi';
import { callAction, DeviceInfo, useStoreSelect } from './store';
import { StreamFrame, subscribeStream, StreamSubscription } from './stream';
import { Button, Checkbox, Dialog, DialogBody, Icon, Input, Segmented, Select, Slider, StatusBadge, useCloseOnOutside } from './ui';

type Region = { x: number; y: number; w: number; h: number };
/** A built-in image, or the name of a view an analysis of another device offers (the camera's state `views`). */
type View = 'raw' | 'average' | 'differential' | 'referenced' | 'reference' | (string & {});
/** A view or an overlay that another device's analysis offers on this camera (the camera's state `views`, `overlays`). */
type Offered = { name: string; title: string; device: string; unit?: string };
const NONE: string[] = [];
type Feature = { name: string; type: string; access: string; value: unknown; min?: number | null; max?: number | null; increment?: number | null; unit?: string | null; category?: string | null; description?: string | null; choices?: string[] | null };
/** The images the column offers, with what each one is. */
const VIEWS: { value: View; label: string; title: string }[] = [
	{ value: 'raw', label: 'Raw', title: 'The newest frame as the camera delivered it' },
	{ value: 'average', label: 'Average', title: 'The mean of the newest frames' },
	{ value: 'differential', label: 'Difference', title: 'The newest frames minus the ones before: what changes' },
	{ value: 'referenced', label: 'Contrast', title: 'The difference divided by the reference image' },
];
/** Numbers in the levels and the readout: four significant digits, a point as the decimal mark, whatever the browser's language. */
const short = (v: number) => (Number.isFinite(v) ? String(Number(v.toPrecision(4))) : '–');

/** The picture of a camera: raw or processed (average, difference, contrast against a reference), zoomed by the wheel and moved by dragging (the server sends only the region
 *  and the resolution that is shown). The column on the left has what is set on the camera and what the image is; the bar below the picture has the levels on the histogram. */
export function CameraWidget({ id, instanceId, info, pinned = [], props = {}, columnDefault }: { id: string; /** whether the column starts folded (the window of a camera: the picture first) */ columnDefault?: boolean; /** the widget in the view (for pinning) */ instanceId?: string; info: DeviceInfo; /** features shown in the column */ pinned?: string[]; props?: Record<string, unknown> }) {
	const serverRecording = useStoreSelect((s) => s.recording.active === true); // the record switch refuses a change while one runs
	const saveProps = useContext(OwnPropsContext);
	// pinning needs a place to keep the list: the widget's own settings in a view
	const pinning = saveProps && instanceId ? (next: string[]) => saveProps(instanceId, { ...props, pinned: next }) : null;
	// the column and the levels bar fold away together (a camera that is only watched: the picture takes the whole widget), kept in the view
	const inWindow = useInWindow();
	const [columnShut, setColumnShut] = useOwnProp(instanceId, props, 'column_collapsed', columnDefault ?? inWindow);
	const levelsShut = columnShut;
	const state = (info.state ?? {}) as Record<string, any>;
	const processing = (state.processing ?? {}) as { mode?: string; frames?: number; normalize_power?: boolean; skipped?: number };
	// the buffer: the fullest it was since the last update (a burst between two updates is not missed), and who holds its frames
	const bufferLevel = Math.max(Number(state.buffer_usage ?? 0), Number(state.buffer_peak ?? 0));
	const lostByCamera = Number(state.frames_lost_by_camera ?? 0);
	const droppedFull = Number(state.frames_dropped ?? 0) - lostByCamera;
	const stages = (Array.isArray(state.pipeline) ? state.pipeline : []) as { name: string; peak: number; limit: number; skipped: number }[];
	const bufferTitle = ["How full the camera's buffer was at most since the last update", ...stages.map((s) => `${s.name}: up to ${Math.round(s.peak * s.limit)} of its ${s.limit} frames${s.skipped ? `, ${s.skipped} skipped` : ''}`)].join('\n');
	const ready = info.status === 'ready' || info.status === 'degraded';
	const running = state.is_running === true;
	// what analyses of other devices offer on this camera: views (pictures of their own) and overlays (shapes over the picture); the overlays a person
	// switched off are kept in the view (by name, so that an overlay that appears later is shown)
	const offeredViews = (Array.isArray(state.views) ? state.views : []) as Offered[];
	const offeredOverlays = (Array.isArray(state.overlays) ? state.overlays : []) as Offered[];
	const [hiddenOverlays, setHiddenOverlays] = useOwnProp<string[]>(instanceId, props, 'hidden_overlays', NONE);
	const shownOverlays = offeredOverlays.map((o) => o.name).filter((n) => !hiddenOverlays.includes(n));
	const sensor = { w: Number(state.roi?.width ?? state.sensor_width ?? 0), h: Number(state.roi?.height ?? state.sensor_height ?? 0) };
	const box = useRef<HTMLDivElement>(null);
	const canvas = useRef<HTMLCanvasElement>(null);
	const shapes = useRef<HTMLCanvasElement>(null);
	const histogram = useRef<HTMLCanvasElement>(null);
	const axis = useRef<{ from: number; to: number } | null>(null);
	const readout = useRef<HTMLSpanElement>(null);
	const levelText = useRef<HTMLSpanElement>(null);
	const shown = useRef<HTMLSpanElement>(null);
	const stream = useRef<StreamSubscription | null>(null);
	const last = useRef<StreamFrame | null>(null);
	const count = useRef({ n: 0, at: performance.now() });
	const [view, setView] = useState<View>('raw');
	const [region, setRegion] = useState<Region | null>(null);
	// levels set by hand, per view: a raw image (0 to 4095) and a difference (around 0) have nothing in common; a view without its own levels has automatic ones
	const [manual, setManual] = useState<Partial<Record<View, [number, number]>>>({});
	const auto = !manual[view];
	const levels = manual[view] ?? [0, 4095];
	const setLevels = (next: [number, number]) => setManual((m) => ({ ...m, [view]: next }));
	const setAuto = (on: boolean) => setManual((m) => {
		const { [view]: _, ...rest } = m;
		return on ? rest : { ...m, [view]: current() };
	});
	const [marked, setMarked] = useState(true);
	const [size, setSize] = useState({ w: 640, h: 480 });
	const [error, setError] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);
	const [features, setFeatures] = useState(false);
	const [panel, setPanel] = useState(false);
	// choosing the camera's ROI: a rectangle dragged on the picture (in pixels of the image the camera delivers now), applied with a button
	const [roiMode, setRoiMode] = useState(false);
	const [roiRect, setRoiRect] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null);
	const roiDragging = useRef(false);
	const call = (action: string, ...args: unknown[]) => callAction(id, action, args).then(() => setError(null), (e: Error) => setError(e.message));
	const frameRegion = region ?? { x: 0, y: 0, w: sensor.w, h: sensor.h };
	const processed = view === 'average' || view === 'differential' || view === 'referenced';

	const params = () => ({
		view,
		...(region ? { region: { x: region.x, y: region.y, width: region.w, height: region.h } } : {}),
		max_width: size.w, max_height: size.h,
		...(auto ? {} : { levels }),
		mark_saturated: marked && view === 'raw',
		...(shownOverlays.length ? { overlays: shownOverlays } : {}),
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
			if (last.current) paint(last.current);
		});
		observer.observe(element);
		return () => observer.disconnect();
	}, []);

	useEffect(() => {
		if (!ready) return;
		stream.current = subscribeStream(id, 'image', paramsRef.current(), (frame) => {
			last.current = frame;
			paint(frame);
			axis.current = drawHistogram(histogram.current, frame);
			if (levelText.current) levelText.current.textContent = `${short(Number(frame.meta.low))} – ${short(Number(frame.meta.high))}`;
			count.current.n++;
			const now = performance.now();
			if (now - count.current.at > 1000) {
				if (shown.current) shown.current.textContent = `${Math.round((count.current.n * 1000) / (now - count.current.at))}`;
				count.current = { n: 0, at: now };
			}
		});
		return () => stream.current?.close();
	}, [id, ready]);
	const overlayKey = shownOverlays.join(',');
	useEffect(() => { stream.current?.update(params()); }, [view, region, manual, marked, size, overlayKey]); // eslint-disable-line react-hooks/exhaustive-deps
	// a view whose device went away: back to the raw picture
	const viewKey = offeredViews.map((v) => v.name).join(',');
	useEffect(() => {
		if (!VIEWS.some((v) => v.value === view) && view !== 'reference' && !offeredViews.some((v) => v.name === view)) setView('raw');
	}, [viewKey]); // eslint-disable-line react-hooks/exhaustive-deps

	// a changed readout region of the camera changes the image's coordinates: show everything again
	useEffect(() => setRegion(null), [state.roi?.width, state.roi?.height]);

	function paint(frame: StreamFrame) {
		draw(canvas.current, box.current, frame);
		drawShapes(shapes.current, canvas.current, frame);
	}

	/** Switches the image; a processed one switches the processing stage to it (a contrast first takes a reference if there is none). */
	async function choose(next: View) {
		setView(next);
		if (!VIEWS.some((v) => v.value === next) || next === 'raw' || processing.mode === next) return;
		setBusy(true);
		try {
			if (next === 'referenced' && !state.has_reference) await callAction(id, 'take_reference', [100]);
			await callAction(id, 'set_processing', [next, processing.frames ?? 20, processing.normalize_power ?? false]);
			setError(null);
		} catch (e) {
			setError(e instanceof Error ? e.message : String(e));
		} finally {
			setBusy(false);
		}
	}
	const mode = processing.mode && processing.mode !== 'none' ? processing.mode : view;

	function pixelAt(event: { clientX: number; clientY: number }) {
		const el = canvas.current, frame = last.current;
		if (!el || !frame) return null;
		const rect = el.getBoundingClientRect();
		const fx = (event.clientX - rect.left) / rect.width, fy = (event.clientY - rect.top) / rect.height;
		const m = frame.meta, r = regionOf(m);
		const ix = Math.floor(fx * m.width), iy = Math.floor(fy * m.height);
		if (ix < 0 || iy < 0 || ix >= m.width || iy >= m.height) return null;
		const grey = frame.bytes[iy * m.width + ix] ?? 0;
		const low = Number(m.low ?? 0), high = Number(m.high ?? 255);
		return { x: Math.floor(r[0]! + (ix + 0.5) * (m.binning ?? 1)), y: Math.floor(r[1]! + (iy + 0.5) * (m.binning ?? 1)), value: low + (grey / 255) * (high - low), fx, fy };
	}

	/** A point of the image under the pointer, kept inside the picture (for the ROI rectangle). */
	function imagePoint(event: { clientX: number; clientY: number }) {
		const el = canvas.current, frame = last.current;
		if (!el || !frame) return null;
		const rect = el.getBoundingClientRect(), m = frame.meta, r = regionOf(m);
		const fx = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width)), fy = Math.min(1, Math.max(0, (event.clientY - rect.top) / rect.height));
		return { x: r[0]! + fx * r[2]!, y: r[1]! + fy * r[3]! };
	}
	/** Where a rectangle of image pixels is on the screen, relative to the picture's box. */
	function onScreen(rr: { x0: number; y0: number; x1: number; y1: number }) {
		const el = canvas.current, room = box.current, frame = last.current;
		if (!el || !room || !frame) return null;
		const rect = el.getBoundingClientRect(), outer = room.getBoundingClientRect(), m = frame.meta, r = regionOf(m);
		const sx = rect.width / r[2]!, sy = rect.height / r[3]!;
		const x = Math.min(rr.x0, rr.x1), y = Math.min(rr.y0, rr.y1);
		return { left: rect.left - outer.left + (x - r[0]!) * sx, top: rect.top - outer.top + (y - r[1]!) * sy, width: Math.abs(rr.x1 - rr.x0) * sx, height: Math.abs(rr.y1 - rr.y0) * sy };
	}
	// the rectangle in sensor pixels, snapped to the camera's steps (what set_roi will set), and back in pixels of the image for drawing it
	const roiOf = (rr: { x0: number; y0: number; x1: number; y1: number }) => {
		const base = { x: Number(state.roi?.x ?? 0), y: Number(state.roi?.y ?? 0) };
		const x = Math.min(rr.x0, rr.x1), y = Math.min(rr.y0, rr.y1);
		const r = snapRoi(base.x + x, base.y + y, Math.abs(rr.x1 - rr.x0), Math.abs(rr.y1 - rr.y0), Number(state.sensor_width), Number(state.sensor_height), state.roi_limits as RoiLimits | undefined);
		return { x: r.x, y: r.y, w: r.width, h: r.height, drawn: { x0: r.x - base.x, y0: r.y - base.y, x1: r.x - base.x + r.width, y1: r.y - base.y + r.height } };
	};
	const applyRoi = (x: number, y: number, w: number, h: number) => {
		setBusy(true);
		void call('set_roi', x, y, w, h).finally(() => { setBusy(false); setRegion(null); setRoiMode(false); setRoiRect(null); });
	};
	const recording = state.is_recording === true;
	const fullSensor = !state.roi || (state.roi.width === state.sensor_width && state.roi.height === state.sensor_height);

	/** The region of the sensor around a point at a scale (sensor pixels per screen pixel), in the shape of the widget's area, so that a zoomed picture fills it;
	 *  null when it would hold the whole sensor. (Only what is sent to this widget: the camera's ROI stays as it is.) */
	function regionAt(scale: number, cx: number, cy: number, fx = 0.5, fy = 0.5): Region | null {
		const w = Math.min(sensor.w, Math.max(16, Math.round(scale * size.w))), h = Math.min(sensor.h, Math.max(16, Math.round(scale * size.h)));
		if (w >= sensor.w && h >= sensor.h) return null;
		return { x: Math.round(Math.min(sensor.w - w, Math.max(0, cx - fx * w))), y: Math.round(Math.min(sensor.h - h, Math.max(0, cy - fy * h))), w, h };
	}
	const scaleOf = (r: Region) => Math.max(r.w / size.w, r.h / size.h);

	function wheel(event: React.WheelEvent) {
		const p = pixelAt(event);
		if (!p || !sensor.w) return;
		const factor = event.deltaY < 0 ? 0.8 : 1.25;
		setRegion(regionAt(scaleOf(frameRegion) * factor, p.x, p.y, p.fx, p.fy));
	}
	// the widget changes its size: a zoomed region takes the new shape, at the same scale, around the same centre
	useEffect(() => {
		setRegion((r) => (r ? regionAt(Math.max(r.w / size.w, r.h / size.h), r.x + r.w / 2, r.y + r.h / 2) : r));
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [size.w, size.h]);

	const drag = useRef<{ x: number; y: number; region: Region } | null>(null);
	function move(event: React.PointerEvent) {
		const p = pixelAt(event);
		if (readout.current) {
			readout.current.textContent = p ? `${p.x}, ${p.y}   ${short(p.value)}` : '';
			readout.current.hidden = !p;
		}
		const d = drag.current, el = canvas.current;
		if (!d || !el || !region) return;
		const rect = el.getBoundingClientRect();
		const dx = ((event.clientX - d.x) / rect.width) * d.region.w, dy = ((event.clientY - d.y) / rect.height) * d.region.h;
		setRegion({ ...d.region, x: Math.round(Math.min(sensor.w - d.region.w, Math.max(0, d.region.x - dx))), y: Math.round(Math.min(sensor.h - d.region.h, Math.max(0, d.region.y - dy))) });
	}

	// choosing the levels on the histogram: the nearer of the two marks follows the pointer; a double click goes back to automatic levels
	const histDrag = useRef<0 | 1 | null>(null);
	const lineValue = (event: { clientX: number }) => {
		const el = histogram.current, a = axis.current;
		if (!el || !a) return null;
		const rect = el.getBoundingClientRect();
		return a.from + Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width)) * (a.to - a.from);
	};
	const current = (): [number, number] => (auto && last.current ? [Number(last.current.meta.low ?? levels[0]), Number(last.current.meta.high ?? levels[1])] : levels);
	// the mark nearest on the screen, where it is drawn (a level outside the axis is drawn at its end)
	const nearest = (event: { clientX: number }): 0 | 1 => {
		const v = lineValue(event) ?? 0, a = axis.current, [low, high] = current();
		const clamp = (x: number) => (a ? Math.min(a.to, Math.max(a.from, x)) : x);
		const dl = Math.abs(v - clamp(low)), dh = Math.abs(v - clamp(high));
		return dl < dh ? 0 : dh < dl ? 1 : v >= clamp(high) ? 1 : 0;
	};
	const setLevel = (which: 0 | 1, event: { clientX: number }) => {
		const v = lineValue(event);
		if (v === null) return;
		const [low, high] = current();
		const next: [number, number] = which === 0 ? [Math.min(v, high - 1e-9), high] : [low, Math.max(v, low + 1e-9)];
		setLevels([Number(next[0].toPrecision(6)), Number(next[1].toPrecision(6))]);
	};

	const zoom = region && sensor.w ? Math.round((Math.max(sensor.w / size.w, sensor.h / size.h) / scaleOf(region)) * 10) / 10 : 1;
	const segment: View = view === 'reference' ? 'referenced' : view;
	const processedSegment = VIEWS.some((v) => v.value === segment) && segment !== 'raw';
	return (
		<section data-testid={`camera-${id}`} className="flex h-full min-h-0 gap-1.5 bg-ground p-1.5">
			{/* the column: the camera itself (run, exposure, frame rate, sensor) */}
			{columnShut ? (
				<div data-testid="camera-column-collapsed" className="flex w-10 flex-none flex-col gap-2">
					<StartStop narrow recording={serverRecording} state={state} ready={ready} call={call} testId="camera-start" recordTestId="camera-record-data" />
					<button type="button" data-testid="camera-column-toggle" aria-expanded={false} aria-label="Show the camera settings, the views and the histogram" title="Show the camera settings, the views and the histogram"
						className="flex h-10 w-full flex-none items-center justify-center rounded-lg bg-raised text-muted transition-colors hover:bg-hover hover:text-ink"
						onClick={() => setColumnShut(false)}>
						<Icon name="sidebar" size={18} />
					</button>
				</div>
			) : (
			<div data-testid="camera-column" className="flex w-40 flex-none flex-col gap-2 overflow-y-auto">
				<StartStop recording={serverRecording} state={state} ready={ready} call={call} testId="camera-start" recordTestId="camera-record-data" />
				<Setting testId="camera-exposure" label="Exposure" unit="ms" value={state.exposure} disabled={!ready}
					range={Number(state.exposure_max) > Number(state.exposure_min) ? [Math.max(1e-6, Number(state.exposure_min)), Number(state.exposure_max)] : undefined}
					onCommit={(v) => call('set_exposure', v)} />
				<FrameRate state={state} running={running} ready={ready} call={call} />
				<div data-testid="camera-sensor" className="flex flex-none flex-col gap-1.5 rounded-lg bg-raised px-3 py-2">
					<span className="text-xs text-muted">Sensor</span>
					<span className="-mt-1 whitespace-nowrap text-base font-medium tabular-nums text-ink">{state.sensor_width ? `${state.sensor_width} × ${state.sensor_height}` : '–'}{state.bit_depth ? <span className="ml-1.5 text-xs font-normal text-faint">{state.bit_depth} bit</span> : null}</span>
					{!fullSensor && <span data-testid="camera-roi" className="-mt-1 whitespace-nowrap text-xs tabular-nums text-muted" title={`The camera reads ${state.roi.width} × ${state.roi.height} pixels from ${state.roi.x}, ${state.roi.y}`}>ROI {state.roi.width} × {state.roi.height}<span className="text-faint"> at {state.roi.x},{state.roi.y}</span></span>}
					<span className="flex gap-1">
						<button type="button" data-testid="camera-roi-draw" aria-pressed={roiMode} disabled={!ready || recording || busy} title={recording ? 'Not while recording: all frames of a recording have the same size' : 'Drag a rectangle on the picture: the camera reads only that part (faster, smaller files)'}
							className={`h-7 flex-1 rounded-md text-xs font-medium transition-colors disabled:opacity-40 ${roiMode ? 'bg-accent/15 text-accent' : 'bg-panel text-muted hover:text-ink dark:bg-hover/60'}`}
							onClick={() => { setRoiMode(!roiMode); setRoiRect(null); }}>Draw ROI</button>
						{!fullSensor && (
							<button type="button" data-testid="camera-roi-full" disabled={!ready || recording || busy} title={recording ? 'Not while recording' : 'Read the whole sensor again'}
								className="h-7 flex-1 rounded-md bg-panel text-xs font-medium text-muted transition-colors hover:text-ink disabled:opacity-40 dark:bg-hover/60"
								onClick={() => applyRoi(0, 0, Number(state.sensor_width), Number(state.sensor_height))}>Full sensor</button>
						)}
					</span>
				</div>
				{pinned.length > 0 && <PinnedFeatures id={id} names={pinned} ready={ready} unpin={pinning ? (name) => pinning(pinned.filter((p) => p !== name)) : null} />}
				<span className="flex-1" />
				<Button variant="ghost" data-testid="camera-features" icon="settings" className="w-full flex-none justify-start" disabled={!ready} onClick={() => setFeatures(true)}>All features…</Button>
			</div>
			)}

			<div className="flex min-h-0 min-w-0 flex-1 flex-col gap-1.5">
				{/* what the picture shows (as the oscilloscope's Time trace | FFT), and the status at the right end; folded away with the column */}
				{!columnShut && (
				<div className="flex min-h-10 flex-none flex-wrap items-center gap-x-3 gap-y-1 pr-8">{/* (room for the widget's settings button in the corner) */}
					{/* on the picture's side of the column, never on the outer edge, where the dashboard's gutter is */}
					<button type="button" data-testid="camera-column-toggle" aria-expanded={true} aria-label="Fold the camera settings away"
						title="Fold the settings, the views and the histogram away: the picture takes the widget (Start/Stop and the switch for recordings stay)"
						className="-mr-1.5 flex size-10 flex-none items-center justify-center rounded-lg text-muted transition-colors hover:bg-hover hover:text-ink"
						onClick={() => setColumnShut(true)}>
						<Icon name="sidebar" size={18} />
					</button>
					<span className="relative inline-flex items-center">
						<Segmented tall label="Image" disabled={!ready || busy} value={segment} onChange={(v) => { if (v !== segment) setPanel(false); void choose(v); }}
							options={[...VIEWS, ...offeredViews.map((v) => ({ value: v.name, label: v.title, title: `${v.title}: a view of ${v.device} on this camera's frames${v.unit ? ` (${v.unit})` : ''}` }))].map((v) => ({
								value: v.value, label: v.label, title: v.title, testId: `camera-view-${v.value}`,
								// the arrow to the settings of a processed image belongs to its button, as "FFT ▾" of the oscilloscope
								addon: VIEWS.some((b) => b.value === v.value) && v.value !== 'raw' && segment === v.value && (
									<button type="button" data-testid="camera-processing-settings" aria-label={`${v.label} settings`} title={`${v.label} settings`} aria-expanded={panel} disabled={!ready}
										className={`flex h-9 w-7 items-center justify-center rounded-r border-l border-line text-muted hover:text-ink disabled:opacity-40 ${panel ? 'text-ink' : ''}`}
										onClick={() => setPanel(!panel)}>
										<Icon name="chevron-down" size={14} />
									</button>
								),
							}))} />
						{panel && processedSegment && (
							<ProcessingSettings title={VIEWS.find((v) => v.value === segment)?.label ?? segment} segment={segment} processing={processing} mode={mode} running={running} busy={busy}
								hasReference={state.has_reference === true} showingReference={view === 'reference'} call={call}
								takeReference={() => { setBusy(true); void call('take_reference', 100).finally(() => setBusy(false)); }}
								showReference={(show) => setView(show ? 'reference' : 'referenced')} onClose={() => setPanel(false)} />
						)}
					</span>
					{offeredOverlays.length > 0 && (
						<span data-testid="camera-overlays" className="flex items-center gap-1">
							{offeredOverlays.map((o) => {
								const on = !hiddenOverlays.includes(o.name);
								return (
									<button key={o.name} type="button" data-testid={`camera-overlay-${o.name}`} aria-pressed={on}
										title={`${on ? 'Hide' : 'Show'} what ${o.device} draws over the picture`}
										className={`flex h-9 items-center gap-1.5 rounded-lg px-2.5 text-xs font-medium transition-colors ${on ? 'bg-accent/15 text-accent' : 'bg-raised text-muted hover:bg-hover hover:text-ink'}`}
										onClick={() => setHiddenOverlays(on ? [...hiddenOverlays, o.name] : hiddenOverlays.filter((n) => n !== o.name))}>
										<Icon name="layers" size={14} />{o.title}
									</button>
								);
							})}
						</span>
					)}
					<StatusBadge status={info.status} hidden={ready} />
					<span className="flex-1" />
					<span className="flex flex-wrap items-center gap-x-3 text-xs tabular-nums text-muted">
						{running && (
							<>
								<span title="Frames per second from the camera, and drawn here"><span className="text-ink">{short(Number(state.frame_rate ?? 0))}</span> fps · <span ref={shown}>0</span> shown</span>
								{droppedFull > 0 && <span className="text-warn" title={`Frames lost because the camera's buffer was full: something held its frames too long${stages.length ? ` (${stages.map((s) => s.name).join(', ')})` : ''}`}>{droppedFull} dropped</span>}
								{lostByCamera > 0 && <span className="text-warn" title="Frames the camera lost before they reached the server (its own frame counter jumped): the camera, its cable or network, or its driver's buffers could not keep up">{lostByCamera} lost by camera</span>}
								{bufferLevel > 0.5 && <span className={bufferLevel > 0.8 ? 'text-warn' : ''} title={bufferTitle}>buffer {Math.round(bufferLevel * 100)} %</span>}
							</>
						)}
						{(processing.skipped ?? 0) > 0 && processedSegment && <span className="text-warn" title="The processing could not keep up with the frames">processing skips {Math.round((processing.skipped ?? 0) * 1000) / 10} %</span>}
						{state.is_recording === true && (
							<span className="inline-flex items-center gap-1 text-bad"><Icon name="record" size={10} />{state.recording_frames} frames · {state.recording_rate} MB/s{state.recording_dropped > 0 ? ` · ${state.recording_dropped} lost!` : ''}</span>
						)}
						{region && <Button variant="ghost" className="!h-7 !px-2 text-xs" title="Show the whole picture (or double click it)" onClick={() => setRegion(null)}>{zoom}× · Reset zoom</Button>}
					</span>
				</div>
				)}

				<div ref={box} className="relative min-h-0 flex-1 overflow-hidden rounded-lg bg-black">
					<canvas
						ref={canvas}
						data-testid="camera-canvas"
						className={`absolute inset-0 m-auto ${roiMode ? 'cursor-crosshair' : region ? 'cursor-grab active:cursor-grabbing' : 'cursor-crosshair'}`}
						style={{ imageRendering: 'pixelated' }}
						onWheel={wheel}
						onPointerDown={(e) => {
							(e.target as HTMLElement).setPointerCapture(e.pointerId);
							if (roiMode) { const p = imagePoint(e); if (p) { roiDragging.current = true; setRoiRect({ x0: p.x, y0: p.y, x1: p.x, y1: p.y }); } return; }
							drag.current = { x: e.clientX, y: e.clientY, region: frameRegion };
						}}
						onPointerUp={() => { drag.current = null; roiDragging.current = false; }}
						onPointerMove={(e) => {
							if (roiMode && roiDragging.current) { const p = imagePoint(e); if (p) setRoiRect((r) => r && { ...r, x1: p.x, y1: p.y }); }
							move(e);
						}}
						onPointerLeave={() => { if (readout.current) readout.current.hidden = true; }}
						onDoubleClick={() => setRegion(null)}
					/>
					{/* the overlays of other devices' analyses: over the picture, at the screen's resolution, so that thin lines stay thin when zoomed */}
					<canvas ref={shapes} data-testid="camera-overlay-canvas" className="pointer-events-none absolute inset-0 m-auto" />
					{roiMode && (() => {
						const chosen = roiRect && roiOf(roiRect), at = chosen && onScreen(chosen.drawn), usable = !!roiRect && Math.abs(roiRect.x1 - roiRect.x0) >= 4 && Math.abs(roiRect.y1 - roiRect.y0) >= 4;
						return (
							<>
								{at && (
									<div data-testid="camera-roi-rect" className="pointer-events-none absolute border-2 border-accent bg-accent/10" style={at}>
										{usable && <span className="absolute left-0 top-full mt-1 whitespace-nowrap rounded bg-black/70 px-1.5 py-0.5 text-xs tabular-nums text-white">{chosen.w} × {chosen.h} at {chosen.x}, {chosen.y}</span>}
									</div>
								)}
								<div className="absolute inset-x-0 top-2 flex justify-center">
									<span className="flex items-center gap-2 rounded-full bg-black/70 py-1 pl-3 pr-1 text-xs text-white shadow">
										{usable ? 'The camera will read only this rectangle' : 'Drag a rectangle: the camera will read only that part of the sensor'}
										<button type="button" data-testid="camera-roi-apply" disabled={!usable || busy} className="rounded-full bg-accent px-2.5 py-0.5 font-medium text-white disabled:opacity-40" onClick={() => chosen && applyRoi(chosen.x, chosen.y, chosen.w, chosen.h)}>Apply</button>
										<button type="button" data-testid="camera-roi-cancel" className="rounded-full bg-white/15 px-2.5 py-0.5 hover:bg-white/25" onClick={() => { setRoiMode(false); setRoiRect(null); }}>Cancel</button>
									</span>
								</div>
							</>
						);
					})()}
					<span ref={readout} data-testid="camera-readout" hidden className="pointer-events-none absolute left-2 top-2 whitespace-pre rounded bg-black/60 px-1.5 py-0.5 text-xs tabular-nums text-white" />
					{view === 'reference' && (
						<span className="absolute left-2 bottom-2 flex items-center gap-2 rounded-full bg-black/60 py-0.5 pl-3 pr-1 text-xs text-white">
							Reference image
							<button type="button" data-testid="camera-reference-back" className="rounded-full bg-white/15 px-2 py-0.5 hover:bg-white/25" onClick={() => setView('referenced')}>Back to contrast</button>
						</span>
					)}
					{ready && !running && (
						<span className="pointer-events-none absolute inset-x-0 bottom-3 flex justify-center">
							<span className="rounded-full border border-line bg-panel/80 px-3 py-1 text-sm text-muted shadow-sm">Stopped · press Start</span>
						</span>
					)}
					{!ready && <div className="absolute inset-0 grid place-items-center text-sm text-white/70">The camera is {info.status}</div>}
				</div>

				{/* the levels: on the histogram of the picture, with the grey ramp they give below it; folded, one line with the levels */}
				{!levelsShut && (
				<div className="flex h-12 flex-none items-center gap-2">
					<button type="button" data-testid="camera-auto-levels" aria-pressed={auto} title={auto ? 'The levels follow the picture. Drag a mark on the histogram to set them yourself' : 'Let the levels follow the picture again'}
						className={`h-full w-12 flex-none rounded-lg text-xs font-medium transition-colors ${auto ? 'bg-accent/15 text-accent' : 'bg-raised text-muted hover:bg-hover hover:text-ink'}`}
						onClick={() => setAuto(!auto)}>
						Auto
					</button>
					<canvas
						ref={histogram}
						data-testid="camera-histogram"
						className="h-full min-w-0 flex-1 cursor-ew-resize rounded-lg bg-raised text-faint"
						title="The values in the picture. Drag the dark or the light mark to set the levels; double click for automatic levels"
						onPointerDown={(e) => { histDrag.current = nearest(e); setLevel(histDrag.current, e); (e.target as HTMLElement).setPointerCapture(e.pointerId); }}
						onPointerMove={(e) => { if (histDrag.current !== null) setLevel(histDrag.current, e); }}
						onPointerUp={() => { histDrag.current = null; }}
						onDoubleClick={() => setAuto(true)}
					/>
					<span className="flex w-28 flex-none flex-col items-end gap-0.5 whitespace-nowrap text-xs tabular-nums">
						<span ref={levelText} data-testid="camera-levels" className="text-ink" title="Black and white" />
						{view === 'raw' && (
							<label className="flex items-center gap-1 text-faint" title="Pixels at the largest value the camera can give are shown in red">
								<Checkbox checked={marked} onChange={setMarked} />
								<span className={marked ? 'text-bad' : ''}>saturated</span>
							</label>
						)}
					</span>
				</div>
				)}
				{error && <p role="alert" className="flex-none text-sm text-bad">{error}</p>}
			</div>
			{features && <FeaturesDialog id={id} pinned={pinned} onPin={pinning ? (name) => pinning(pinned.includes(name) ? pinned.filter((p) => p !== name) : [...pinned, name]) : null} onClose={() => setFeatures(false)} />}
		</section>
	);
}

const FRAMES = [1, 2, 3, 5, 10, 20, 30, 50, 100, 200, 300, 500, 1000];

/** The settings of the processed image under the arrow next to its button: a panel as the oscilloscope's FFT settings. */
function ProcessingSettings({ title, segment, processing, mode, running, busy, hasReference, showingReference, call, takeReference, showReference, onClose }: {
	title: string; segment: View; processing: { frames?: number; normalize_power?: boolean }; mode: string; running: boolean; busy: boolean; hasReference: boolean; showingReference: boolean;
	call: (action: string, ...args: unknown[]) => Promise<unknown>; takeReference: () => void; showReference: (show: boolean) => void; onClose: () => void;
}) {
	const panel = useRef<HTMLDivElement>(null);
	useCloseOnOutside(panel, '[data-testid="camera-processing-settings"]', onClose);
	const frames = processing.frames ?? 20, normalize = processing.normalize_power ?? false;
	return (
		<div ref={panel} role="dialog" aria-label={`${title} settings`} data-testid="camera-processing" className="absolute left-0 top-full z-30 mt-1 flex w-80 flex-col gap-4 rounded-lg border border-line bg-panel p-3 shadow-lg">
			<div className="text-sm font-semibold">{title} settings</div>
			<Slider showLabel label={segment === 'average' ? 'Frames' : 'Frames per half'} testId="camera-frames" values={FRAMES} value={frames} format={String} marks={[1, 10, 100, 1000]}
				onCommit={(n) => call('set_processing', mode, n, normalize)} />
			{segment !== 'average' && <p className="-mt-2 text-xs text-faint">The sum of the newest {frames} frames minus the sum of the {frames} before{segment === 'referenced' ? ', divided by the reference' : ''}.</p>}
			<label className="flex items-start gap-2 text-sm">
				<Checkbox testId="camera-normalize" className="mt-0.5" checked={normalize} onChange={(v) => void call('set_processing', mode, frames, v)} />
				<span>Normalise power<span className="block text-xs text-faint">Scales every frame to the brightness of the first, so that a flickering light source does not show as a change</span></span>
			</label>
			{segment === 'referenced' && (
				<div className="flex flex-col gap-2 border-t border-line pt-3 text-sm">
					Reference image
					<div className="flex gap-2">
						<Button data-testid="camera-take-reference" className="flex-1" disabled={!running || busy} title="The median of the next 100 frames" onClick={takeReference}>{busy ? 'Taking…' : 'Take a new one'}</Button>
						<Button data-testid="camera-show-reference" aria-pressed={showingReference} disabled={!hasReference} onClick={() => showReference(!showingReference)}>{showingReference ? 'Hide' : 'Show'}</Button>
					</div>
				</div>
			)}
		</div>
	);
}

/** The features pinned to the column, each as a tile that fits its type; read once a second while the page is visible (features are not in the state). */
function PinnedFeatures({ id, names, ready, unpin }: { id: string; names: string[]; ready: boolean; unpin: ((name: string) => void) | null }) {
	const [values, setValues] = useState<Record<string, Feature | string>>({});
	// what the camera said to a change it refused: stays until the next change of that feature (the next read would replace it)
	const [errors, setErrors] = useState<Record<string, string>>({});
	const key = names.join('\n');
	// counts changes (their start and their end): a read that was on its way while a value was set may bring the old value and is dropped
	const changes = useRef(0);
	const read = (name: string) => {
		const at = changes.current;
		return callAction(id, 'get_feature', [name]).then(
			(f) => { if (changes.current === at) setValues((v) => ({ ...v, [name]: f as Feature })); },
			(e: Error) => { if (changes.current === at) setValues((v) => ({ ...v, [name]: /has no feature|not (found|known)|unknown feature/i.test(e.message) ? 'not on this camera' : e.message })); },
		);
	};
	useEffect(() => {
		if (!ready) return;
		const all = () => { if (!document.hidden) for (const n of names) void read(n); };
		all();
		const timer = setInterval(all, 1000);
		return () => clearInterval(timer);
	}, [id, key, ready]); // eslint-disable-line react-hooks/exhaustive-deps
	// the new value is shown at once (no flash of the old one), then what the camera made of it; a refusal reads the old one back
	const set = (name: string, value: unknown) => {
		changes.current++;
		setValues((v) => { const f = v[name]; return typeof f === 'object' && f.type !== 'command' ? { ...v, [name]: { ...f, value } } : v; });
		return callAction(id, 'set_feature', [name, value]).finally(() => changes.current++).then(
			(f) => { setErrors(({ [name]: _, ...rest }) => rest); setValues((v) => ({ ...v, [name]: f as Feature })); for (const n of names) if (n !== name) void read(n); }, // others may change with it
			(e: Error) => { setErrors((x) => ({ ...x, [name]: e.message.replace(/^\w+(Error|Exception): /, '') })); return read(name); },
		);
	};
	return <>{names.map((name) => <FeatureTile key={name} name={name} feature={values[name]} error={errors[name]} ready={ready} onSet={(v) => set(name, v)} unpin={unpin && (() => unpin(name))} />)}</>;
}

function FeatureTile(p: Parameters<typeof FeatureBody>[0]) {
	return (
		<div className="flex flex-none flex-col gap-0.5">
			<FeatureBody {...p} />
			{p.error && <span role="alert" className="px-1 text-xs text-bad">{p.error}</span>}
		</div>
	);
}

/** One pinned feature: a number as the exposure (typed, with a slider when it has limits), a choice as a list or buttons, a switch, a command, or a reading. */
function FeatureBody({ name, feature, ready, onSet, unpin }: { name: string; feature: Feature | string | undefined; error?: string; ready: boolean; onSet: (value: unknown) => unknown; unpin: (() => void) | null }) {
	const testId = `camera-feature-${name}`;
	const corner = unpin && (
		<button type="button" data-testid={`${testId}-unpin`} aria-label={`Unpin ${name}`} title="Take it out of the column"
			className="absolute right-1.5 top-1.5 flex size-5 items-center justify-center rounded text-faint opacity-0 transition-opacity hover:bg-hover hover:text-ink focus-visible:opacity-100 group-hover:opacity-100"
			onClick={unpin}>
			<Icon name="close" size={12} />
		</button>
	);
	const shell = (body: ReactNode, title?: string) => (
		<div data-testid={testId} className="group relative flex flex-none flex-col gap-1 rounded-lg bg-raised px-3 py-2" title={title}>
			<span className="truncate pr-4 text-xs text-muted">{name}</span>
			{corner}
			{body}
		</div>
	);
	if (feature === undefined) return shell(<span className="text-sm text-faint">…</span>);
	if (typeof feature === 'string') return shell(<span className="text-xs text-warn">{feature}</span>, feature);
	const f = feature, writable = ready && f.access.includes('w'), title = f.description ?? undefined;
	if (!f.access.includes('w') && f.type !== 'command') {
		const text = typeof f.value === 'number' ? short(f.value) : typeof f.value === 'boolean' ? (f.value ? 'on' : 'off') : String(f.value ?? '–');
		return shell(<span className="flex items-baseline gap-1.5 whitespace-nowrap"><span className={`truncate font-medium tabular-nums text-ink ${typeof f.value === 'number' ? 'text-xl' : 'text-sm'}`} title={text}>{text}</span>{f.unit && <span className="text-sm text-faint">{f.unit}</span>}</span>, title);
	}
	if (f.type === 'int' || f.type === 'float') {
		const lo = f.min ?? null, hi = f.max ?? null;
		const range: [number, number] | undefined = lo !== null && hi !== null && hi > lo ? [lo, hi] : undefined;
		const log = !!range && range[0] > 0 && range[1] / range[0] >= 100;
		const inc = f.type === 'int' ? Math.max(1, f.increment ?? 1) : null;
		const snap = inc ? (v: number) => { const base = lo ?? 0, x = base + Math.round((v - base) / inc) * inc; return range ? Math.min(range[1], Math.max(range[0], x)) : x; } : undefined;
		return <div data-testid={testId}><Setting testId={`${testId}-value`} label={name} unit={f.unit ?? undefined} value={f.value} range={range} log={log} snap={snap} disabled={!writable} onCommit={onSet} corner={corner} title={title} /></div>;
	}
	if (f.type === 'enum' && f.choices) {
		const value = String(f.value);
		return shell(f.choices.length <= 3 && f.choices.join('').length <= 18 ? (
			<span role="group" aria-label={name} className="flex rounded-md bg-ground/60 p-0.5">
				{f.choices.map((c) => (
					<button key={c} type="button" aria-pressed={value === c} disabled={!writable} onClick={() => onSet(c)}
						className={`h-7 min-w-0 flex-1 truncate rounded px-1.5 text-xs transition-colors disabled:opacity-40 ${value === c ? 'bg-panel text-ink shadow-sm dark:bg-hover' : 'text-muted hover:text-ink'}`}>{c}</button>
				))}
			</span>
		) : (
			<Select aria-label={name} disabled={!writable} value={value} onChange={(e) => onSet(e.target.value)} className="w-full">{f.choices.map((c) => <option key={c}>{c}</option>)}</Select>
		), title);
	}
	if (f.type === 'bool') {
		const on = f.value === true;
		return shell(
			<button type="button" role="switch" aria-checked={on} aria-label={name} disabled={!writable} onClick={() => onSet(!on)}
				className={`flex h-7 items-center gap-2 self-start rounded-md px-2.5 text-xs font-medium transition-colors disabled:opacity-40 ${on ? 'bg-accent/15 text-accent' : 'bg-panel text-muted hover:text-ink dark:bg-hover/60'}`}>
				<span className={`size-2 rounded-full ${on ? 'bg-accent' : 'bg-faint/50'}`} />{on ? 'On' : 'Off'}
			</button>, title);
	}
	if (f.type === 'command') return shell(<Button className="!h-7 w-full text-xs" disabled={!writable} onClick={() => onSet(true)}>Run</Button>, title);
	return shell(<StringValue value={String(f.value ?? '')} disabled={!writable} label={name} onSet={onSet} />, title);
}

function StringValue({ value, disabled, label, onSet }: { value: string; disabled: boolean; label: string; onSet: (v: string) => void }) {
	const [draft, setDraft] = useState<string | null>(null);
	const commit = () => { if (draft !== null && draft !== value) onSet(draft); setDraft(null); };
	return <Input aria-label={label} className="!h-7 w-full text-sm" disabled={disabled} value={draft ?? value} onChange={(e) => setDraft(e.target.value)} onBlur={commit} onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()} />;
}

/** The frame rate: what the camera is set to and what it delivers are two things. Fixed: the rate set is typed (it does not move while typing), the measured one
 *  is below it, amber when the camera does not reach the rate (an exposure longer than the period, a slow link). Free: the camera runs as fast as its exposure allows,
 *  and the measured rate is all there is to show. A camera that cannot set its rate shows the measured one. */
function FrameRate({ state, running, ready, call }: { state: Record<string, any>; running: boolean; ready: boolean; call: (action: string, ...args: unknown[]) => Promise<unknown> }) {
	const measured = Number(state.frame_rate ?? 0);
	const target = typeof state.frame_rate_target === 'number' ? state.frame_rate_target : null;
	const settable = state.can_set_frame_rate === true;
	const free = settable && target === 0;
	// the rate to go back to when Fixed is chosen again
	const lastFixed = useRef<number | null>(null);
	if (target) lastFixed.current = target;
	const measuredText = running ? `${short(measured)} Hz` : 'not acquiring';
	const short_of = !free && target && running && measured > 0 && measured < target * 0.95;
	const toggle = settable && state.can_run_free === true && (
		<span role="group" aria-label="Frame rate mode" className="flex rounded-md bg-ground/60 p-0.5">
			{([['free', 'Free', 'As fast as the exposure allows'], ['fixed', 'Fixed', 'At the rate typed below']] as const).map(([mode, text, title]) => {
				const active = (mode === 'free') === free;
				return (
					<button key={mode} type="button" data-testid={`camera-frame-rate-${mode}`} aria-pressed={active} title={title} disabled={!ready}
						className={`h-5 rounded px-1 text-[11px] transition-colors disabled:opacity-40 ${active ? 'bg-panel text-ink shadow-sm dark:bg-hover' : 'text-muted hover:text-ink'}`}
						onClick={() => { if (!active) void call('set_frame_rate', mode === 'free' ? 0 : lastFixed.current ?? (measured > 0 ? Number(measured.toPrecision(2)) : 30)); }}>
						{text}
					</button>
				);
			})}
		</span>
	);
	return (
		<div data-testid="camera-frame-rate-tile" className="flex flex-none flex-col rounded-lg bg-raised px-3 py-2">
			<span className="flex items-center justify-between gap-1 whitespace-nowrap text-xs text-muted">Frame rate{toggle}</span>
			{settable && !free && target !== null ? (
				<>
					<label className="flex items-baseline gap-0.5">
						<BigField testId="camera-frame-rate" label="Frame rate set, in hertz" value={target} disabled={!ready} onCommit={(v) => (v > 0 ? call('set_frame_rate', v) : undefined)} />
						<span className="flex-none text-sm text-faint">Hz</span>
					</label>
					<span data-testid="camera-frame-rate-measured" className={`text-xs tabular-nums ${short_of ? 'text-warn' : 'text-faint'}`}
						title={short_of ? 'The camera does not reach the rate set: is the exposure longer than one period?' : 'What the camera delivers'}>
						{running ? `measured ${measuredText}` : measuredText}
					</span>
				</>
			) : (
				<>
					<span className="flex items-baseline gap-1.5 whitespace-nowrap">
						<span data-testid="camera-frame-rate-measured" className="text-xl font-medium tabular-nums text-ink">{running ? short(measured) : '–'}</span>
						<span className="text-sm text-faint">Hz</span>
					</span>
					{free && <span className="text-xs text-faint" title="The camera runs as fast as its exposure and readout allow">free running</span>}
				</>
			)}
		</div>
	);
}

/** A setting of the camera as a tile: its name, the value large (typed), and for a range a slider on a log scale below. The slider sends when it is let go. */
function Setting({ label, unit, value, range, log = true, snap, onCommit, disabled, testId, corner, title }: {
	label: string; unit?: string; value: unknown; range?: [number, number]; /** the slider on a log scale (default) or a linear one */ log?: boolean; /** rounds a value of the slider (an integer's increment) */ snap?: (v: number) => number;
	/** may return a promise: the value set stays shown until it settles (the new state has arrived by then), so the old one does not flash */
	onCommit: (v: number) => unknown; disabled?: boolean; testId: string; /** shown in the upper right corner while the pointer is over the tile (unpin) */ corner?: ReactNode; title?: string;
}) {
	const [slide, setSlide] = useState<number | null>(null);
	const current = typeof value === 'number' ? value : null;
	const toPos = (v: number) => (!range ? 0 : log ? Math.log(v / range[0]) / Math.log(range[1] / range[0]) : (v - range[0]) / (range[1] - range[0]));
	const fromPos = (p: number) => {
		if (!range) return 0;
		const v = log ? range[0] * Math.pow(range[1] / range[0], p) : range[0] + p * (range[1] - range[0]);
		return snap ? snap(v) : Number(v.toPrecision(log ? 3 : 4));
	};
	const pos = slide ?? (current !== null ? Math.min(1, Math.max(0, toPos(current))) : 0);
	return (
		<div className="group relative flex flex-none flex-col rounded-lg bg-raised px-3 pb-1.5 pt-2" title={title}>
			<span className="truncate pr-4 text-xs text-muted">{label}</span>
			{corner}
			<label className="flex items-baseline gap-0.5">
				<BigField testId={testId} label={unit ? `${label} in ${unit}` : label} value={slide !== null ? fromPos(slide) : current} disabled={disabled} onCommit={(v) => onCommit(snap ? snap(v) : v)} />
				{unit && <span className="flex-none text-sm text-faint">{unit}</span>}
			</label>
			{range && (
				<Slider small label={`${label} (slider)`} testId={`${testId}-slider`} min={0} max={1000} step={1} value={Math.round(pos * 1000)} disabled={disabled}
					className="-mx-0.5 mt-0.5 w-[calc(100%+4px)]" onChange={(v) => setSlide(v / 1000)}
					onCommit={(v) => Promise.resolve(onCommit(fromPos(v / 1000))).finally(() => setSlide(null))}
					title={`${short(range[0])} to ${short(range[1])}${unit ? ` ${unit}` : ''}`} />
			)}
		</div>
	);
}

/** The value of a tile, typed in place: large, without a frame until it is hovered or focused. */
function BigField({ value, onCommit, label, testId, disabled }: { value: number | null; onCommit: (v: number) => unknown; label: string; testId: string; disabled?: boolean }) {
	const [draft, setDraft] = useState<string | null>(null);
	// a value sent and not yet answered: shown instead of the old one
	const [pending, setPending] = useState<number | null>(null);
	const commit = () => {
		if (draft === null) return;
		const v = parseFloat(draft.replace(',', '.'));
		setDraft(null);
		if (!Number.isFinite(v) || v === value) return;
		setPending(v);
		void Promise.resolve(onCommit(v)).finally(() => setPending(null));
	};
	const text = draft ?? (pending !== null ? short(pending) : value !== null ? short(value) : '–');
	return (
		<input data-testid={testId} aria-label={label} disabled={disabled} value={text} style={{ width: `calc(${Math.max(1, text.length)}ch + 0.6rem)` }}
			className="-ml-1 min-w-0 max-w-full rounded bg-transparent px-1 text-xl font-medium tabular-nums text-ink outline-none transition-colors hover:bg-hover focus:bg-field focus:ring-1 focus:ring-accent disabled:opacity-40"
			onChange={(e) => setDraft(e.target.value)} onFocus={(e) => e.target.select()} onBlur={commit}
			onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur(); if (e.key === 'Escape') { setDraft(null); e.currentTarget.blur(); } }} />
	);
}

/** A value of the camera that is only shown. */
const Reading = ({ label, value, unit, hint, small }: { label: string; value: string; unit?: string; hint?: string; small?: boolean }) => (
	<div className="flex flex-none flex-col rounded-lg bg-raised px-3 py-2" title={hint}>
		<span className="text-xs text-muted">{label}</span>
		<span className="flex items-baseline gap-1.5 whitespace-nowrap"><span className={`${small ? 'text-base' : 'text-xl'} font-medium tabular-nums text-ink`}>{value}</span>{unit && <span className="text-sm text-faint">{unit}</span>}</span>
		{hint && <span className="truncate text-xs text-faint">{hint}</span>}
	</div>
);


/** The distribution of the values (log height, so that a few bright pixels do not flatten it) over the fixed range of the camera, the grey ramp that the levels give,
 *  and the two marks (dark: black, light: white). Returns the values the axis spans. */
/** The part of the frame an image shows (its `region`, as the state's `roi`), as [x, y, width, height]. */
function regionOf(m: StreamFrame['meta']): [number, number, number, number] {
	const r = m.region as { x: number; y: number; width: number; height: number } | undefined;
	return r ? [r.x, r.y, r.width, r.height] : [0, 0, m.width, m.height];
}

function drawHistogram(el: HTMLCanvasElement | null, frame: StreamFrame): { from: number; to: number } | null {
	const bins = frame.meta.histogram as number[] | undefined;
	if (!el || !bins) return null;
	const ratio = window.devicePixelRatio || 1;
	const width = Math.max(1, Math.round(el.clientWidth * ratio)), height = Math.max(1, Math.round(el.clientHeight * ratio));
	if (el.width !== width || el.height !== height) { el.width = width; el.height = height; }
	const context = el.getContext('2d');
	if (!context) return null;
	const from = Number(frame.meta.histogram_min), to = Number(frame.meta.histogram_max), span = to - from || 1;
	const low = Number(frame.meta.low ?? from), high = Number(frame.meta.high ?? to);
	const xOf = (v: number) => Math.min(width, Math.max(0, ((v - from) / span) * width));
	const ramp = 6 * ratio, handle = 8 * ratio, plot = height - ramp - 2 * ratio;
	context.clearRect(0, 0, width, height);
	// the bars, a little brighter between the levels (what is shown in grey)
	const peak = Math.log1p(Math.max(...bins, 1));
	const colour = getComputedStyle(el).color || '#888';
	const bar = width / bins.length;
	bins.forEach((count, i) => {
		if (!count) return;
		const h = Math.max(ratio, (Math.log1p(count) / peak) * (plot - 3 * ratio));
		const centre = from + ((i + 0.5) / bins.length) * span;
		context.globalAlpha = centre >= low && centre <= high ? 0.9 : 0.4;
		context.fillStyle = colour;
		context.fillRect(i * bar, plot - h, Math.ceil(bar), h);
	});
	context.globalAlpha = 1;
	// the ramp: black up to the black level, the grey ramp, white beyond
	const gradient = context.createLinearGradient(xOf(low), 0, Math.max(xOf(low) + 1, xOf(high)), 0);
	gradient.addColorStop(0, '#000');
	gradient.addColorStop(1, '#fff');
	context.fillStyle = gradient;
	context.fillRect(0, height - ramp, width, ramp);
	// the marks: a line over the bars, and a handle on the ramp that can be taken (dark: black, light: white)
	for (const [value, fill] of [[low, '#111'], [high, '#f5f5f5']] as const) {
		const x = Math.min(width - 6 * ratio, Math.max(6 * ratio, Math.round(xOf(value))));
		context.fillStyle = '#8888';
		context.fillRect(x - ratio, 0, 2 * ratio, plot);
		context.beginPath();
		context.moveTo(x, height - handle - 2 * ratio);
		context.lineTo(x + 5.5 * ratio, height - ratio);
		context.lineTo(x - 5.5 * ratio, height - ratio);
		context.closePath();
		context.fillStyle = fill;
		context.fill();
		context.lineWidth = 1.5 * ratio;
		context.strokeStyle = '#888';
		context.stroke();
	}
	return { from, to };
}

/** Draws an 8-bit grey image (255 of a raw image with marked saturation in red) as it came from the server. */
function draw(el: HTMLCanvasElement | null, room: HTMLElement | null, frame: StreamFrame) {
	if (!el) return;
	const { width, height } = frame.meta as StreamFrame['meta'] & { width: number; height: number };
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

/** The colour of a tone of shapes, from the theme's tokens (resolved on the canvas itself, so that `light-dark` is resolved too). */
function toneColour(el: HTMLElement, tone: string): string {
	el.style.color = `var(--color-${tone === 'warn' || tone === 'bad' || tone === 'good' ? tone : 'accent'})`;
	return getComputedStyle(el).color || '#4ade80';
}

/** The shapes of the overlays in the frame's meta, over the picture: in pixels of the frame (0, 0 the upper left corner of the region the camera
 *  reads), mapped through the region the image shows, so they follow zoom and binning. Each line has a dark edge, so it shows on a bright picture. */
function drawShapes(el: HTMLCanvasElement | null, image: HTMLCanvasElement | null, frame: StreamFrame) {
	if (!el || !image) return;
	const ratio = window.devicePixelRatio || 1;
	const cssW = image.clientWidth, cssH = image.clientHeight;
	const width = Math.max(1, Math.round(cssW * ratio)), height = Math.max(1, Math.round(cssH * ratio));
	if (el.width !== width || el.height !== height) { el.width = width; el.height = height; }
	el.style.width = `${cssW}px`;
	el.style.height = `${cssH}px`;
	const context = el.getContext('2d');
	if (!context) return;
	context.clearRect(0, 0, width, height);
	const overlays = frame.meta.overlays as { name: string; shapes: Record<string, any>[] }[] | undefined;
	if (!overlays?.length) return;
	const [rx, ry, rw, rh] = regionOf(frame.meta);
	const sx = width / rw, sy = height / rh;
	const X = (x: number) => (x - rx) * sx, Y = (y: number) => (y - ry) * sy;
	const colours = new Map<string, string>();
	context.lineJoin = 'round';
	context.font = `${12 * ratio}px ui-sans-serif, system-ui, sans-serif`;
	context.textBaseline = 'top';
	for (const overlay of overlays)
		for (const shape of overlay.shapes ?? []) {
			const tone = String(shape.tone ?? 'accent');
			if (!colours.has(tone)) colours.set(tone, toneColour(el, tone));
			const colour = colours.get(tone)!;
			if (shape.kind === 'text') {
				context.lineWidth = 3 * ratio;
				context.strokeStyle = 'rgba(0, 0, 0, 0.7)';
				context.strokeText(String(shape.text), X(shape.x), Y(shape.y));
				context.fillStyle = colour;
				context.fillText(String(shape.text), X(shape.x), Y(shape.y));
				continue;
			}
			context.beginPath();
			if (shape.kind === 'line') { context.moveTo(X(shape.x1), Y(shape.y1)); context.lineTo(X(shape.x2), Y(shape.y2)); }
			else if (shape.kind === 'ellipse') context.ellipse(X(shape.x), Y(shape.y), Math.max(0, shape.radius_x * sx), Math.max(0, shape.radius_y * sy), 0, 0, 2 * Math.PI);
			else if (shape.kind === 'rectangle') context.rect(X(shape.x), Y(shape.y), shape.width * sx, shape.height * sy);
			else if (shape.kind === 'crosshair') {
				// at least 12 screen pixels across, so that it shows on a picture shown small
				const h = Math.max(shape.size * sx, 12 * ratio) / 2, v = Math.max(shape.size * sy, 12 * ratio) / 2;
				context.moveTo(X(shape.x) - h, Y(shape.y)); context.lineTo(X(shape.x) + h, Y(shape.y));
				context.moveTo(X(shape.x), Y(shape.y) - v); context.lineTo(X(shape.x), Y(shape.y) + v);
			} else continue;
			context.lineWidth = 3.5 * ratio;
			context.strokeStyle = 'rgba(0, 0, 0, 0.55)';
			context.stroke();
			context.lineWidth = 1.5 * ratio;
			context.strokeStyle = colour;
			context.stroke();
		}
}

/** Every setting of the camera by name (the GenICam features, or what the vendor's driver offers), to read and to change. */
function FeaturesDialog({ id, pinned, onPin, onClose }: { id: string; pinned: string[]; /** null: the widget is not in a view, nothing can be pinned */ onPin: ((name: string) => void) | null; onClose: () => void }) {
	const [features, setFeatures] = useState<Feature[] | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [filter, setFilter] = useState('');
	const load = () => callAction(id, 'list_features', []).then((r) => setFeatures(r as Feature[]), (e: Error) => setError(e.message));
	useEffect(() => { void load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
	const set = (name: string, value: unknown) => {
		setFeatures((fs) => fs && fs.map((f) => (f.name === name && f.type !== 'command' ? { ...f, value } : f))); // shown at once, then read back with what changed with it
		return callAction(id, 'set_feature', [name, value]).then(() => { setError(null); return load(); }, (e: Error) => { setError(e.message); return load(); });
	};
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
									{onPin && (
										<td className="py-1 pr-1">
											<button type="button" data-testid={`camera-pin-${f.name}`} aria-pressed={pinned.includes(f.name)} title={pinned.includes(f.name) ? 'Take it out of the column' : 'Show it in the column of the widget'}
												className={`flex size-7 items-center justify-center rounded-md transition-colors ${pinned.includes(f.name) ? 'bg-accent/15 text-accent' : 'text-faint hover:bg-hover hover:text-ink'}`}
												onClick={() => onPin(f.name)}>
												<Icon name="pin" size={14} />
											</button>
										</td>
									)}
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
	if (feature.type === 'bool') return <Checkbox disabled={!writable} checked={feature.value === true} onChange={onSet} />;
	if (feature.type === 'enum' && feature.choices) {
		return <Select disabled={!writable} value={String(feature.value)} onChange={(e) => onSet(e.target.value)}>{feature.choices.map((o) => <option key={o}>{o}</option>)}</Select>;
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
