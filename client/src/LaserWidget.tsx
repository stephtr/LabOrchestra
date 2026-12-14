import type { ReactNode } from 'react';
import { Flyout, useFlyout } from './FloatingPanel';
import { channelLabel, formatSI } from './format';
import { useRun } from './compact';
import { Button, Field, Icon, Segmented, Slider } from './ui';
import { profileAt, profileState, type WidgetProps } from './widgets';

/** A channel of the `laser` profile, as the widget reads it (everything but the first five fields is optional). */
type LaserChannel = {
	name?: string; label?: string; is_on: boolean; target_power: number; power_unit: 'W' | '%'; status: string;
	actual_power?: number | null; power_min?: number; power_max?: number; wavelength?: number; actual_current?: number | null; temperature?: number | null;
	is_interlock_ok?: boolean; is_shutter_open?: boolean;
	pulses?: { repetition_rate: number | null; mode: string; modes: string[]; divider?: number; pulse_energy?: number | null; burst?: { size: number; size_max?: number } };
	tuning?: { target_wavelength: number; actual_wavelength: number | null; wavelength_min: number; wavelength_max: number };
};

const MODE_LABEL: Record<string, string> = { continuous: 'Continuous', burst: 'Burst', external: 'External' };
/** the pulse mode in the tile's line: what triggers the pulses */
const MODE_SHORT: Record<string, string> = { continuous: 'free running', burst: 'burst', external: 'ext. trigger' };
const MODE_TITLE: Record<string, string> = { continuous: 'Free running: the laser fires at its repetition rate', burst: 'Burst: pulses leave only when fired', external: 'External: the pulses follow the trigger input' };
const nm = (v: number) => v.toFixed(3);
const power = (v: number, unit: 'W' | '%') => (unit === '%' ? `${Number(v.toFixed(1))} %` : formatSI(v, 'W'));

/** One line of a laser (the `laser` profile, CW or pulsed, at the top of a device or as a part): emission on/off, the power as a slider
 * and typed, the wavelength and what the line reports; the rest of the profile (pulses, bursts, tuning, shutter, readings) is in the
 * window behind "…", which shows only what the laser has. */
