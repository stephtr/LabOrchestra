// Types of the widget SDK, for your editor. Kept next to your widgets by LabOrchestra; the real module is provided by the page.
declare module '@laborchestra/widget' {
	import type { ReactNode } from 'react';

	/** The status of a device: `ready` (its values are current), `degraded` (running, with a problem), `starting`, `reconnecting` (the worker lost the server
	 * for a moment), `offline` (the instrument cannot be reached: the last values are kept, actions are refused; it tries again by itself), `error` (it failed
	 * and starts again after a pause; `error` says why), `stopped`, `waiting` (for the editor, `laborchestra dev`, or for the worker of a remote device). Later versions may add values. */
	export type DeviceStatus = 'ready' | 'degraded' | 'starting' | 'reconnecting' | 'offline' | 'error' | 'stopped' | 'waiting' | (string & {});

	/** @deprecated what the dashboard knows of a device; use `useDevice(device)` instead of the `info` prop. */
	export type DeviceInfo = {
		status: DeviceStatus;
		error: string | null;
		schema: { id: string; class: string; units?: Record<string, string>; actions: { name: string; doc: string | null; params: { name: string; type: string; default: unknown; required: boolean }[] }[] } | null;
		state: Record<string, unknown> | null;
	};
	/** The recording of the whole server: whether one runs, its name, since when, who started it, its tags. */
	export type RecordingStatus = { active: boolean; name?: string; start_time?: string; elapsed_s?: number; events?: number; /** who started it: ui, script, run:<id>, ... */ started_by?: string; tags?: Record<string, unknown>; /** units of tags typed with one: "833 kHz" is tags.x = 833, tag_units.x = "kHz" */ tag_units?: Record<string, string> };
	/** One frame of a stream: `meta` says what it holds, `data` the numbers. Every meta has `dtype` (numpy's element type: `<f4` float32, `|u1` bytes,
	 * `<u2` unsigned 16 bit) and `shape` (the length of each axis, the last one fastest); `data` is the typed array of that type (a `Float32Array` for
	 * `<f4`, a `Uint8Array` for `|u1`, ...). The rest of the meta is the stream's own: the oscilloscope's `display` and the camera's `image` are described
	 * with their profiles (Reference, Profiles). */
	export type StreamFrame = {
		sequence: number;
		meta: { dtype: string; shape: number[] } & Record<string, any>;
		data: Float32Array | Float64Array | Int8Array | Uint8Array | Int16Array | Uint16Array | Int32Array | Uint32Array;
		/** the same bytes as they came */
		bytes: Uint8Array;
	};

