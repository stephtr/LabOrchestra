import type { ComponentType } from 'react';
import { DeviceCard } from './DeviceCard';
import { StatusBadge, type IconName } from './ui';
import { channelLabel, formatNumber, unitFor } from './format';
import { ButtonWidget, NumberWidget, ValueWidget } from './generic';
import { FrequencyWidget, PolarimeterWidget, PressureWidget, RecordingWidget, TurboPumpWidget } from './compact';
import { WidgetWindow } from './WidgetWindow';
import { JogPadWidget, JogTile, JogWindowStatus } from './JogPad';
import { JogPadSettings } from './JogPadSettings';
import { LaserWidget } from './LaserWidget';
import type { WidgetInstance } from './layout';
import { WidgetInstanceContext } from './sdkControls';
import { CameraWidget } from './CameraWidget';
import { OscilloscopeWidget } from './OscilloscopeWidget';
import { TraceWidget } from './TraceWidget';
import type { DeviceInfo } from './store';
import type { PropSpec } from './settings';
import { PresetWidget } from './PresetWidget';
import { RuntimeWidget, runtimeWidgets, useRuntimeWidgets, widgetReport, WidgetBoundary } from './runtimeWidgets';
import { CopyForAi } from './CopyForAi';

/**
 * The kinds of widget the client knows. A widget either fills a pane ("main") or sits in the strip as a compact widget of fixed height:
 * "S" is one row, "M" two rows. Compact widgets may also be shown in a pane; main widgets do not fit the strip.
 */
export type WidgetSize = 'main' | 'S' | 'M';
export type WidgetProps = { id: string; device: string; info: DeviceInfo; props: Record<string, unknown> };
export type WidgetDef = {
	type: string;
	title: string;
	size: WidgetSize;
	/** Whether the widget can show this device. */
	accepts: (info: DeviceInfo) => boolean;
	/** The settings of an instance: what the settings dialog offers (a widget without any has no settings button). */
	props?: PropSpec[];
	/** A dialog of its own for the settings of an instance, instead of the form made from `props`. */
	settings?: ComponentType<{ instance: WidgetInstance; onSave: (props: Record<string, unknown>) => void; onClose: () => void }>;
	/** Width in pixels in the strip (default: as wide as it is). */
	width?: number;
	/** One line for the picker: what the widget is for. */
	description?: string;
	/** Fits every device: the picker lists it once and asks for the device. */
	generic?: boolean;
	/** The user chooses a state field and/or an action in a form before the widget is added. */
	configure?: boolean;
	/** False for widgets of the whole server (recording): no device is chosen. */
	needsDevice?: boolean;
	/** The widget shows by itself which of its devices are offline (it uses several), so the dashboard does not cover it when its own is. */
	showsOffline?: boolean;
	/**
	 * Offer the widget also as a small tile (type `<type>_window`, size S) that opens it in a window over the page (`WidgetWindow`): its own props, settings and
	 * own props are the tile's. `status` is the line of the tile (default: recording, running/stopped, moving or the device's status, from the profiles' fields).
	 */
	window?: { status?: ComponentType<WidgetProps>; icon?: IconName; defaultSize?: { width: number; height: number }; description?: string };
	/** What the picker offers for a device: one instance per channel (props {channel}); default one instance without props. */
	variants?: (info: DeviceInfo) => { label: string; props?: Record<string, unknown> }[];
	component: ComponentType<WidgetProps>;
};

function Summary({ device, info, props }: WidgetProps) {
	const state = info.state ?? {};
	const numbers = Object.entries(state)
		.filter(([, v]) => typeof v === 'number')
		.slice(0, 3) as [string, number][];
	return (
		<div className="flex h-full flex-col justify-center gap-0.5 rounded-lg border border-line bg-panel px-3" data-testid={`summary-${device}`}>
			<div className="flex items-center justify-between gap-3 text-xs leading-4">
				<span className="text-muted">{device}</span>
				<StatusBadge status={info.status} />
			</div>
			<div className="flex min-h-7 items-center gap-3 whitespace-nowrap text-sm">
				{numbers.length === 0 && <span className="text-faint">—</span>}
				{numbers.map(([key, value]) => (
					<span key={key} className="tabular-nums">
						<span className="text-xs text-faint">{key.replaceAll('_', ' ')}</span> {formatNumber(value)}
						{unitFor(info.schema?.units, key) && <span className="ml-0.5 text-xs text-faint">{unitFor(info.schema?.units, key)}</span>}
					</span>
				))}
			</div>
		</div>
	);
}

