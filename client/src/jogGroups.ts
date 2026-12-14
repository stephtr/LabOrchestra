import type { DeviceInfo } from './store';

/** What a stage-control widget (JogPad.tsx) holds: groups of controls, each moving one or two positioner channels. Plain, so that it is tested. */

/** How a profile's unit is written on the screen. */
export const UNIT: Record<string, string> = { deg: '°', um: 'µm', slot: 'slot', V: 'V', percent: '%', steps: 'steps', none: '' };

export type Axis = { device: string; channel: number };
export type Control = { kind: 'pad' | 'horizontal' | 'vertical'; x?: Axis; y?: Axis };
export type Group = { id: string; name: string; controls: Control[] };

export type Channel = { name?: string; label?: string; type: string; unit: string; target_position: number | null; actual_position: number | null; status?: string; mode?: string; modes?: string[]; velocity?: number; is_moving?: boolean; is_inverted?: boolean };

/** The positioner channels of a device: under the profile's mount when a part of the device is the positioner. */
export function channelsOf(info: DeviceInfo | undefined): Channel[] {
	const at = info?.schema?.profiles?.find((p) => p.name === 'positioner')?.at;
	const state = (at ? (info?.state?.[at] as Record<string, unknown> | undefined) : info?.state) ?? {};
	return (Array.isArray(state.channels) ? state.channels : []) as Channel[];
}
export const isPositioner = (info: DeviceInfo | undefined) => info?.schema?.profiles?.some((p) => p.name === 'positioner') ?? false;

/** The groups a device gets when nothing is set: its channels in threes, two on a pad and the third on a vertical control (an XYZ stage each). */
export function defaultGroups(device: string, info: DeviceInfo | undefined): Group[] {
	const count = Math.max(1, channelsOf(info).length);
	const groups: Group[] = [];
	for (let first = 0; first < count; first += 3) {
		const n = Math.min(3, count - first);
		const at = (i: number): Axis => ({ device, channel: first + i });
		const controls: Control[] = n === 1 ? [{ kind: 'horizontal', x: at(0) }] : [{ kind: 'pad', x: at(0), y: at(1) }];
		if (n === 3) controls.push({ kind: 'vertical', y: at(2) });
		groups.push({ id: `g${first / 3}`, name: count > 3 ? `Stage ${first / 3 + 1}` : 'Stage', controls });
	}
	return groups;
}

const isAxis = (a: unknown): a is Axis => typeof a === 'object' && a !== null && typeof (a as Axis).device === 'string' && typeof (a as Axis).channel === 'number';
/** The groups of an instance (its props), or the device's default. */
export function groupsOf(props: Record<string, unknown>, device: string, info: DeviceInfo | undefined): Group[] {
	const raw = props.groups;
	if (!Array.isArray(raw)) return defaultGroups(device, info);
	return raw.filter((g) => g && typeof g === 'object').map((g, i) => ({
		id: typeof g.id === 'string' ? g.id : `g${i}`,
		name: typeof g.name === 'string' ? g.name : `Stage ${i + 1}`,
		controls: (Array.isArray(g.controls) ? g.controls : []).filter((c: Control) => c && ['pad', 'horizontal', 'vertical'].includes(c.kind))
			.map((c: Control) => ({ kind: c.kind, x: isAxis(c.x) ? c.x : undefined, y: isAxis(c.y) ? c.y : undefined })),
	}));
}


/** A place for a channel: the left/right (`x`) or up/down (`y`) axis of a control of a group. */
export type Slot = { group: number; control: number; axis: 'x' | 'y' };
export const slotsOf = (kind: Control['kind']): ('x' | 'y')[] => (kind === 'pad' ? ['x', 'y'] : kind === 'horizontal' ? ['x'] : ['y']);
const copy = (groups: Group[]) => groups.map((g) => ({ ...g, controls: g.controls.map((c) => ({ ...c })) }));
const at = (groups: Group[], s: Slot) => groups[s.group]?.controls[s.control];

/** Puts a channel into a slot (none clears it); one that came from another slot leaves there what the target held (a swap). */
export function assign(groups: Group[], to: Slot, axis: Axis | undefined, from?: Slot): Group[] {
	const next = copy(groups);
	const target = at(next, to);
	if (!target) return groups;
	const before = target[to.axis];
	target[to.axis] = axis;
	const source = from && at(next, from);
	if (source && !(from.group === to.group && from.control === to.control && from.axis === to.axis)) source[from.axis] = before;
	return next;
}

/** Moves a control to `index` of a group (counted before it was taken out), also into another group. */
export function moveControl(groups: Group[], from: { group: number; control: number }, to: { group: number; index: number }): Group[] {
	const next = copy(groups);
	const [control] = next[from.group]?.controls.splice(from.control, 1) ?? [];
	if (!control || !next[to.group]) return groups;
	const index = from.group === to.group && from.control < to.index ? to.index - 1 : to.index;
	next[to.group]!.controls.splice(index, 0, control);
	return next;
}

/** Another kind for a control: its channels stay where they still fit (a vertical control's channel becomes a horizontal one's). */
export function withKind(c: Control, kind: Control['kind']): Control {
	if (kind === 'horizontal') return { kind, x: c.x ?? c.y };
	if (kind === 'vertical') return { kind, y: c.y ?? c.x };
	return { kind, x: c.x, y: c.y };
}

/** Moves a group to `index` (counted before it was taken out). */
export function moveGroup(groups: Group[], from: number, index: number): Group[] {
	const next = [...groups];
	const [g] = next.splice(from, 1);
	if (!g) return groups;
	next.splice(from < index ? index - 1 : index, 0, g);
	return next;
}

export function newGroupId(groups: Group[]): string {
	let n = groups.length;
	while (groups.some((g) => g.id === `g${n}`)) n++;
	return `g${n}`;
}

export const sameAxis = (a: Axis | undefined, b: Axis | undefined) => !!a && !!b && a.device === b.device && a.channel === b.channel;