	/** What a widget gets as props: `id` of the instance, the `device` it is placed for, and its settings (`props`, see `meta.props`). */
	export type WidgetProps = {
		id: string;
		device: string;
		/** @deprecated `useDevice(device)` */
		info: DeviceInfo;
		props: Record<string, unknown>;
	};
	/** One setting of a widget instance, edited in its settings dialog and given to the widget in `props`. */
	export type PropSpec = {
		name: string;
		label?: string;
		type: 'text' | 'number' | 'integer' | 'boolean' | 'select';
		default?: unknown;
		options?: string[];
		min?: number;
		max?: number;
		help?: string;
		/** The unit of a number ("Hz", "s", "V"): the user may type it with an SI prefix ("5 MHz", "200 ms") and the widget gets it in this unit. */
		unit?: string;
	};
	/** What a widget module exports as `meta`, so that the picker knows it. */
	export type WidgetMeta = {
		title: string;
		/** one line for the picker: what the widget is for */
		description?: string;
		/** "main" fills a pane; "S" (60 px) and "M" (128 px) are the heights of the small widgets */
		size: 'main' | 'S' | 'M';
		/** only offered for devices of this profile ("pressure_sensor"); with a `channel` prop in `props`, once per channel of the device */
		profile?: string;
		/** only offered for devices of this driver (or these): its name as in devices.json ("thorlabs_elliptec") or its class ("ThorlabsElliptec");
		 * for a Python file of the workspace, its Device class. The picker lists the widget in that device's group; with a `channel` prop, once
		 * per channel */
		driver?: string | string[];
		/** false for a widget that shows no device */
		needsDevice?: boolean;
		/** settings of an instance, chosen when it is placed (its ⚙ dialog); they arrive in `props` */
		props?: PropSpec[];
	};
	/** The devices of your workspace with their state and actions, filled in by LabOrchestra in `laborchestra-devices.d.ts` next to your widgets
	 * (written again when a device changes), so that the editor knows the names: `useDevice('rf')?.state.channels[0].frequency`. */
	export interface Devices {}
	type KnownState<K> = K extends keyof Devices ? Devices[K] extends { state: infer S } ? S : Record<string, any> : Record<string, any>;
	type KnownActions<K> = K extends keyof Devices ? Devices[K] extends { actions: infer A } ? A : Record<string, (...args: any[]) => unknown> : Record<string, (...args: any[]) => unknown>;
	type Arguments<F> = F extends (...args: infer P) => unknown ? P : unknown[];
	/** What `useDevice` and `useDevices` give for a device. */
	export type Device<K extends string = string> = {
		id: K;
		status: DeviceStatus;
		/** why it is in error or offline */
		error: string | null;
		/** `status` is ready or degraded: its values are current and it takes actions */
		ready: boolean;
		/** the live state; with a profile (`useDevice(id, profile)`) only that profile's part */
		state: KnownState<K>;
		/** units of state fields by path ("channels.*.pressure": "mbar"); read one with `unitFor(d.units, path)` */
		units: Record<string, string>;
		/** the profiles the device conforms to ("pressure_sensor") */
		profiles: string[];
		/** the names of its actions, e.g. to leave out a button for an optional one */
		actions: string[];
		/** Calls an action and resolves when it has finished (its effects are in `state` by then); rejects with the device's error. The same function at
		 * every render. For a button that only shows a failure, `useAction` is shorter. */
		action: <A extends keyof KnownActions<K> & string>(name: A, ...args: Arguments<KnownActions<K>[A]>) => Promise<unknown>;
		/** Calls an action of one channel (an action whose first parameter is `channel`: `set_power`, `set_frequency`): the channel is its index
		 * or its name, apart from the other arguments: `channelAction(0, 'set_power', 0.05)`. On a device with one channel, `action('set_power', 0.05)`
		 * does the same. The same function at every render. */
		channelAction: <A extends keyof KnownActions<K> & string>(channel: number | string, name: A, ...args: Arguments<KnownActions<K>[A]>) => Promise<unknown>;
	};

	/** A device by id; undefined while it does not exist. The component renders again only when this device changes. With an id the editor knows (a device
	 * of the workspace, written as text), state and actions are typed; with any other string they are not. */
	export function useDevice<K extends string>(id: K): Device<K> | undefined;
	/** A device as one of its profiles: `state`, `units` and the actions are those of the part that has the profile (an oscilloscope's frequency
	 * generator is its part `generator`: `action('set_frequency', ...)` calls `generator.set_frequency`), or of the device where it has the profile
	 * itself. A widget with `meta.profile` reads its device this way. */
	export function useDevice(id: string, profile: string): Device | undefined;
	/** All devices by id, in the same shape as `useDevice`. The component renders again whenever any device changes: prefer `useDevice` unless you show many. */
	export function useDevices(): Record<string, Device>;
	/** @deprecated `useDevice(id).action(name, ...args)`, or `useAction(id)` for a button */
	export function callAction(device: string, name: string, ...args: unknown[]): Promise<unknown>;
	/** The recording of the whole server; the component renders again when it starts, stops or changes. */
	export function useRecording(): RecordingStatus;
	/** The newest frame of a stream of a device (the oscilloscope's `display`, the camera's `image`), or null until the first arrives. `params` are the
	 * stream's own (which part, how many points); a change of them subscribes again. The server sends the newest frame whenever the page can take one, so a
	 * slow page gets fewer frames, not a growing backlog. */
	export function useStream(device: string, stream: string, params?: Record<string, unknown>): StreamFrame | null;
	/** Runs actions of a device (with `channel`, of that channel: its index or name) for a button: `run` never rejects; a failure is kept in `error` (the device's message, null at the next run), so show
	 * `error` (in `ErrorText`, or as a `Tile`'s `problem`). Use `useDevice(id).action(...)` (which rejects) when you need the result or handle the failure
	 * yourself. */
	export function useAction(device: string, channel?: number | string): { run: (action: string, ...args: unknown[]) => Promise<void>; error: string | null };