import { runsDriver } from './driverKey';

/** Whether a device takes actions (the server's rule, `DeviceRegistry.IsUp`): ready or degraded. Starting, reconnecting, offline, in error or stopped it refuses them. */
export const isUp = (status: string | undefined) => status === 'ready' || status === 'degraded';

const hasProfile = (info: DeviceInfo, name: string) => info.schema?.profiles?.some((p) => p.name === name) ?? false;

/** The part of the device that has a profile (its mount: `generator` of an oscilloscope), or undefined where the device itself has it. */
export const profileAt = (info: DeviceInfo, name: string): string | undefined => info.schema?.profiles?.find((p) => p.name === name)?.at ?? undefined;

/** The part of a device's state that belongs to a profile: at the top, or under the key the profile is mounted at. */
export function profileState(info: DeviceInfo, name: string): Record<string, unknown> {
	const at = profileAt(info, name);
	const state = info.state ?? {};
	return at ? ((state[at] as Record<string, unknown> | null) ?? {}) : state;
}

const perChannel = (profile?: string) => (info: DeviceInfo) => {
	const channels = (profile ? profileState(info, profile) : info.state ?? {}).channels;
	return Array.isArray(channels) && channels.length > 0 ? channels.map((c, i) => ({ label: channelLabel(c) ?? `Channel ${i}`, props: { channel: i } })) : [{ label: 'channel 0', props: { channel: 0 } }];
};

