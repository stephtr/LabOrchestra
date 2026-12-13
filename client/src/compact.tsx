import { ReactNode, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Flyout, type FlyoutHandle, useFlyout } from './FloatingPanel';
import { TagsButton, tagsToSend, useDraftTags, withUnits } from './RecordingTags';
import { channelLabel, formatNumber, formatSI, parseFrequency } from './format';
import { useRecordingTime } from './Header';
import { RecordingFolderDialog } from './RecordingFolderDialog';
import { timedPresets, usePresets } from './presets';
import { api } from './api';
import { callAction, invokeHub, useStoreFields } from './store';
import { Button, Checkbox, Field, Icon, IconButton, Input, Select, SplitButton, StatusDot, Tile, type Tone } from './ui';
import { profileAt, profileState, type WidgetProps } from './widgets';

/** The compact widgets: small, for the strip, bound to profiles (so any driver of the profile works) and to one channel each. */


/** Runs actions of a device (of one of its channels, with `channel`) and remembers the last failure (shown as a tooltip and a red outline). */
/** Runs actions of a device (of a channel, with `channel`); `part`: the mount of the profile the widget shows, whose actions are named
 * `<part>.<action>` (an oscilloscope's `generator.set_frequency`), so the widget calls `run('set_frequency', ...)` either way. */
export function useRun(device: string, channel?: number | string, part?: string) {
	const [error, setError] = useState<string | null>(null);
	const run = async (action: string, ...args: unknown[]) => {
		try {
			await callAction(device, part ? `${part}.${action}` : action, args, channel);
			setError(null);
		} catch (e) {
			setError(e instanceof Error ? e.message : String(e));
		}
	};
	return { run, error };
}


const channelOf = (props: WidgetProps) => (typeof props.props.channel === 'number' ? props.props.channel : 0);
/** The title of a tile: the channel's label (the device's, see "Channel names"), else the device, with the channel if there are several. */
const labelOf = ({ device }: WidgetProps, c: unknown, channel: number, many: boolean) => channelLabel(c) ?? (many ? `${device} ${channel}` : device);

