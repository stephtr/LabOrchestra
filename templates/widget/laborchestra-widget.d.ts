// Types of the widget SDK, for your editor. Kept next to your widgets by LabOrchestra; the real module is provided by the page.
declare module '@laborchestra/widget' {
	import type { ReactNode } from 'react';

	export type DeviceInfo = {
		status: string;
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
		status: string;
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
	export function useAction(device: string): { run: (action: string, ...args: unknown[]) => Promise<void>; error: string | null };

	/** Start/Stop of a device with the actions `start`/`stop` and the state field `running` (oscilloscopes, cameras); a device with `record_data`
	 * in its state gets the switch beside it that leaves its data out of recordings. Fills its width. */
	export function StartStop(props: { device: string; testId?: string }): ReactNode;
	export const Tile: (props: { label: string; testId: string; children: ReactNode; problem?: string | null }) => ReactNode;
	export const NumberField: (props: {
		value: number | null | undefined;
		format: (v: number) => string;
		parse: (text: string) => number;
		onCommit: (v: number) => void;
		testId: string;
		label: string;
	}) => ReactNode;
	export const formatSI: (value: number, unit: string) => string;
	export const formatNumber: (value: number) => string;
	export const parseFrequency: (text: string) => number;
	export const unitFor: (units: Record<string, string> | undefined, path: string) => string | undefined;
}