	/** Start/Stop of a device with the actions `start`/`stop` and the state field `is_running` (oscilloscopes, cameras); a device with `record_data`
	 * in its state gets the switch beside it that leaves its data out of recordings. Fills its width. */
	export function StartStop(props: { device: string }): ReactNode;
	/** What `useFlyout` gives; pass it to `Flyout`. */
	export type FlyoutHandle = {
		/** whether the window is open: render `Flyout` only then */
		open: boolean;
		toggle: () => void;
		show: (open: boolean) => void;
		/** `ref={flyout.opener}` on the element that opens the window: it appears next to it, and a click on it is not a click outside */
		opener: (el: HTMLElement | null) => void;
		/** internal: what `Flyout` needs; do not use */
		readonly _: unknown;
	};
	/** A window of this widget instance that floats over the page. Its size, folded and pinned are kept per browser, and its place while it stays open
	 * (closed and opened again, it appears next to what opened it); a pinned window that was open comes back after a reload. `name` only for a widget with more than one window. */
	export function useFlyout(name?: string): FlyoutHandle;
	/** The window: moved by its title, folded to it, resized at any of its corners, pinned (not pinned, a click outside or Escape closes it). Not in the
	 * widget's box: not clipped by the dashboard. `resizable={false}`: as high as its content, `width` px wide (416). `foldable={false}`: no fold
	 * button (a small panel of settings). */
	export const Flyout: (props: {
		flyout: FlyoutHandle;
		title: string;
		icon?: ReactNode;
		/** after the title (a status) */
		extra?: ReactNode;
		resizable?: boolean;
		foldable?: boolean;
		width?: number;
		defaultSize?: { width: number; height: number };
		children: ReactNode;
	}) => ReactNode;
	/** A setting of this widget instance that the widget changes itself (a step size, a folded panel): saved in the view for every client while the widget is
	 * on a dashboard. Use names that are not in `meta.props`. Setting the default takes it out of the view. */
	export function useWidgetSetting<T>(name: string, fallback: T): [T, (value: T) => void];

