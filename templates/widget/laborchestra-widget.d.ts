// Types of the widget SDK, for your editor. Kept next to your widgets by LabOrchestra; the real module is provided by the page.
declare module '@laborchestra/widget' {
	import type { ReactNode } from 'react';

	/** The status of a device: `ready` (its values are current), `degraded` (running, with a problem), `starting`, `reconnecting` (the worker lost the server
	 * for a moment), `offline` (the instrument cannot be reached: the last values are kept, actions are refused; it tries again by itself), `error` (it failed
	 * and starts again after a pause; `error` says why), `stopped`, `waiting` (for the editor: `laborchestra dev`). Later versions may add values. */
	export type DeviceStatus = 'ready' | 'degraded' | 'starting' | 'reconnecting' | 'offline' | 'error' | 'stopped' | 'waiting' | (string & {});

	export type DeviceInfo = {
		status: DeviceStatus;
		error: string | null;
		schema: { id: string; class: string; units?: Record<string, string>; actions: { name: string; doc: string | null; params: { name: string; type: string; default: unknown; required: boolean }[] }[] } | null;
		state: Record<string, unknown> | null;
	};
	export type RecordingStatus = { active: boolean; name?: string; start_time?: string; elapsed_s?: number; events?: number; /** who started it: ui, script, run:<id>, ... */ started_by?: string; tags?: Record<string, unknown>; /** units of tags typed with one: "833 kHz" is tags.x = 833, tag_units.x = "kHz" */ tag_units?: Record<string, string> };
	export type StreamFrame = { sequence: number; meta: Record<string, any>; data: Float32Array; /** the same bytes, for streams that are not float32 (the camera's 8-bit images) */ bytes: Uint8Array };

