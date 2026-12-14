/**
 * The widget SDK: what a runtime widget (widgets/*.tsx in the workspace, or shipped by a device package) imports from "@laborchestra/widget".
 * Small on purpose and stable: it is the contract with code that is not in this repository. Additions only within a major version.
 * (gen-shims.mjs reads the exported names from here: only `export const|function|class` at the start of a line.)
 */
import { useEffect, useMemo, useState } from 'react';
import { useRun } from './compact';
import { SdkFlyout as FlyoutImpl, useSdkFlyout as useFlyoutImpl, useWidgetSetting as useWidgetSettingImpl } from './sdkControls';
import { Button as ButtonImpl, ErrorText as ErrorTextImpl, Field as FieldImpl, Segmented as SegmentedImpl, Slider as SliderImpl, StatusDot as StatusDotImpl, Tile as TileImpl } from './ui';
import type { FlyoutHandle } from './FloatingPanel';
import { formatNumber as formatNumberImpl, formatSI as formatSIImpl, parseFrequency as parseFrequencyImpl, parseSI as parseSIImpl, unitFor as unitForImpl } from './format';
import { StartStop as StartStopImpl } from './StartStop';
import { callAction as callActionImpl, DeviceInfo, RecordingStatus, useDeviceInfo, useStoreSelect } from './store';
import { StreamFrame, subscribeStream } from './stream';

import type { PropSpec } from './settings';

export type { DeviceInfo, FlyoutHandle, PropSpec, RecordingStatus, StreamFrame };

/** The status of a device (see the type file for what each means); later versions may add values. */
export type DeviceStatus = 'ready' | 'degraded' | 'starting' | 'reconnecting' | 'offline' | 'error' | 'stopped' | 'waiting' | (string & {});

/** What a widget gets from the host as props: the widget instance's id, the device it is placed for, that device's current info, and its props. */
export type WidgetProps = { id: string; device: string; info: DeviceInfo; props: Record<string, unknown> };

/** What a widget module exports as `meta`, so that the picker knows it. */
export type WidgetMeta = {
	title: string;
	/** One line for the picker: what the widget is for. */
	description?: string;
	/** "main" fills a pane; "S" and "M" are the two heights of the strip. */
	size: 'main' | 'S' | 'M';
	/** The device profile the widget is for (e.g. "pressure_sensor"); without one it can be placed for any device. */
	profile?: string;
	/** The driver (or drivers) the widget is for: its name as in devices.json ("thorlabs_elliptec") or its class ("ThorlabsElliptec"); for a Python
	 * file of the workspace, its Device class. The picker lists it with those devices only. */
	driver?: string | string[];
	/** False for a widget that shows no device. */
	needsDevice?: boolean;
	/** The settings of an instance, edited in the widget's settings dialog . They arrive in the widget's `props`. */
	props?: PropSpec[];
};

export type Device = {
	id: string;
	status: DeviceStatus;
	error: string | null;
	/** `status` is ready or degraded: its values are current and it takes actions. */
	ready: boolean;
	/** The live state, a plain object; with a profile, only that profile's part. */
	state: Record<string, any>;
	/** Units of state fields by path, e.g. "channels.*.pressure": "mbar"; with a profile, paths within its part. */
	units: Record<string, string>;
	/** The profiles the device conforms to ("pressure_sensor"). */
	profiles: string[];
	/** The names of its actions, e.g. to leave out a button for an optional one. */
	actions: string[];
	/** Calls an action of the device and resolves when it has finished (its effects are in `state` by then). Rejects with the device's error. The same
	 * function at every render. */
	action: (name: string, ...args: unknown[]) => Promise<unknown>;
	/** Calls an action of one channel: the channel (its index or name) apart from the other arguments. The same function at every render. */
	channelAction: (channel: number | string, name: string, ...args: unknown[]) => Promise<unknown>;
};

// one function per device (and part), so that `action` can go into the dependencies of an effect
const actionFns = new Map<string, Device['action']>();
function actionOf(id: string, at?: string): Device['action'] {
	const key = at ? `${id}|${at}` : id;
	let fn = actionFns.get(key);
	if (!fn) actionFns.set(key, (fn = (name, ...args) => callActionImpl(id, at ? `${at}.${name}` : name, args)));
	return fn;
}
const channelActionFns = new Map<string, Device['channelAction']>();
function channelActionOf(id: string, at?: string): Device['channelAction'] {
	const key = at ? `${id}|${at}` : id;
	let fn = channelActionFns.get(key);
	if (!fn) channelActionFns.set(key, (fn = (channel, name, ...args) => callActionImpl(id, at ? `${at}.${name}` : name, args, channel)));
	return fn;
}

function toDevice(id: string, info: DeviceInfo, profile?: string): Device {
	// a profile of a part (the generator of an oscilloscope: "generator") is read there: its state, its units without the prefix, its actions
	// by their own names (set_frequency for generator.set_frequency)
	const at = profile ? info.schema?.profiles?.find((p) => p.name === profile)?.at ?? undefined : undefined;
	const state = (info.state ?? {}) as Record<string, any>;
	const units = info.schema?.units ?? {};
	const names = info.schema?.actions?.map((a) => a.name) ?? [];
	return {
		id,
		status: info.status,
		error: info.error,
		ready: info.status === 'ready' || info.status === 'degraded',
		state: at ? ((state[at] as Record<string, any> | null) ?? {}) : state,
		units: at ? Object.fromEntries(Object.entries(units).filter(([path]) => path.startsWith(`${at}.`)).map(([path, unit]) => [path.slice(at.length + 1), unit])) : units,
		profiles: info.schema?.profiles?.map((p) => p.name) ?? [],
		actions: at ? names.filter((n) => n.startsWith(`${at}.`)).map((n) => n.slice(at.length + 1)) : names,
		action: actionOf(id, at),
		channelAction: channelActionOf(id, at),
	};
}