const definitions: WidgetDef[] = [
	{ type: 'oscilloscope', description: 'Spectrum or time trace with the controls of the instrument', title: 'Oscilloscope', size: 'main', props: [{ name: 'frequency_offset', label: 'Frequency offset', type: 'number', unit: 'Hz', default: 0, help: 'Subtracted from the frequencies of the spectrum, for example for a heterodyne detection: with 5 MHz, a signal measured at 6 MHz is shown at 1 MHz. Only the labels change; the recording keeps the measured frequencies.' }], accepts: (i) => i.schema?.widget === 'oscilloscope', component: ({ id, device, info, props }) => <OscilloscopeWidget id={device} instanceId={id} info={info} frequencyOffset={typeof props.frequency_offset === 'number' ? props.frequency_offset : 0} props={props} /> },
	{ type: 'camera', description: 'The picture of a camera: raw, average, differential or against a reference; start, exposure, zoom, all features', title: 'Camera', size: 'main', accepts: (i) => hasProfile(i, 'camera'), window: { icon: 'camera', description: 'A camera as a small tile; a click shows its picture in a window that can be moved, folded, resized and pinned' }, component: ({ id, device, info, props }) => <CameraWidget id={device} instanceId={id} info={info} pinned={Array.isArray(props.pinned) ? props.pinned.filter((p): p is string => typeof p === 'string') : []} props={props} /> },
	{ type: 'device_card', description: 'Everything a device has: state, actions and log', generic: true, title: 'Device card', size: 'main', accepts: () => true, component: ({ device, info }) => <DeviceCard id={device} info={info} /> },
	{ type: 'pressure', description: 'Pressure of one gauge', title: 'Pressure', size: 'S', props: [{ name: 'channel', label: 'Channel', type: 'integer', min: 0, default: 0 }], accepts: (i) => hasProfile(i, 'pressure_sensor'), variants: perChannel('pressure_sensor'), component: PressureWidget },
	{ type: 'turbo_pump', description: 'State and speed of a pump; click for the controls', title: 'Turbo pump', size: 'S', props: [{ name: 'channel', label: 'Channel', type: 'integer', min: 0, default: 0 }], accepts: (i) => hasProfile(i, 'turbo_pump'), variants: perChannel('turbo_pump'), component: TurboPumpWidget },
	{ type: 'positioner', description: 'One channel of a stage: its position to type, a step with a click, held it moves', title: 'Stage', size: 'S', props: [{ name: 'channel', label: 'Channel', type: 'integer', min: 0, default: 0 }], accepts: (i) => hasProfile(i, 'positioner'), variants: perChannel('positioner'), component: JogTile },
	{ type: 'jog_pad', description: 'Arrow buttons that move stages: pads and single axes in groups, held to move; keyboard and gamepad', title: 'Stage control', size: 'main', settings: JogPadSettings, showsOffline: true, window: { status: JogWindowStatus, icon: 'move', defaultSize: { width: 440, height: 520 }, description: 'Where a stage is, as a small tile; a click opens the stage control in a window' }, accepts: (i) => hasProfile(i, 'positioner'), component: JogPadWidget },
	{ type: 'frequency', description: 'Frequency of an output, and whether it is on', title: 'Frequency', size: 'S', props: [{ name: 'channel', label: 'Channel', type: 'integer', min: 0, default: 0 }, { name: 'offset', label: 'Offset', type: 'number', unit: 'Hz', default: 0, help: 'The tile shows and takes the frequency relative to this one (Δ before it), for a detuning from a resonance or a reference: with 4.6 GHz, typing 2 MHz sets 4.602 GHz. The absolute frequency is in its tooltip; recordings keep the absolute frequency.' }, { name: 'switch', label: 'On/off switch', type: 'boolean', default: true, help: 'A button that switches the output on and off. Without it the tile only says whether the output is on (where one click must not put power on what is connected).' }], accepts: (i) => hasProfile(i, 'frequency_generator'), variants: perChannel('frequency_generator'), component: FrequencyWidget },
	{ type: 'laser', description: 'A laser line: emission on/off and its power; pulses, bursts, tuning and readings behind …', title: 'Laser', size: 'S', props: [{ name: 'channel', label: 'Channel', type: 'integer', min: 0, default: 0 }, { name: 'switch', label: 'On/off switch', type: 'boolean', default: true, help: 'The button that switches emission. Without it the tile only says whether the laser is on, and the switch is in the window behind ….' }, { name: 'field', label: 'In the tile', type: 'select', options: ['power', 'wavelength', 'nothing'], default: 'power', help: 'What the tile sets: the power (with a slider), the wavelength (of a tunable laser; a fixed one is shown), or nothing (a pulsed laser whose power is set on the laser). The rest stays behind ….' }], accepts: (i) => hasProfile(i, 'laser'), variants: perChannel('laser'), component: LaserWidget },
	{ type: 'polarimeter', description: 'Polarization and power', title: 'Polarization', size: 'S', accepts: (i) => hasProfile(i, 'polarimeter'), component: PolarimeterWidget },
	{ type: 'recording', description: 'Start and stop recordings, take snapshots', title: 'Recording', size: 'S', needsDevice: false, accepts: () => false, component: RecordingWidget },
	{ type: 'procedure', description: 'Runs a procedure: one click repeats the last preset, the arrow chooses another or changes the parameters; shows the progress', title: 'Procedure', size: 'S', needsDevice: false, accepts: () => false, props: [{ name: 'procedure', label: 'Procedure', type: 'text' }], component: PresetWidget },
	{ type: 'value', description: 'Shows one value of a device', generic: true, title: 'Value', size: 'S', props: [{ name: 'path', label: 'State field', type: 'text' }], configure: true, accepts: () => true, component: ValueWidget },
	{ type: 'number', description: 'A number to type, sent with an action', generic: true, title: 'Number', size: 'S', props: [{ name: 'path', label: 'State field', type: 'text' }, { name: 'action', label: 'Action', type: 'text' }, { name: 'channel', label: 'Channel (for actions that take one)', type: 'integer', min: 0 }], configure: true, accepts: () => true, component: NumberWidget },
	{ type: 'button', description: 'Runs an action', generic: true, title: 'Button', size: 'S', props: [{ name: 'action', label: 'Action', type: 'text' }, { name: 'confirm', label: 'Ask before running', type: 'boolean' }], configure: true, accepts: () => true, component: ButtonWidget },
	{ type: 'trace', generic: true, description: 'A value over the last hours: now, change per hour, min and max, and its curve', title: 'Trace', size: 'M', width: 320, configure: true, props: [{ name: 'path', label: 'State field', type: 'text' }, { name: 'range', label: 'Time range', type: 'select', options: ['1h', '6h', '24h', '7d'], default: '6h' }, { name: 'scale', label: 'Scale', type: 'select', options: ['linear', 'log'], default: 'linear', help: 'Log suits pressures that change by orders of magnitude' }], accepts: (i) => Object.keys(i.state ?? {}).length > 0, component: TraceWidget },
	{ type: 'summary', description: 'Status and the first values of a device', generic: true, title: 'Summary', size: 'S', accepts: () => true, component: Summary },
];