	// The dashboard's own controls: use them, so that a widget looks like the rest and follows the dashboard's updates. Plain <input>, <select>, <textarea>
	// and checkboxes need no component: inside a widget they have the dashboard's look, and work with React's usual events (`e.target.value`). The
	// components below give the value itself (`onChange(value)`).
	type ButtonAttributes = import('react').ButtonHTMLAttributes<HTMLButtonElement>;
	/** `variant`: "default" (most buttons), "primary" (the one main action), "ghost" (quiet, in a row of icons), "danger" (removes or stops something). 32 px high. */
	export const Button: (props: ButtonAttributes & { variant?: 'default' | 'primary' | 'ghost' | 'danger'; ref?: import('react').Ref<HTMLButtonElement> }) => ReactNode;
	/** A row of choices of which one is active (`aria-pressed`). With a `value` that is none of them it is a row of preset buttons. */
	export function Segmented<T extends string>(props: { value: T; options: { value: T; label: string; title?: string }[]; onChange: (value: T) => void; label: string; disabled?: boolean; tall?: boolean }): ReactNode;
	/** A slider over a range (`min`, `max`, `step`) or over a list of `values` (steps: a tick for each, as the oscilloscope's range). `onCommit` when it is let go
	 * (not at every step: an action per step floods the device); return the action's promise and the value set stays shown until it settles. `onChange`
	 * follows the thumb. `marks`: values with a longer tick and a caption below (`markFormat`, else `format`). `showLabel`: the label and the value (through
	 * `format`) above the track. `className` sets its width (default `w-full`). */
	export const Slider: (props: {
		value: number;
		min?: number;
		max?: number;
		step?: number | 'any';
		/** the steps to choose from instead of a range; a value that is none of them shows as the nearest */
		values?: number[];
		onCommit: (value: number) => unknown;
		onChange?: (value: number) => void;
		/** for screen readers, and above the track with `showLabel` */
		label: string;
		format?: (value: number) => string;
		showLabel?: boolean;
		marks?: number[];
		markFormat?: (value: number) => string;
		disabled?: boolean;
		small?: boolean;
		title?: string;
		className?: string;
	}) => ReactNode;
	/** A state as a dot and a word in its colour (as the turbo pump's tile): good (running, ok), warn, bad (error), busy (under way: a run, ramping up), muted, off. `small`: the size of a device's status. */
	export const StatusDot: (props: { tone: 'good' | 'warn' | 'bad' | 'busy' | 'muted' | 'off'; label?: ReactNode; pulse?: boolean; small?: boolean; title?: string }) => ReactNode;
	/** A message in the colour of errors, e.g. `useAction`'s `error`. */
	export const ErrorText: (props: { children: ReactNode }) => ReactNode;
	/** The card of a small widget: a label, the content in one row below. A `problem` outlines it in amber and is its tooltip. The dashboard gives it the
	 * height of the widget's size (S: 60 px, M: 128 px): give it no height, background or padding of its own. */
	export const Tile: (props: { label: string; children: ReactNode; problem?: string | null }) => ReactNode;
	/** A number to type: shows `value` (through `format`) until the user starts typing, and calls `onCommit` with the parsed number on Enter or when
	 * the field is left (Escape goes back). A value the user is typing is not overwritten by state updates. Arrow up and down change the digit left of
	 * the caret by one, carrying over, as an instrument's knob does ("0.095" -> "0.105"; a unit after the number stays: "1.5 MHz" -> "1.6 MHz"), and call
	 * `onCommit` at once; after the field was entered (all of it selected) they change the last digit. Digits are shown in groups of three with thin
	 * spaces (U+2009, "1 234.567 8"), which the caret skips; `parse` gets the text without them, and a comma typed as the decimal point as a point.
	 * With `unit` the field does the formatting itself: the number in the SI prefix that suits the value ("1.500" and "MHz" after it), every digit it
	 * has and at least three decimals; what is typed is in that prefix ("2.4") or names its own ("2.4 GHz", "2400 k"). Without `unit`, give `format` and
	 * `parse` (`String` and `Number` by default). */
	export const NumberField: (props: {
		value: number | null | undefined;
		/** a unit with an SI prefix chosen from the value ("Hz", "V", "s"): instead of `format`, `parse` and `suffix` */
		unit?: string;
		/** shows and takes the value relative to this (Δ before the field, the reference and the absolute value in its tooltip): a detuning from a
		 * resonance; `onCommit` gets the absolute value */
		offset?: number;
		format?: (v: number) => string;
		parse?: (text: string) => number;
		onCommit: (v: number) => void;
		/** for screen readers */
		label: string;
		/** a unit after the number */
		suffix?: string;
		/** sets the width (default `w-24 rounded-md`) */
		className?: string;
	}) => ReactNode;
	/** A value with an SI prefix and its unit, as a person reads it: formatSI(1.5e6, "Hz") = "1.5 MHz", formatSI(2e-4, "s") = "200 µs". `digits`:
	 * significant digits (4). parseSI reads it back. */
	export const formatSI: (value: number, unit: string, digits?: number) => string;
	/** A number without a unit, for reading: up to 5 significant digits, exponent notation for very large and small values (12.346, 3.2e-7). */
	export const formatNumber: (value: number) => string;
	/** What a person types, with an SI prefix, with the unit or without: parseSI("1.5 MHz", "Hz") = 1.5e6, parseSI("200 µs", "s") = 2e-4,
	 * parseSI("3 k", "Hz") = 3000, parseSI("2e6") = 2e6. A comma is a decimal point. NaN if it is not a number: check with `Number.isFinite`. */
	export const parseSI: (text: string, unit?: string) => number;
	/** parseSI(text, "Hz"): "867 kHz" -> 867000 */
	export const parseFrequency: (text: string) => number;
	/** The unit of a state field from a device's `units`, where a list index stands for any: unitFor(d.units, "channels.0.pressure") = "mbar". */
	export const unitFor: (units: Record<string, string> | undefined, path: string) => string | undefined;
}
