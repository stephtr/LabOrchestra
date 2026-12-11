/**
 * The widget SDK: what a runtime widget (widgets/*.tsx in the workspace, or shipped by a device package) imports from "@laborchestra/widget".
 * Small on purpose and stable: it is the contract with code that is not in this repository. Additions only within a major version.
 * (gen-shims.mjs reads the exported names from here: only `export const|function|class` at the start of a line.)
 */
import { useEffect, useState } from 'react';
import { useRun } from './compact';
import { useWidgetSetting as useWidgetSettingImpl } from './sdkControls';
import { Button as ButtonImpl, Checkbox as CheckboxImpl, ErrorText as ErrorTextImpl, Field as FieldImpl, Input as InputImpl, Segmented as SegmentedImpl, Select as SelectImpl, Slider as SliderImpl, StatusDot as StatusDotImpl, Tile as TileImpl } from './ui';
import { Flyout as FlyoutImpl, type FlyoutHandle, useFlyout as useFlyoutImpl } from './FloatingPanel';
import { formatNumber as formatNumberImpl, formatSI as formatSIImpl, parseFrequency as parseFrequencyImpl, unitFor as unitForImpl } from './format';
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
	/** False for a widget that shows no device. */
	needsDevice?: boolean;
	/** The settings of an instance, edited in the widget's settings dialog . They arrive in the widget's `props`. */
	props?: PropSpec[];
};

export type Device = {
	id: string;
	status: string;
	error: string | null;
	/** The live state, a plain object. */
	state: Record<string, any>;
	/** Units of state fields by path, e.g. "channels.*.pressure": "mbar". */
	units: Record<string, string>;
	/** Calls an action of the device and resolves when it has finished (its effects are in `state` by then). Rejects with the device's error. */
	action: (name: string, ...args: unknown[]) => Promise<unknown>;
};

/** A device of the lab by id: its status, live state and actions. undefined while the device does not exist (yet). */
export function useDevice(id: string): Device | undefined {
	const info = useDeviceInfo(id);
	if (!info) return undefined;
	return {
		id,
		status: info.status,
		error: info.error,
		state: (info.state ?? {}) as Record<string, any>,
		units: info.schema?.units ?? {},
		action: (name, ...args) => callActionImpl(id, name, args),
	};
}

/** All devices by id. */
export function useDevices(): Record<string, DeviceInfo> {
	return useStoreSelect((s) => s.devices);
}

/** Calls an action of a device (like `useDevice(id).action`, for use outside of components). */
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

/** Runs actions of a device and remembers the last failure: `const { run, error } = useAction("rf")`. `run` never rejects: a failure goes to `error`. */
export function useAction(device: string): { run: (action: string, ...args: unknown[]) => Promise<void>; error: string | null } {
	return useRun(device);
}

/** Start/Stop of a device with the actions `start` and `stop` and the state field `running`, as on the oscilloscope and the camera. A device
 * that has `record_data` in its state (they do) gets the switch beside it that leaves its data out of recordings. Fills its width. */
export function StartStop({ device, testId }: { device: string; testId?: string }) {
	const info = useDeviceInfo(device);
	const recording = useStoreSelect((s) => s.recording.active === true);
	return <StartStopImpl recording={recording} state={(info?.state ?? {}) as Record<string, unknown>} ready={info?.status === 'ready' || info?.status === 'degraded'}
		call={(name, ...args) => callActionImpl(device, name, args)} testId={testId ?? `${device}-start`} recordTestId={`${testId ?? `${device}-start`}-record`} />;
}

/** A window of a widget that floats over the page (as the camera window and the turbo pump's panel): `key` is the widget instance's id. See `Flyout`. */
export function useFlyout(key: string): FlyoutHandle {
	return useFlyoutImpl(key);
}

/** The window of `useFlyout`: moved by its title, folded, resized at its corner (unless `resizable={false}`), pinned. Render it only while `flyout.open`. */
export const Flyout = FlyoutImpl;

/** A setting of this widget instance that the widget changes itself (a step size): saved in the view for every client. `const [step, setStep] = useWidgetSetting('step', 1)`. */
export function useWidgetSetting<T>(name: string, fallback: T): [T, (value: T) => void] {
	return useWidgetSettingImpl(name, fallback);
}

/** The dashboard's own controls (the same components it uses itself), so that widgets look like the rest and follow its updates. */
/** A button: variant "default", "primary" (the main action), "ghost" (quiet), "danger". */
export const Button = ButtonImpl;
/** A text or number field (the attributes of an input). */
export const TextInput = InputImpl;
/** A select (its options as children). */
export const Select = SelectImpl;
/** A row of choices of which one is active; with a `value` that is none of them, a row of preset buttons. */
export const Segmented = SegmentedImpl;
export const Checkbox = CheckboxImpl;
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
/** 1.5e6 -> "1.5 MHz" */
export const formatSI = formatSIImpl;
export const formatNumber = formatNumberImpl;
export const parseFrequency = parseFrequencyImpl;
export const unitFor = unitForImpl;