export function LaserWidget(p: WidgetProps) {
	const channel = typeof p.props.channel === 'number' ? p.props.channel : 0;
	const part = profileAt(p.info, 'laser');
	const { run, error } = useRun(p.device, channel, part);
	const names = new Set(p.info.schema?.actions.map((a) => a.name) ?? []);
	const has = (a: string) => names.has(part ? `${part}.${a}` : a);
	const channels = (profileState(p.info, 'laser').channels ?? []) as LaserChannel[];
	const c = channels[channel];
	const many = channels.length > 1;
	const label = channelLabel(c) ?? (many ? `${p.device} ${channel}` : p.device);
	const panel = useFlyout(`${p.id}:laser`);
	const id = `${p.device}-${channel}`;
	const unit = c?.power_unit ?? 'W';
	// the slider needs both ends: a % level runs from 0 to 100 unless the driver says otherwise, a power in W only where the driver knows its maximum
	const lo = c?.power_min ?? 0;
	const hi = c?.power_max ?? (unit === '%' ? 100 : undefined);
	const blocked = c && c.is_interlock_ok === false ? 'interlock open' : null;
	const problem = error ?? (!c ? `no channel ${channel}` : c.status && c.status !== 'ok' ? c.status : blocked);
	const wavelength = c?.tuning ? (c.tuning.actual_wavelength ?? c.tuning.target_wavelength) : c?.wavelength;
	const showSwitch = p.props.switch !== false;
	const field = p.props.field === 'wavelength' || p.props.field === 'nothing' ? p.props.field : 'power';
	const pulses = c?.pulses;
	const rate = pulses?.repetition_rate;
	const fire = pulses?.burst && pulses.mode === 'burst' && has('fire_burst');
	return (
		<div data-testid={`laser-${id}`} title={problem ?? undefined} className={`flex h-full flex-col justify-center gap-0.5 rounded-lg border bg-panel px-3 ${problem ? 'border-warn' : 'border-line'}`}>
			{/* laid out like a Tile, with the wavelength, the pulse rate and the button for the rest in the line of the name */}
			<div className="flex items-center gap-1.5 text-xs leading-4 text-muted">
				<span className="truncate">{label}</span>
				{problem && <Icon name="warning" size={12} className="flex-none text-warn" />}
				<span className="flex-1" />
				<span className="whitespace-nowrap tabular-nums text-faint" data-testid={`laser-info-${id}`}>
					{[wavelength !== undefined && field !== 'wavelength' ? `${Number(wavelength.toFixed(3))} nm` : null, typeof rate === 'number' ? formatSI(rate, 'Hz', 3) : null].filter(Boolean).join(' · ')}
				</span>
				{pulses && (
					<span data-testid={`laser-mode-${id}`} title={MODE_TITLE[pulses.mode]} className={`whitespace-nowrap ${pulses.mode === 'external' ? 'text-busy' : 'text-ink'}`}>{MODE_SHORT[pulses.mode] ?? pulses.mode}</span>
				)}
				<button ref={panel.opener} type="button" aria-label="All settings of the laser" title="All settings of the laser" aria-expanded={panel.open} data-testid={`laser-more-${id}`}
					disabled={!c} className={`-mr-1 flex size-4 flex-none items-center justify-center rounded transition-colors hover:text-ink disabled:opacity-35 ${panel.open ? 'text-ink' : ''}`} onClick={panel.toggle}>
					<Icon name="more" size={12} />
				</button>
			</div>
			<div className="flex min-h-7 items-center gap-2">
				<EmissionButton c={c} can={showSwitch && has('set_on')} id={id} onClick={() => run('set_on', !c?.is_on)} />
				{field === 'wavelength' && <WavelengthInput c={c} can={has('set_wavelength')} id={id} run={run} />}
				{field === 'power' && c && hi !== undefined && hi > lo && has('set_power') && (
					<Slider value={c.target_power} min={lo} max={hi} label="Power" format={(v) => power(v, unit)} onCommit={(v) => run('set_power', v)} testId={`laser-slider-${id}`} className="w-28 min-w-0 flex-1" small />
				)}
				{/* a power that cannot change (the range is one value, or no set_power) is a reading, not a field */}
				{field !== 'power' ? null : c && (!has('set_power') || (c.power_min !== undefined && c.power_min === c.power_max)) ? (
					<span data-testid={`laser-power-${id}`} className="whitespace-nowrap text-sm tabular-nums" title="Set on the laser">{power(c.target_power, unit)}</span>
				) : (
					<Field value={c?.target_power} {...(unit === 'W' ? { unit: 'W' } : { format: (v: number) => v.toFixed(1), parse: Number, suffix: '%' })}
						onCommit={(v) => run('set_power', v)} label="Power" testId={`laser-power-${id}`} className="w-28 flex-none rounded-md" />
				)}
				{fire && c && (
					<Button data-testid={`laser-fire-${id}`} className="!h-7 flex-none !px-2.5" disabled={!c.is_on} onClick={() => void run('fire_burst')}
						title={!c.is_on ? 'Switch the output on first' : `Releases ${pulses!.burst!.size} pulse${pulses!.burst!.size === 1 ? '' : 's'}`}>
						Fire{pulses!.burst!.size > 1 ? ` ${pulses!.burst!.size}` : ''}
					</Button>
				)}
			</div>
			{panel.open && c && (
				<Flyout flyout={panel} title={label} extra={channelLabel(c) ? <span className="text-muted">{p.device}</span> : undefined} resizable={false} foldable={false} width={300} testId={`laser-panel-${id}`}>
					<LaserDetails c={c} has={has} run={run} id={id} withPower={field !== 'power'} withSwitch={!showSwitch} />
				</Flyout>
			)}
		</div>
	);
}

/** Emission: amber while the laser emits (a warning colour, not "all is well"); only the state where the driver cannot switch it. */
function EmissionButton({ c, can, id, onClick }: { c: LaserChannel | undefined; can: boolean; id: string; onClick: () => void }) {
	if (!can) return <span data-testid={`laser-state-${id}`} className={`w-9 flex-none text-center text-xs font-medium ${c?.is_on ? 'text-warn' : 'text-faint'}`}>{c ? (c.is_on ? 'on' : 'off') : ''}</span>;
	return (
		<Button data-testid={`laser-on-${id}`} aria-pressed={c?.is_on ?? false} disabled={!c} onClick={onClick}
			className={`!h-7 w-11 flex-none !px-0 ${c?.is_on ? '!bg-warn !text-white dark:!text-ground' : ''}`}
			title={c?.is_on ? 'The laser emits: switch it off' : 'The laser is off: switch emission on'}>
			{c?.is_on ? 'On' : 'Off'}
		</Button>
	);
}