/** A definition with `window`, as a small tile that opens it in a window; listed right after it. */
function windowDef(def: WidgetDef): WidgetDef {
	return {
		type: `${def.type}_window`,
		title: `${def.title} window`,
		size: 'S',
		accepts: def.accepts,
		props: def.props,
		settings: def.settings,
		showsOffline: def.showsOffline,
		variants: def.variants,
		description: def.window?.description ?? `${def.description ?? def.title}, as a small tile that opens it in a window`,
		component: (p) => <WidgetWindow def={def} {...p} />,
	};
}
const builtIn = definitions.flatMap((d) => (d.window ? [d, windowDef(d)] : [d]));

/** A widget of the workspace (widgets/<name>.tsx) as an entry of the registry: its type is "ws:<name>". */
const runtimeDefs = new WeakMap<RuntimeWidget, WidgetDef>();

/** One definition per loaded version: a new component function on every call would make React remount the widget at every render. */
function runtimeDef(w: RuntimeWidget): WidgetDef {
	let def = runtimeDefs.get(w);
	if (!def) runtimeDefs.set(w, (def = makeRuntimeDef(w)));
	return def;
}

function makeRuntimeDef(w: RuntimeWidget): WidgetDef {
	const meta = w.module?.meta;
	const Module = w.module?.component;
	return {
		type: w.name,
		title: meta?.title ?? w.name,
		size: meta?.size ?? 'S',
		needsDevice: meta?.needsDevice,
		props: meta?.props,
		generic: !meta?.profile && !meta?.driver && meta?.needsDevice !== false,
		description: w.error ? 'Has an error' : meta?.description,
		accepts: (info) => (!meta?.profile || hasProfile(info, meta.profile)) && (!meta?.driver || runsDriver(info, meta.driver)),
		// a widget of a profile or driver with channels and a `channel` prop: one entry per channel in the picker, as the built-in ones
		variants: (meta?.profile || meta?.driver) && meta.props?.some((p) => p.name === 'channel') ? perChannel(meta.profile) : undefined,
		component: (props) =>
			Module ? (
				<WidgetBoundary key={w.version} name={w.name.replace(/^\w+:/, '')} fullName={w.name}>
					<WidgetInstanceContext.Provider value={{ id: props.id, props: props.props }}>
					{meta?.size === 'main' ? (
						// lo-widget: plain form elements inside have the dashboard's look (tokens.css)
						<div className="lo-widget contents">
							<Module {...props} />
						</div>
					) : (
						// a compact widget has the height of its slot (S 60 px, M 128 px), whatever its own classes say, and nothing spills out of it: a widget
						// that sets its own height would leave a gap or cover the next row
						<div className="lo-widget h-full w-full overflow-hidden rounded-lg [&>*]:!h-full">
							<Module {...props} />
						</div>
					)}
					</WidgetInstanceContext.Provider>
				</WidgetBoundary>
			) : (
				<div className="flex h-full flex-col overflow-auto rounded-lg border border-bad/40 bg-bad/10 p-2">
					<div data-testid={`widget-error-${w.name.replace(/^\w+:/, '')}`} className="whitespace-pre-wrap font-mono text-xs text-bad">{w.error}</div>
					<CopyForAi testId={`copy-ai-widget-${w.name.replace(/^\w+:/, '')}`} className="mt-1 self-start" report={() => widgetReport(w.name, 'could not be built', w.error ?? '')} />
				</div>
			),
	};
}

/** The widgets that can be placed: the built-in ones and those of the workspace. */
export function allWidgetDefs(): WidgetDef[] {
	return [...builtIn, ...Object.values(runtimeWidgets().widgets).map(runtimeDef)];
}

/** Like allWidgetDefs, for components: they render again when a widget is built or changed. */
export function useWidgetDefs(): WidgetDef[] {
	useRuntimeWidgets();
	return allWidgetDefs();
}

export const widgetDef = (type: string) => allWidgetDefs().find((d) => d.type === type);

/** Whether the workspace's widgets have been listed yet (before that "ws:..." is not unknown, just not here yet). */
export const runtimeWidgetsReady = () => runtimeWidgets().ready;

/** Pixel height of a compact widget: two sizes, so that the strip stays tidy. */
export const COMPACT_HEIGHT: Record<'S' | 'M', number> = { S: 60, M: 128 };