	/** What a widget gets as props. */
	export type WidgetProps = { id: string; device: string; info: DeviceInfo; props: Record<string, unknown> };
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
		/** `'Hz'`: the user may type a number with an SI suffix ("5 MHz"); the widget gets Hz. */
		unit?: 'Hz';
	};
	/** What a widget module exports as `meta`, so that the picker knows it. */
	export type WidgetMeta = { title: string; description?: string; size: 'main' | 'S' | 'M'; profile?: string; needsDevice?: boolean; props?: PropSpec[] };
	/** The devices of your workspace with their state and actions, filled in by LabOrchestra in `laborchestra-devices.d.ts` next to your widgets
	 * (written again when a device changes), so that the editor knows the names: `useDevice('rf')?.state.channels[0].frequency`. */
	export interface Devices {}
	type KnownState<K> = K extends keyof Devices ? Devices[K] extends { state: infer S } ? S : Record<string, any> : Record<string, any>;
	type KnownActions<K> = K extends keyof Devices ? Devices[K] extends { actions: infer A } ? A : Record<string, (...args: any[]) => unknown> : Record<string, (...args: any[]) => unknown>;
	type Arguments<F> = F extends (...args: infer P) => unknown ? P : unknown[];
	export type Device<K extends string = string> = {
		id: K;
		status: DeviceStatus;
		error: string | null;
		state: KnownState<K>;
		units: Record<string, string>;
		action: <A extends keyof KnownActions<K> & string>(name: A, ...args: Arguments<KnownActions<K>[A]>) => Promise<unknown>;
	};

	/** A device by id. The component renders again only when this device changes. With an id the editor knows (a device of the workspace, written
	 * as text), state and actions are typed; with any other string they are not. */
	export function useDevice<K extends string>(id: K): Device<K> | undefined;
	/** All devices. The component renders again whenever any device changes: prefer `useDevice` unless you show many devices. */
	export function useDevices(): Record<string, DeviceInfo>;
	export function callAction(device: string, name: string, ...args: unknown[]): Promise<unknown>;
	export function useRecording(): RecordingStatus;
	export function useStream(device: string, stream: string, params?: Record<string, unknown>): StreamFrame | null;
	/** Runs actions of a device for a button: `run` never rejects; a failure is kept in `error` (the device's message, null after the next success),
	 * so show `error`. Use `useDevice(id).action(...)` (which rejects) when you need the result or handle the failure yourself. */
	export function useAction(device: string): { run: (action: string, ...args: unknown[]) => Promise<void>; error: string | null };

	/** Start/Stop of a device with the actions `start`/`stop` and the state field `running` (oscilloscopes, cameras); a device with `record_data`
	 * in its state gets the switch beside it that leaves its data out of recordings. Fills its width. */
	export function StartStop(props: { device: string; testId?: string }): ReactNode;
	/** What `useFlyout` gives; pass it to `Flyout`. */
	export type FlyoutHandle = {
		/** whether the window is open: render `Flyout` only then */
		open: boolean;
		toggle: () => void;
		show: (open: boolean) => void;
		/** `ref={flyout.opener}` on the element that opens the window: it appears next to it, and a click on it is not a click outside */
		opener: (el: HTMLElement | null) => void;
		readonly _: unknown;
	};
	/** A window of the widget that floats over the page (`key`: the widget's `id`). Where it was left, its size, folded and pinned are kept per browser;
	 * a pinned window that was open comes back after a reload. */
	export function useFlyout(key: string): FlyoutHandle;
	/** The window: moved by its title, folded to it, resized at the corner, pinned (not pinned, a click outside or Escape closes it). Not in the
	 * widget's box: not clipped by the dashboard. `resizable={false}`: as high as its content, `width` px wide (416). */
	export const Flyout: (props: {
		flyout: FlyoutHandle;
		title: string;
		icon?: ReactNode;
		/** after the title (a status) */
		extra?: ReactNode;
		resizable?: boolean;
		width?: number;
		defaultSize?: { width: number; height: number };
		testId?: string;
		children: ReactNode;
	}) => ReactNode;
	/** A setting of this widget instance that the widget changes itself (a step size, a folded panel): saved in the view for every client while the widget is
	 * on a dashboard. Use names that are not in `meta.props`. Setting the default takes it out of the view. */
	export function useWidgetSetting<T>(name: string, fallback: T): [T, (value: T) => void];

	// The dashboard's own controls: use them, so that a widget looks like the rest and follows the dashboard's updates.
	type ButtonAttributes = import('react').ButtonHTMLAttributes<HTMLButtonElement>;
	/** `variant`: "default" (most buttons), "primary" (the one main action), "ghost" (quiet, in a row of icons), "danger" (removes or stops something). 32 px high. */
	export const Button: (props: ButtonAttributes & { variant?: 'default' | 'primary' | 'ghost' | 'danger'; ref?: import('react').Ref<HTMLButtonElement> }) => ReactNode;
	/** A text or number field: the attributes of an `<input>`. */
	export const TextInput: (props: import('react').InputHTMLAttributes<HTMLInputElement>) => ReactNode;
	/** A select: `<option>`s as children. */
	export const Select: (props: import('react').SelectHTMLAttributes<HTMLSelectElement>) => ReactNode;
	/** A row of choices of which one is active (`aria-pressed`). With a `value` that is none of them it is a row of preset buttons. */
	export function Segmented<T extends string>(props: { value: T; options: { value: T; label: string; title?: string; testId?: string }[]; onChange: (value: T) => void; label: string; disabled?: boolean; testId?: string; tall?: boolean }): ReactNode;
	/** A checkbox: the box, or with `label` the box and its label. */
	export const Checkbox: (props: { checked: boolean; onChange: (checked: boolean) => void; label?: ReactNode; disabled?: boolean; testId?: string; id?: string; className?: string }) => ReactNode;
	/** A slider. `onCommit` when it is let go (not at every step: an action per step floods the device); return the action's promise and the value set stays
	 * shown until it settles. `onChange` follows the thumb. `className` sets its width (default `w-full`). */
	export const Slider: (props: { value: number; min: number; max: number; step?: number | 'any'; onCommit: (value: number) => unknown; onChange?: (value: number) => void; label: string; disabled?: boolean; small?: boolean; testId?: string; title?: string; className?: string }) => ReactNode;
	/** A state as a dot and a word in its colour (as the turbo pump's tile): good (running, ok), warn, bad (error), busy (under way: a run, ramping up), muted, off. `small`: the size of a device's status. */
	export const StatusDot: (props: { tone: 'good' | 'warn' | 'bad' | 'busy' | 'muted' | 'off'; label?: ReactNode; pulse?: boolean; small?: boolean; testId?: string; title?: string }) => ReactNode;
	/** A message in the colour of errors, e.g. `useAction`'s `error`. */
	export const ErrorText: (props: { children: ReactNode; testId?: string }) => ReactNode;
	/** The card of a small widget: a label, the content in one row below. A `problem` outlines it in amber and is its tooltip. The dashboard gives it the
	 * height of the widget's size (S: 60 px, M: 128 px): give it no height, background or padding of its own. */
	export const Tile: (props: { label: string; testId: string; children: ReactNode; problem?: string | null }) => ReactNode;
	/** A number to type: shows `value` (through `format`) until the user starts typing, and calls `onCommit` with the parsed number on Enter or when
	 * the field is left (Escape goes back). A value the user is typing is not overwritten by state updates. */
	export const NumberField: (props: {
		value: number | null | undefined;
		format: (v: number) => string;
		parse: (text: string) => number;
		onCommit: (v: number) => void;
		testId: string;
		label: string;
		/** a unit after the number */
		suffix?: string;
		/** sets the width (default `w-24 rounded-md`) */
		className?: string;
	}) => ReactNode;
	export const formatSI: (value: number, unit: string) => string;
	export const formatNumber: (value: number) => string;
	export const parseFrequency: (text: string) => number;
	export const unitFor: (units: Record<string, string> | undefined, path: string) => string | undefined;
}