export function PressureWidget(p: WidgetProps) {
	const channel = channelOf(p);
	const channels = (profileState(p.info, 'pressure_sensor').channels ?? []) as { name?: string; pressure: number | null; status: string }[];
	const c = channels[channel];
	const unit = p.info.schema?.units?.['channels.*.pressure'] ?? 'mbar';
	const bad = c && c.status !== 'ok';
	return (
		<Tile label={labelOf(p, c, channel, channels.length > 1)} testId={`pressure-${p.device}-${channel}`} problem={!c ? `no channel ${channel}` : bad ? c.status : null}>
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

const POSITION_UNIT: Record<string, string> = { deg: '°', um: 'µm', slot: '', V: 'V', percent: '%', steps: 'steps', none: '' };
const MODE_LABEL: Record<string, string> = { closed_loop: 'Closed loop', voltage: 'Voltage', step: 'Steps' };
/** What the + and - buttons move when the widget has no step of its own: a sensible amount of each unit. */
const DEFAULT_STEP: Record<string, number> = { um: 10, steps: 100 };

export function PositionerWidget(p: WidgetProps) {
	const channel = channelOf(p);
	const { run, error } = useRun(p.device, channel, profileAt(p.info, 'positioner'));
	const channels = (profileState(p.info, 'positioner').channels ?? []) as { name?: string; type: string; unit: string; target_position: number | null; actual_position: number | null; status: string; mode?: string; modes?: string[] }[];
	const c = channels[channel];
	// the widget's own step is for the unit it was set up in; another mode (volts, steps) takes the default of its unit
	const step = typeof p.props.step === 'number' && (c?.unit === 'um' || c?.unit === 'deg' || c?.unit === 'slot') ? p.props.step : DEFAULT_STEP[c?.unit ?? ''] ?? 1;
	const position = c?.actual_position ?? c?.target_position ?? null;
	const canMoveBy = p.info.schema?.actions.some((a) => a.name === 'move_by') ?? false;
	const move = (to: number) => run('set_position', to);
	const nudge = (by: number) => (canMoveBy ? run('move_by', by) : move((c?.target_position ?? position ?? 0) + by));
	const problem = error ?? (!c ? `no channel ${channel}` : c.status !== 'ok' ? c.status : null);
	const modes = c?.modes ?? [];
	return (
		<Tile label={labelOf(p, c, channel, channels.length > 1)} testId={`positioner-${p.device}-${channel}`} problem={problem}>
			<div className="flex items-center gap-1">
				<div className="flex items-center">
					<IconButton icon="minus" label="Step down" small variant="default" className="!h-7 rounded-r-none" disabled={!c} onClick={() => nudge(-step)} />
					<Field value={position} format={(v) => String(Number(v.toFixed(3)))} parse={Number} onCommit={move} testId={`positioner-input-${p.device}-${channel}`} label="Position" suffix={POSITION_UNIT[c?.unit ?? 'none']} className="w-20 border-x-0" />
					<IconButton icon="plus" label="Step up" small variant="default" className="!h-7 rounded-l-none" disabled={!c} onClick={() => nudge(step)} />
				</div>
				{modes.length > 1 && (
					<Select aria-label="Mode" title="How the stage is driven" data-testid={`positioner-mode-${p.device}-${channel}`} className="w-28 [&>select]:!h-7" value={c?.mode ?? ''} onChange={(e) => run('set_mode', e.target.value)}>
						{modes.map((m) => <option key={m} value={m}>{MODE_LABEL[m] ?? m}</option>)}
					</Select>
				)}
			</div>
		</Tile>
	);
}

export function FrequencyWidget(p: WidgetProps) {
	const channel = channelOf(p);
	const { run, error } = useRun(p.device, channel, profileAt(p.info, 'frequency_generator'));
	const channels = (profileState(p.info, 'frequency_generator').channels ?? []) as { name?: string; frequency: number; power: number; is_on: boolean; frequency_min?: number; frequency_max?: number }[];
	const c = channels[channel];
	// what the output can do, where the driver says it (optional in the profile)
	const span = c && (c.frequency_min !== undefined || c.frequency_max !== undefined) ? `${c.frequency_min !== undefined ? formatSI(c.frequency_min, 'Hz') : '…'} to ${c.frequency_max !== undefined ? formatSI(c.frequency_max, 'Hz') : '…'}` : undefined;
	return (
		<Tile label={labelOf(p, c, channel, channels.length > 1)} testId={`frequency-${p.device}-${channel}`} problem={error ?? (!c ? `no channel ${channel}` : null)}>
			<div className="flex items-center gap-1" title={span ? `This output takes ${span}` : undefined}>
				<Field value={c?.frequency} format={(v) => formatSI(v, 'Hz')} parse={parseFrequency} onCommit={(v) => run('set_frequency', v)} testId={`frequency-input-${p.device}-${channel}`} label="Frequency" />
				<Button
					data-testid={`frequency-on-${p.device}-${channel}`}
					aria-pressed={c?.is_on ?? false}
					disabled={!c}
					className={`!h-7 w-11 !px-0 ${c?.is_on ? '!bg-good !text-white dark:!text-ground' : ''}`}
					title={c?.is_on ? 'The output is on: switch it off' : 'The output is off: switch it on'}
					onClick={() => run('set_on', !c?.is_on)}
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
			<div className="flex gap-3 whitespace-nowrap text-sm tabular-nums" title={typeof s.wavelength === 'number' ? `Calibrated for ${s.wavelength} nm` : undefined}>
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
	const label = (text: string) => (inHeader ? <span className={recording.active ? '@max-[480px]:hidden' : '@max-[420px]:hidden'}>{text}</span> : text);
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
			await api.startPreset(preset, { ...(name.trim() ? { name: name.trim() } : {}), ...(tagged ? { tags: tagged } : {}) });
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
			<span className={inHeader ? `inline-flex ${recording.active ? '@max-[400px]:hidden' : '@max-[340px]:hidden'}` : 'inline-flex min-w-24 flex-1'}>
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
				{!recording.active && <Button className={`${h} !rounded-r-none !px-3`} icon="camera" data-testid={id('snapshot')} title="Snapshot" disabled={!canStart} onClick={() => call('take_snapshot', name.trim() || (numbered ? '' : recording.name), tagsToSend(tags))}>{label('Snapshot')}</Button>}
				{recording.active ? (
					<>
						<Button className={`${h} !min-w-[6.5rem] !rounded-r-none !px-3 tabular-nums`} icon="stop" data-testid={id('record-stop')} title={left === null ? 'Stop the recording' : `Stops by itself in ${left} s; stop it now`} onClick={() => call('stop_recording')}>
							{time}
							{left !== null && <span data-testid={id('record-left')} className="text-xs opacity-75">−{Math.floor(left / 60)}:{String(left % 60).padStart(2, '0')}</span>}
						</Button>
						<IconButton className={`${h} ${inHeader ? '!w-8' : '!w-9'} !rounded-l-none !bg-bad !text-white hover:!bg-bad/85`} icon="trash" variant="danger" label="Stop and delete the recording" data-testid={id('record-discard')} onClick={() => window.confirm('Stop and delete this recording?') && call('discard_recording')} />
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

function pumpMode(c: Pump): { text: string; tone: Tone } {
	if (c.status !== 'ok') return { text: 'No data', tone: 'off' };
	if (c.error_code) return { text: 'Error', tone: 'bad' };
	if (c.is_running) return c.is_standby ? { text: 'Standby', tone: 'warn' } : { text: 'Running', tone: 'good' };
	return { text: 'Stopped', tone: 'warn' };
}

const number = (v: number | null, digits = 0) => (typeof v === 'number' ? v.toFixed(digits) : '—');

function Mode({ c, testId }: { c: Pump; testId: string }) {
	const mode = pumpMode(c);
	return <StatusDot tone={mode.tone} label={mode.text} testId={testId} />;
}

function PumpPanel({ p, channel, c, flyout }: { p: WidgetProps; channel: number; c: Pump; flyout: FlyoutHandle }) {
	const { run, error } = useRun(p.device, channel, profileAt(p.info, 'turbo_pump'));
	const [speed, setSpeed] = useState<string | null>(null);
	const stat = (label: string, value: string, unit: string, extra?: string) => (
		<div className="rounded-lg bg-ground px-3 py-2">
			<div className="text-xs text-muted">{label}</div>
			<div className="text-xl tabular-nums">{value}<span className="ml-1 text-sm text-faint">{unit}</span></div>
			{extra && <div className="text-xs tabular-nums text-faint">{extra}</div>}
		</div>
	);
	const speedId = `pump-speed-${p.device}-${channel}`;
	return (
		<Flyout flyout={flyout} title={channelLabel(c) ?? p.device} extra={<Mode c={c} testId={`pump-mode-${p.device}-${channel}`} />} testId={`pump-panel-${p.device}-${channel}`} resizable={false}>
			<div>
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
					<Button data-testid="pump-set-speed" disabled={speed === null || speed === ''} onClick={() => run('set_speed', Number(speed)).then(() => setSpeed(null))}>Set</Button>
				</div>
				<label className="flex items-center justify-between text-sm text-muted">
					Standby (reduced speed)
					<Checkbox testId="pump-standby" checked={c.is_standby ?? false} onChange={(v) => run('set_standby', v)} />
				</label>
				<div className="flex gap-2">
					<Button className="!flex-1" variant={c.is_running ? 'default' : 'primary'} icon="play" data-testid="pump-start" disabled={c.is_running === true} onClick={() => run('start')}>Start</Button>
					<Button className="!flex-1" icon="stop" data-testid="pump-stop" disabled={c.is_running === false} onClick={() => run('stop')}>Stop</Button>
				</div>
				{error && <p role="alert" className="text-xs text-bad">{error}</p>}
			</div>
			</div>
		</Flyout>
	);
}

/** One pump: state, speed and current in the tile; a click shows all values and the controls. */
export function TurboPumpWidget(p: WidgetProps) {
	const channel = channelOf(p);
	const flyout = useFlyout(p.id);
	const channels = (profileState(p.info, 'turbo_pump').channels ?? []) as Pump[];
	const c = channels[channel];
	return (
		<>
			<div ref={flyout.opener} role="button" tabIndex={0} onClick={flyout.toggle} onKeyDown={(e) => e.key === 'Enter' && flyout.toggle()} className="h-full rounded-lg" title="Details and controls">
				<Tile label={labelOf(p, c, channel, channels.length > 1)} testId={`turbo-${p.device}-${channel}`} problem={!c ? `no pump ${channel}` : c.status !== 'ok' ? c.status : null}>
					{c && (
						<div className="flex items-center gap-3 whitespace-nowrap text-sm tabular-nums">
							<Mode c={c} testId={`turbo-mode-${p.device}-${channel}`} />
							<span data-testid={`turbo-speed-${p.device}-${channel}`}>{number(c.actual_speed)} Hz</span>
							<span className="text-muted">{number(c.current, 2)} A</span>
						</div>
					)}
				</Tile>
			</div>
			{flyout.open && c && <PumpPanel p={p} channel={channel} c={c} flyout={flyout} />}
		</>
	);
}
