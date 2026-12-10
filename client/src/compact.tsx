import { ReactNode, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { createPortal } from 'react-dom';
import { TagsButton, tagsToSend, useDraftTags, withUnits } from './RecordingTags';
import { formatNumber, parseFrequency } from './format';
import { useRecordingTime } from './Header';
import { formatSI } from './OscilloscopeWidget';
import { RecordingFolderDialog } from './RecordingFolderDialog';
import { timedPresets, usePresets } from './presets';
import { api } from './api';
import { callAction, invokeHub, useStoreFields } from './store';
import { Button, Icon, IconButton, Input, SplitButton } from './ui';
import { profileState, type WidgetProps } from './widgets';

/** The compact widgets: small, for the strip, bound to profiles (so any driver of the profile works) and to one channel each. */

/** The small card every compact widget sits in: a label, the content in one row below. A problem outlines it and is its tooltip. */
export function Tile({ label, testId, children, problem }: { label: string; testId: string; children: ReactNode; problem?: string | null }) {
	return (
		<div data-testid={testId} title={problem ?? undefined} className={`flex h-full flex-col justify-center gap-0.5 rounded-lg border bg-panel px-3 ${problem ? 'border-warn' : 'border-line'}`}>
			<div className="flex items-center gap-1 text-xs leading-4 text-muted">
				<span className="truncate">{label}</span>
				{problem && <Icon name="warning" size={12} className="text-warn" />}
			</div>
			<div className="flex min-h-7 items-center">{children}</div>
		</div>
	);
}

/** Runs actions of a device and remembers the last failure (shown as a tooltip and a red outline). */
export function useRun(device: string) {
	const [error, setError] = useState<string | null>(null);
	const run = async (action: string, ...args: unknown[]) => {
		try {
			await callAction(device, action, args);
			setError(null);
		} catch (e) {
			setError(e instanceof Error ? e.message : String(e));
		}
	};
	return { run, error };
}

/** A number the user can type: shows the device's value until the user starts editing, applies on Enter or when leaving the field. */
export function Field({ value, format, parse, onCommit, testId, label, suffix, className = 'w-24 rounded-md' }: { value: number | null | undefined; format: (v: number) => string; parse: (text: string) => number; onCommit: (v: number) => void; testId: string; label: string; suffix?: string; className?: string }) {
	const [draft, setDraft] = useState<string | null>(null);
	const shown = draft ?? (typeof value === 'number' ? format(value) : '—');
	const commit = () => {
		if (draft === null) return;
		const parsed = parse(draft);
		setDraft(null);
		if (Number.isFinite(parsed) && parsed !== value) onCommit(parsed);
	};
	return (
		<span className={`inline-flex h-7 items-center border border-line bg-field px-2 focus-within:border-accent ${className}`}>
			<input
				data-testid={testId}
				aria-label={label}
				className="w-full min-w-0 bg-transparent text-right text-sm tabular-nums outline-none"
				value={shown}
				onChange={(e) => setDraft(e.target.value)}
				onFocus={(e) => e.target.select()}
				onBlur={commit}
				onKeyDown={(e) => {
					if (e.key === 'Enter') e.currentTarget.blur();
					if (e.key === 'Escape') {
						setDraft(null);
						e.currentTarget.blur();
					}
				}}
			/>
			{suffix && <span className="flex-none pl-1 text-xs text-faint">{suffix}</span>}
		</span>
	);
}

const channelOf = (props: WidgetProps) => (typeof props.props.channel === 'number' ? props.props.channel : 0);
/** What a compact widget calls itself: a label of the instance if it has one (older views), else the name of the channel (the device's), else the device. */
/** The title of a tile: the channel's name (the device's, see "Channel names"), else the device, with the channel if there are several. */
const labelOf = ({ device }: WidgetProps, name: unknown, channel: number, many: boolean) =>
	typeof name === 'string' && name ? name : many ? `${device} ${channel}` : device;

export function PressureWidget(p: WidgetProps) {
	const channel = channelOf(p);
	const channels = (profileState(p.info, 'pressure_sensor').channels ?? []) as { name?: string; pressure: number | null; status: string }[];
	const c = channels[channel];
	const unit = p.info.schema?.units?.['channels.*.pressure'] ?? 'mbar';
	const bad = c && c.status !== 'ok';
	return (
		<Tile label={labelOf(p, c?.name, channel, channels.length > 1)} testId={`pressure-${p.device}-${channel}`} problem={!c ? `no channel ${channel}` : bad ? c.status : null}>
			<div className="flex items-baseline gap-1.5 whitespace-nowrap">
				<span data-testid={`pressure-value-${p.device}-${channel}`} className="text-lg leading-7 tabular-nums">
					{c && typeof c.pressure === 'number' ? formatNumber(c.pressure) : '—'}
				</span>
				<span className="text-xs text-faint">{unit}</span>
				{bad && <span className="text-xs text-warn">{c.status}</span>}
			</div>
		</Tile>
	);
}

const POSITION_UNIT: Record<string, string> = { deg: '°', um: 'µm', slot: '', percent: '%', steps: 'steps', none: '' };

export function PositionerWidget(p: WidgetProps) {
	const channel = channelOf(p);
	const { run, error } = useRun(p.device);
	const channels = (profileState(p.info, 'positioner').channels ?? []) as { name?: string; type: string; unit: string; target_position: number | null; actual_position: number | null; status: string }[];
	const c = channels[channel];
	const step = typeof p.props.step === 'number' ? p.props.step : c?.unit === 'um' ? 10 : 1;
	const position = c?.actual_position ?? c?.target_position ?? null;
	const move = (to: number) => run('set_position', channel, to);
	const problem = error ?? (!c ? `no channel ${channel}` : c.status !== 'ok' ? c.status : null);
	return (
		<Tile label={labelOf(p, c?.name, channel, channels.length > 1)} testId={`positioner-${p.device}-${channel}`} problem={problem}>
			<div className="flex items-center">
				<IconButton icon="minus" label="Step down" small variant="default" className="!h-7 rounded-r-none" disabled={!c} onClick={() => move((c?.target_position ?? position ?? 0) - step)} />
				<Field value={position} format={(v) => String(Number(v.toFixed(3)))} parse={Number} onCommit={move} testId={`positioner-input-${p.device}-${channel}`} label="Position" suffix={POSITION_UNIT[c?.unit ?? 'none']} className="w-20 border-x-0" />
				<IconButton icon="plus" label="Step up" small variant="default" className="!h-7 rounded-l-none" disabled={!c} onClick={() => move((c?.target_position ?? position ?? 0) + step)} />
			</div>
		</Tile>
	);
}

export function FrequencyWidget(p: WidgetProps) {
	const channel = channelOf(p);
	const { run, error } = useRun(p.device);
	const channels = (profileState(p.info, 'frequency_generator').channels ?? []) as { name?: string; frequency: number; power: number; is_on: boolean }[];
	const c = channels[channel];
	return (
		<Tile label={labelOf(p, c?.name, channel, channels.length > 1)} testId={`frequency-${p.device}-${channel}`} problem={error ?? (!c ? `no channel ${channel}` : null)}>
			<div className="flex items-center gap-1">
				<Field value={c?.frequency} format={(v) => formatSI(v, 'Hz')} parse={parseFrequency} onCommit={(v) => run('set_frequency', channel, v)} testId={`frequency-input-${p.device}-${channel}`} label="Frequency" />
				<Button
					data-testid={`frequency-on-${p.device}-${channel}`}
					aria-pressed={c?.is_on ?? false}
					disabled={!c}
					className={`!h-7 w-11 !px-0 ${c?.is_on ? '!bg-good !text-white dark:!text-ground' : ''}`}
					title={c?.is_on ? 'The output is on: switch it off' : 'The output is off: switch it on'}
					onClick={() => run('set_on', channel, !c?.is_on)}
				>
					{c?.is_on ? 'On' : 'Off'}
				</Button>
			</div>
		</Tile>
	);
}

export function PolarimeterWidget(p: WidgetProps) {
	const s = profileState(p.info, 'polarimeter');
	const deg = (v: unknown) => (typeof v === 'number' ? `${Number(((v * 180) / Math.PI).toFixed(1))}°` : '—');
	return (
		<Tile label={labelOf(p, undefined, 0, false)} testId={`polarimeter-${p.device}`} problem={s.status && s.status !== 'ok' ? String(s.status) : null}>
			<div className="flex gap-3 whitespace-nowrap text-sm tabular-nums">
				<span title="azimuth">θ {deg(s.theta)}</span>
				<span title="ellipticity">η {deg(s.eta)}</span>
				<span title="degree of polarization">{typeof s.dop === 'number' ? `${Math.round(s.dop * 100)} %` : '—'}</span>
				<span title="power">{typeof s.power === 'number' ? formatSI(s.power, 'W') : '—'}</span>
			</div>
		</Tile>
	);
}

/** The name typed for the next recording, shared by every recording bar of the page (the widget and the header's), so that both show the same. */
let draftName = '';
const draftListeners = new Set<() => void>();
function useDraftName(): [string, (v: string) => void] {
	const name = useSyncExternalStore((l) => { draftListeners.add(l); return () => draftListeners.delete(l); }, () => draftName);
	return [name, (v) => { draftName = v; draftListeners.forEach((l) => l()); }];
}

/** Start and stop a recording, take a snapshot: the recording of the whole server, not of one device.
 * `inHeader`: the compact form of the dashboard's header (32 px, no folder button; its test ids start with `header-`). */
export function RecordingControls({ inHeader = false }: { inHeader?: boolean }) {
	const { recording, runs } = useStoreFields('recording', 'runs');
	const timed = timedPresets(usePresets()?.presets ?? []);
	// a recording of the shipped timed recording: how long it still takes
	const timedRun = recording.active ? Object.values(runs).find((r) => recording.started_by === `run:${r.id}` && r.procedure === 'timed_recording') : undefined;
	const total = typeof timedRun?.params.duration_s === 'number' ? timedRun.params.duration_s : null;
	const left = total !== null && timedRun?.progress?.total ? Math.max(0, Math.ceil(total * (1 - timedRun.progress.done / timedRun.progress.total))) : null;
	const numbered = recording.numbering === true;
	const [name, setName] = useDraftName();
	const [tags] = useDraftTags();
	const [error, setError] = useState<string | null>(null);
	const [choosingFolder, setChoosingFolder] = useState(false);
	const time = useRecordingTime();
	const id = (testId: string) => (inHeader ? `header-${testId}` : testId);
	const h = inHeader ? '!h-8' : '!h-9';
	// in the header the bar folds up with the room it has: first the button texts go, then the name field.
	// Only `@max-…:hidden`, no plain `hidden` that a wider container shows again: the server's stylesheet comes after the page's, and its plain
	// `hidden` would win over the container rule of the page's sheet (that was the bar folded up on a wide screen).
	// While recording the stop button (time, time left) and the delete button take more room than Record, so the steps come earlier then.
	// The widths are what the bar needs at each step (name field 176 px; Snapshot 106 or 40; Record ▾ 122 or 68; stop ~130, delete 32).
	const label = (text: string) => (inHeader ? <span className={recording.active ? '@max-[479px]:hidden' : '@max-[419px]:hidden'}>{text}</span> : text);
	const call = async (method: string, ...args: unknown[]) => {
		try {
			await invokeHub(method, ...args);
			setError(null);
		} catch (e) {
			setError(e instanceof Error ? e.message : String(e));
		}
	};
	const recordFor = async (preset: string) => {
		try {
			const tagged = tagsToSend(tags);
			await api.runPreset(preset, { ...(name.trim() ? { name: name.trim() } : {}), ...(tagged ? { tags: tagged } : {}) });
			setError(null);
		} catch (e) {
			setError((e as Error).message);
		}
	};
	const start = () => void call('start_recording', name.trim(), tagsToSend(tags));
	const canStart = numbered || !!name.trim();
	return (
		<div
			data-testid={id('recording-widget')}
			title={error ?? undefined}
			className={inHeader ? `flex items-center gap-1.5 rounded-lg ${error ? 'outline outline-1 outline-warn' : ''}` : `flex h-full items-center gap-1.5 rounded-lg border bg-panel px-1.5 ${error ? 'border-warn' : 'border-line'}`}
		>
			{/* the name and its tags are one control: the # is the right end of the name field */}
			<span className={inHeader ? `inline-flex ${recording.active ? '@max-[399px]:hidden' : '@max-[299px]:hidden'}` : 'inline-flex min-w-24 flex-1'}>
				<Input
					data-testid={id('recording-name')}
					aria-label="Filename"
					placeholder={numbered ? 'Filename (numbered)' : 'Filename'}
					className={inHeader ? `${h} w-44 !rounded-l-lg !rounded-r-none` : `${h} min-w-0 flex-1 !rounded-l-lg !rounded-r-none !px-3`}
					value={recording.active ? (recording.name ?? '') : name}
					disabled={recording.active}
					title={recording.active ? `Recording “${recording.name}”` : undefined}
					onChange={(e) => setName(e.target.value)}
					onKeyDown={(e) => { if (e.key === 'Enter' && !recording.active && canStart) start(); }}
				/>
				<TagsButton
					testId={id('recording-tags')}
					running={recording.active ? withUnits(recording.tags, recording.tag_units) : null}
					className={`${h} ${inHeader ? '!w-8' : '!w-9'} !rounded-l-none !rounded-r-lg border border-l-0 border-line bg-field`}
				/>
			</span>
			<span className="inline-flex shrink-0 gap-px">
				{/* while recording no snapshot: the recording has it all */}
				{!recording.active && <Button className={`${h} !rounded-r-none !px-3`} icon="camera" data-testid={id('snapshot')} title="Snapshot" disabled={!canStart} onClick={() => call('snapshot', name.trim() || (numbered ? '' : recording.name), tagsToSend(tags))}>{label('Snapshot')}</Button>}
				{recording.active ? (
					<>
						<Button className={`${h} !min-w-[6.5rem] !rounded-r-none !px-3 tabular-nums`} icon="stop" data-testid={id('record-stop')} title={left === null ? 'Stop the recording' : `Stops by itself in ${left} s; stop it now`} onClick={() => call('stop_recording')}>
							{time}
							{left !== null && <span data-testid={id('record-left')} className="text-xs opacity-75">−{Math.floor(left / 60)}:{String(left % 60).padStart(2, '0')}</span>}
						</Button>
						<IconButton className={`${h} ${inHeader ? '!w-8' : '!w-9'} !rounded-l-none !bg-bad !text-white hover:!bg-bad/85`} icon="trash" variant="danger" label="Stop and delete the recording" data-testid={id('record-discard')} onClick={() => window.confirm('Stop and delete this recording?') && call('abort_recording', true)} />
					</>
				) : timed.length > 0 ? (
					<SplitButton
						size={inHeader ? 'md' : 'lg'}
						joinedLeft
						icon="record"
						testId={id('record-start')}
						title="Record"
						disabled={!canStart}
						onClick={start}
						menuLabel="Record for a set time"
						menuTestId={id('record-for')}
						menu={timed.map((p) => ({ key: p.id, label: p.title, icon: 'timer', testId: id(`record-for-${p.id}`), onSelect: () => void recordFor(p.id) }))}
					>
						{label('Record')}
					</SplitButton>
				) : (
					<Button className={`${h} !rounded-l-none !px-3`} icon="record" data-testid={id('record-start')} title="Record" disabled={!canStart} onClick={start}>{label('Record')}</Button>
				)}
			</span>
			{!inHeader && <IconButton className="!size-9" icon="folder" label="Recording folder" data-testid="record-folder" onClick={() => setChoosingFolder(true)} />}
			{choosingFolder && <RecordingFolderDialog onClose={() => setChoosingFolder(false)} />}
		</div>
	);
}

export function RecordingWidget(_: WidgetProps) {
	return <RecordingControls />;
}

type Pump = {
	name: string;
	status: string;
	is_running: boolean | null;
	is_standby: boolean | null;
	actual_speed: number | null;
	target_speed: number | null;
	current: number | null;
	power: number | null;
	voltage: number | null;
	operating_hours: number | null;
	error_code: string | null;
};

function pumpMode(c: Pump): { text: string; color: string } {
	if (c.status !== 'ok') return { text: 'No data', color: 'text-faint' };
	if (c.error_code) return { text: 'Error', color: 'text-bad' };
	if (c.is_running) return c.is_standby ? { text: 'Standby', color: 'text-warn' } : { text: 'Running', color: 'text-good' };
	return { text: 'Stopped', color: 'text-warn' };
}

const number = (v: number | null, digits = 0) => (typeof v === 'number' ? v.toFixed(digits) : '—');

function Mode({ c, testId }: { c: Pump; testId: string }) {
	const mode = pumpMode(c);
	return (
		<span className={`inline-flex items-center gap-1.5 ${mode.color}`}>
			<span className="size-2 rounded-full bg-current" />
			<span data-testid={testId}>{mode.text}</span>
		</span>
	);
}

/** A panel that floats over the page, next to what opened it (`anchor`), and that can be moved by its title. It is a child of the page's body, not of the
 *  widget that opened it: there it is not in the way of the strip, the panes and their drag handlers (a widget of the strip can be dragged while editing,
 *  and a panel with fields in a draggable box does not get the mouse), and not clipped or moved by what the page puts around its content. */
function FloatingPanel({ anchor, testId, label, children }: { anchor: DOMRect; testId: string; label: string; children: (startMove: (e: React.PointerEvent) => void) => ReactNode }) {
	const box = useRef<HTMLDivElement>(null);
	const [at, setAt] = useState<{ left: number; top: number } | null>(null);
	const keep = (left: number, top: number) => {
		const el = box.current!;
		return { left: Math.min(Math.max(8, left), Math.max(8, innerWidth - el.offsetWidth - 8)), top: Math.min(Math.max(8, top), Math.max(8, innerHeight - el.offsetHeight - 8)) };
	};
	// first above the widget (below it if there is no room above), level with it
	useLayoutEffect(() => {
		const el = box.current!;
		setAt(keep(anchor.left, anchor.top - el.offsetHeight - 8 >= 8 ? anchor.top - el.offsetHeight - 8 : anchor.bottom + 8));
	}, []); // eslint-disable-line react-hooks/exhaustive-deps
	useEffect(() => {
		const again = () => setAt((a) => (a ? keep(a.left, a.top) : a));
		window.addEventListener('resize', again);
		return () => window.removeEventListener('resize', again);
	}, []); // eslint-disable-line react-hooks/exhaustive-deps
	const startMove = (e: React.PointerEvent) => {
		if (e.button !== 0 || (e.target as HTMLElement).closest('button, input, select, a')) return;
		const from = { x: e.clientX, y: e.clientY, ...(at ?? { left: 0, top: 0 }) };
		e.currentTarget.setPointerCapture(e.pointerId);
		const move = (m: PointerEvent) => setAt(keep(from.left + m.clientX - from.x, from.top + m.clientY - from.y));
		const end = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', end); window.removeEventListener('pointercancel', end); };
		window.addEventListener('pointermove', move);
		window.addEventListener('pointerup', end);
		window.addEventListener('pointercancel', end);
	};
	return createPortal(
		<div
			ref={box}
			data-testid={testId}
			role="dialog"
			aria-label={label}
			style={at ? { left: at.left, top: at.top } : { left: 0, top: 0, visibility: 'hidden' }}
			className="fixed z-50 w-[26rem] max-w-[calc(100vw-1rem)] rounded-xl border border-line bg-panel shadow-2xl"
		>
			{children(startMove)}
		</div>,
		document.body,
	);
}

function PumpPanel({ p, channel, c, onClose, anchor }: { p: WidgetProps; channel: number; c: Pump; onClose: () => void; anchor: DOMRect }) {
	const { run, error } = useRun(p.device);
	const [speed, setSpeed] = useState<string | null>(null);
	useEffect(() => {
		const close = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
		window.addEventListener('keydown', close);
		return () => window.removeEventListener('keydown', close);
	}, [onClose]);
	const stat = (label: string, value: string, unit: string, extra?: string) => (
		<div className="rounded-lg bg-ground px-3 py-2">
			<div className="text-xs text-muted">{label}</div>
			<div className="text-xl tabular-nums">{value}<span className="ml-1 text-sm text-faint">{unit}</span></div>
			{extra && <div className="text-xs tabular-nums text-faint">{extra}</div>}
		</div>
	);
	const speedId = `pump-speed-${p.device}-${channel}`;
	return (
		<FloatingPanel anchor={anchor} testId={`pump-panel-${p.device}-${channel}`} label={c.name}>
			{(startMove) => (
		<>
			<div onPointerDown={startMove} title="Drag to move" className="flex cursor-move touch-none select-none items-center gap-3 border-b border-line py-2 pl-4 pr-2">
				<h2 className="font-semibold">{c.name}</h2>
				<span className="flex-1 text-sm"><Mode c={c} testId={`pump-mode-${p.device}-${channel}`} /></span>
				<IconButton icon="close" label="Close" onClick={onClose} />
			</div>
			<div className="flex flex-col gap-3 p-4">
				{c.status !== 'ok' && <p className="text-sm text-warn">{c.status}</p>}
				{c.error_code && <p className="text-sm text-bad">The controller reports the error {c.error_code}.</p>}
				<div className="grid grid-cols-2 gap-2">
					{stat('Speed', number(c.actual_speed), 'Hz', `target ${number(c.target_speed)} Hz`)}
					{stat('Motor current', number(c.current, 2), 'A')}
					{stat('Power', number(c.power), 'W')}
					{stat('Voltage', number(c.voltage, 1), 'V', `${number(c.operating_hours)} operating hours`)}
				</div>
				<div className="flex items-center gap-2">
					<label className="flex-1 text-sm text-muted" htmlFor={speedId}>Target speed (Hz)</label>
					<Input id={speedId} data-testid="pump-speed" type="number" min={0} className="w-24 text-right tabular-nums" value={speed ?? (c.target_speed ?? '')} onChange={(e) => setSpeed(e.target.value)} />
					<Button data-testid="pump-set-speed" disabled={speed === null || speed === ''} onClick={() => run('set_speed', channel, Number(speed)).then(() => setSpeed(null))}>Set</Button>
				</div>
				<label className="flex items-center justify-between text-sm text-muted">
					Standby (reduced speed)
					<input type="checkbox" className="size-4" data-testid="pump-standby" checked={c.is_standby ?? false} onChange={(e) => run('set_standby', channel, e.target.checked)} />
				</label>
				<div className="flex gap-2">
					<Button className="!flex-1" variant={c.is_running ? 'default' : 'primary'} icon="play" data-testid="pump-start" disabled={c.is_running === true} onClick={() => run('start', channel)}>Start</Button>
					<Button className="!flex-1" icon="stop" data-testid="pump-stop" disabled={c.is_running === false} onClick={() => run('stop', channel)}>Stop</Button>
				</div>
				{error && <p role="alert" className="text-xs text-bad">{error}</p>}
			</div>
		</>
			)}
		</FloatingPanel>
	);
}

/** One pump: state, speed and current in the tile; a click shows all values and the controls. */
export function TurboPumpWidget(p: WidgetProps) {
	const channel = channelOf(p);
	const [opened, setOpened] = useState<DOMRect | null>(null); // where the tile was, when the panel was opened
	const tile = useRef<HTMLDivElement>(null);
	const open = () => tile.current && setOpened(tile.current.getBoundingClientRect());
	const channels = (profileState(p.info, 'turbo_pump').channels ?? []) as Pump[];
	const c = channels[channel];
	return (
		<>
			<div ref={tile} role="button" tabIndex={0} onClick={open} onKeyDown={(e) => e.key === 'Enter' && open()} className="h-full rounded-lg" title="Details and controls">
				<Tile label={labelOf(p, c?.name, channel, channels.length > 1)} testId={`turbo-${p.device}-${channel}`} problem={!c ? `no pump ${channel}` : c.status !== 'ok' ? c.status : null}>
					{c && (
						<div className="flex items-center gap-3 whitespace-nowrap text-sm tabular-nums">
							<Mode c={c} testId={`turbo-mode-${p.device}-${channel}`} />
							<span data-testid={`turbo-speed-${p.device}-${channel}`}>{number(c.actual_speed)} Hz</span>
							<span className="text-muted">{number(c.current, 2)} A</span>
						</div>
					)}
				</Tile>
			</div>
			{opened && c && <PumpPanel p={p} channel={channel} c={c} anchor={opened} onClose={() => setOpened(null)} />}
		</>
	);
}