/** A device of the lab by id: its status, live state and actions. undefined while the device does not exist (yet). With `profile`, `state`, `units`
 * and the actions are those of the part of the device that has the profile (an oscilloscope's frequency generator: `action('set_frequency', ...)`
 * calls `generator.set_frequency`), or of the device where it has the profile itself. */
export function useDevice(id: string, profile?: string): Device | undefined {
	const info = useDeviceInfo(id);
	return useMemo(() => (info ? toDevice(id, info, profile) : undefined), [id, info, profile]);
}

const deviceCache = new WeakMap<DeviceInfo, Device>();

/** All devices by id, in the same shape as `useDevice`. Renders at every change of any device. */
export function useDevices(): Record<string, Device> {
	const devices = useStoreSelect((s) => s.devices);
	return useMemo(
		() =>
			Object.fromEntries(
				Object.entries(devices).map(([id, info]) => {
					let device = deviceCache.get(info);
					if (!device) deviceCache.set(info, (device = toDevice(id, info)));
					return [id, device];
				}),
			),
		[devices],
	);
}

/** @deprecated `useDevice(id).action`, or `useAction(id)` for a button. Kept for widgets written before. */
export function callAction(device: string, name: string, ...args: unknown[]): Promise<unknown> {
	return callActionImpl(device, name, args);
}

/** The recording of the whole server. */
export function useRecording(): RecordingStatus {
	return useStoreSelect((s) => s.recording);
}

/** The newest frame of a stream of a device (e.g. the oscilloscope's "display"), or null. Re-subscribes when the parameters change. */
export function useStream(device: string, stream: string, params: Record<string, unknown> = {}): StreamFrame | null {
	const [frame, setFrame] = useState<StreamFrame | null>(null);
	const key = JSON.stringify(params);
	useEffect(() => {
		const subscription = subscribeStream(device, stream, JSON.parse(key), setFrame);
		return () => subscription.close();
	}, [device, stream, key]);
	return frame;
}

/** Runs actions of a device (with `channel`, of that channel) and remembers the last failure: `const { run, error } = useAction("rf")`. `run` never rejects: a failure goes to `error`. */
export function useAction(device: string, channel?: number | string): { run: (action: string, ...args: unknown[]) => Promise<void>; error: string | null } {
	return useRun(device, channel);
}

/** Start/Stop of a device with the actions `start` and `stop` and the state field `is_running`, as on the oscilloscope and the camera. A device
 * that has `record_data` in its state (they do) gets the switch beside it that leaves its data out of recordings. Fills its width. */
export function StartStop({ device, testId }: { device: string; testId?: string }) {
	const info = useDeviceInfo(device);
	const recording = useStoreSelect((s) => s.recording.active === true);
	return <StartStopImpl recording={recording} state={(info?.state ?? {}) as Record<string, unknown>} ready={info?.status === 'ready' || info?.status === 'degraded'}
		call={(name, ...args) => callActionImpl(device, name, args)} testId={testId ?? `${device}-start`} recordTestId={`${testId ?? `${device}-start`}-record`} />;
}

/** A window of the widget instance that floats over the page (as the camera window and the turbo pump's panel). `name` only when the widget has more than one. See `Flyout`. */
export function useFlyout(name?: string): FlyoutHandle {
	return useFlyoutImpl(name);
}

/** The window of `useFlyout`: moved by its title, folded, resized at its corner (unless `resizable={false}`), pinned. Render it only while `flyout.open`. */
export const Flyout = FlyoutImpl;

/** A setting of this widget instance that the widget changes itself (a step size): saved in the view for every client. `const [step, setStep] = useWidgetSetting('step', 1)`. */
export function useWidgetSetting<T>(name: string, fallback: T): [T, (value: T) => void] {
	return useWidgetSettingImpl(name, fallback);
}

/** The dashboard's own controls (the same components it uses itself), so that widgets look like the rest and follow its updates. Plain <input>, <select>,
 * <textarea> and checkboxes need none: they have the dashboard's look inside a widget (tokens.css) and React's usual events. */
/** A button: variant "default", "primary" (the main action), "ghost" (quiet), "danger". */
export const Button = ButtonImpl;
/** A row of choices of which one is active; with a `value` that is none of them, a row of preset buttons. */
export const Segmented = SegmentedImpl;
/** A slider; `onCommit` when it is let go. */
export const Slider = SliderImpl;
/** A state as a dot and a word: good, warn, bad, busy, muted, off. */
export const StatusDot = StatusDotImpl;
/** A message in the colour of errors (a failed action). */
export const ErrorText = ErrorTextImpl;

/** A small card with a label: the look of the compact widgets. */
export const Tile = TileImpl;
/** A number the user can type; applies on Enter or when leaving the field. */
export const NumberField = FieldImpl;
/** formatSI(1.5e6, "Hz") = "1.5 MHz", formatSI(2e-4, "s") = "200 µs" */
export const formatSI = formatSIImpl;
/** A number without a unit: 12.346, 3.2e-7 */
export const formatNumber = formatNumberImpl;
/** parseSI("1.5 MHz", "Hz") = 1.5e6; NaN if it is not a number */
export const parseSI = parseSIImpl;
/** parseSI(text, "Hz") */
export const parseFrequency = parseFrequencyImpl;
/** The unit of a state field from `units`: unitFor(d.units, "channels.0.pressure") = "mbar" */
export const unitFor = unitForImpl;