/** The wavelength in the tile: typed for a tunable laser (`tuning`, `set_wavelength`), else what the laser has as a reading. */
function WavelengthInput({ c, can, id, run }: { c: LaserChannel | undefined; can: boolean; id: string; run: (action: string, ...args: unknown[]) => Promise<void> }) {
	const t = c?.tuning;
	if (t && can) {
		return <Field value={t.target_wavelength} format={nm} parse={Number} suffix="nm" label="Wavelength" testId={`laser-wavelength-input-${id}`} className="w-32 flex-none rounded-md" onCommit={(v) => run('set_wavelength', v)} />;
	}
	const v = t ? (t.actual_wavelength ?? t.target_wavelength) : c?.wavelength;
	return <span data-testid={`laser-wavelength-input-${id}`} className="whitespace-nowrap text-sm tabular-nums" title={t ? 'This laser cannot be tuned from here' : 'The wavelength of this laser is fixed'}>{v !== undefined ? `${Number(v.toFixed(3))} nm` : '—'}</span>;
}

/** The window behind "…": every field and action of the profile the laser has, nothing it lacks. */
function LaserDetails({ c, has, run, id, withPower, withSwitch }: { c: LaserChannel; has: (a: string) => boolean; run: (action: string, ...args: unknown[]) => Promise<void>; id: string; /** the tile shows something else: the power is set here */ withPower: boolean; /** the tile has no switch: it is here */ withSwitch: boolean }) {
	const p = c.pulses;
	const t = c.tuning;
	const readings: [string, ReactNode, string?][] = [];
	if (c.status) readings.push(['Status', <span className={c.status === 'ok' ? '' : 'text-warn'}>{c.status}</span>]);
	if (c.actual_power !== undefined) readings.push(['Output', c.actual_power === null ? '—' : formatSI(c.actual_power, 'W'), 'Measured at the output']);
	if (c.actual_current !== undefined) readings.push(['Current', c.actual_current === null ? '—' : formatSI(c.actual_current, 'A'), 'Diode or pump current']);
	if (c.temperature !== undefined) readings.push(['Temperature', c.temperature === null ? '—' : `${c.temperature.toFixed(1)} °C`]);
	if (c.wavelength !== undefined && !t) readings.push(['Wavelength', `${Number(c.wavelength.toFixed(3))} nm`]);
	if (c.is_interlock_ok !== undefined) readings.push(['Interlock', <span className={c.is_interlock_ok ? '' : 'text-warn'}>{c.is_interlock_ok ? 'closed' : 'open: the laser stays off'}</span>]);
	if (c.is_shutter_open !== undefined && !has('set_shutter')) readings.push(['Shutter', c.is_shutter_open ? 'open' : 'closed']);
	if (c.power_min !== undefined || c.power_max !== undefined) readings.push(['Power range', `${c.power_min !== undefined ? power(c.power_min, c.power_unit) : '…'} to ${c.power_max !== undefined ? power(c.power_max, c.power_unit) : '…'}`]);
	const row = (name: string, content: ReactNode, title?: string) => (
		<>
			<span className="text-xs text-muted" title={title}>{name}</span>
			<span className="min-w-0 tabular-nums">{content}</span>
		</>
	);
	return (
		<div className="flex flex-col gap-3 p-3 text-sm" data-testid={`laser-details-${id}`}>
			{withSwitch && has('set_on') && (
				<Section title="Emission">
					<span className="flex items-center gap-2">
						<EmissionButton c={c} can id={`panel-${id}`} onClick={() => void run('set_on', !c.is_on)} />
						<span className={`text-xs ${c.is_on ? 'text-warn' : 'text-muted'}`}>{c.is_on ? 'The laser emits' : 'The laser is off'}</span>
					</span>
				</Section>
			)}
			{withPower && has('set_power') && !(c.power_min !== undefined && c.power_min === c.power_max) && (
				<Section title="Power">
					<div className="flex items-center gap-2">
						{(c.power_max ?? (c.power_unit === '%' ? 100 : undefined)) !== undefined && (
							<Slider value={c.target_power} min={c.power_min ?? 0} max={c.power_max ?? 100} label="Power" format={(v) => power(v, c.power_unit)} onCommit={(v) => run('set_power', v)} testId={`laser-panel-slider-${id}`} className="min-w-0 flex-1" small />
						)}
						<Field value={c.target_power} {...(c.power_unit === 'W' ? { unit: 'W' } : { format: (v: number) => v.toFixed(1), parse: Number, suffix: '%' })}
							onCommit={(v) => run('set_power', v)} label="Power" testId={`laser-panel-power-${id}`} className="w-28 flex-none rounded-md" />
					</div>
				</Section>
			)}
			{c.is_shutter_open !== undefined && has('set_shutter') && (
				<Section title="Shutter">
					<Segmented label="Shutter" value={c.is_shutter_open ? 'open' : 'closed'} testId={`laser-shutter-${id}`}
						options={[{ value: 'closed', label: 'Closed' }, { value: 'open', label: 'Open' }]} onChange={(v) => void run('set_shutter', v === 'open')} />
				</Section>
			)}
			{p && (
				<Section title="Pulses">
					{p.modes.length > 1 && has('set_pulse_mode') ? (
						<Segmented label="Pulse mode" value={p.mode} testId={`laser-pulse-mode-${id}`} options={p.modes.map((m) => ({ value: m, label: MODE_LABEL[m] ?? m, title: m === 'external' ? 'On a trigger input' : m === 'burst' ? 'Only when fired' : 'Free running' }))}
							onChange={(m) => void run('set_pulse_mode', m)} />
					) : null}
					<div className="grid grid-cols-[auto_1fr] items-center gap-x-4 gap-y-2">
						{!(p.modes.length > 1 && has('set_pulse_mode')) && row('Mode', MODE_LABEL[p.mode] ?? p.mode)}
						{row('Rate', p.repetition_rate === null ? '—' : formatSI(p.repetition_rate, 'Hz', 4), 'Pulses per second leaving the laser (after the divider)')}
						{p.divider !== undefined && row('Divider', has('set_divider')
							? <Field value={p.divider} format={String} parse={Number} label="Divider" testId={`laser-divider-${id}`} className="w-full rounded-md" onCommit={(v) => run('set_divider', v)} />
							: p.divider, 'The pulse picker passes every n-th pulse')}
						{p.pulse_energy !== undefined && row('Pulse energy', p.pulse_energy === null ? '—' : formatSI(p.pulse_energy, 'J'))}
						{p.burst && row('Burst', (
							<span className="flex items-center gap-2">
								{has('set_burst_size') ? (
									<Field value={p.burst.size} format={String} parse={Number} label="Pulses per burst" suffix="pulses" testId={`laser-burst-size-${id}`} className="min-w-0 flex-1 rounded-md" onCommit={(v) => run('set_burst_size', v)} />
								) : <span className="flex-1">{p.burst.size} pulses</span>}
								{has('fire_burst') && (
									<Button data-testid={`laser-panel-fire-${id}`} className="!h-7 flex-none" disabled={p.mode !== 'burst' || !c.is_on} onClick={() => void run('fire_burst')}
										title={p.mode !== 'burst' ? 'Fires only in burst mode' : !c.is_on ? 'Switch emission on first' : `Releases ${p.burst.size} pulse${p.burst.size === 1 ? '' : 's'}`}>
										Fire
									</Button>
								)}
							</span>
						), p.burst.size_max !== undefined ? `Pulses per fire, at most ${p.burst.size_max}` : 'Pulses per fire')}
					</div>
				</Section>
			)}
			{t && (
				<Section title="Wavelength">
					<div className="grid grid-cols-[auto_1fr] items-center gap-x-4 gap-y-2">
						{row('Target', has('set_wavelength')
							? <Field value={t.target_wavelength} format={nm} parse={Number} suffix="nm" label="Wavelength" testId={`laser-wavelength-${id}`} className="w-full rounded-md" onCommit={(v) => run('set_wavelength', v)} />
							: `${nm(t.target_wavelength)} nm`, `${nm(t.wavelength_min)} to ${nm(t.wavelength_max)} nm`)}
						{row('Actual', t.actual_wavelength === null ? '—' : `${nm(t.actual_wavelength)} nm`, 'What the laser measures')}
					</div>
				</Section>
			)}
			{readings.length > 0 && (
				<div className="grid grid-cols-[auto_1fr] items-center gap-x-4 gap-y-1.5 border-t border-line pt-3 first:border-t-0 first:pt-0">
					{readings.map(([name, value, title]) => <span key={name} className="contents">{row(name, value, title)}</span>)}
				</div>
			)}
		</div>
	);
}

function Section({ title, children }: { title: string; children: ReactNode }) {
	return (
		<div className="flex flex-col gap-1.5">
			<span className="text-xs font-medium text-muted">{title}</span>
			{children}
		</div>
	);
}
