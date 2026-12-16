import type { Param } from './store';

/** What the device dialog needs of an option's value to tell whether it was changed (the shape of `OptionValue` in DeviceDialog). */
export type OptionState = { text: string; checked: boolean; touched: boolean; secret: string | null };

/** How an option is called in the dialog: its name in words, and the unit when the name ends in `_s` (seconds: `poll_s` -> "Poll", "s"). The
 *  name in code stays as a tooltip, for those who write devices.json by hand. */
export function optionLabel(name: string, within = ''): { label: string; unit: string | null } {
	if (within && name.startsWith(within) && name.length > within.length) name = name.slice(within.length); // under the simulation's switch: "Fault", not "Simulate fault"
	const seconds = /^(.+)_s$/.exec(name);
	const words = (seconds?.[1] ?? name).replace(/_/g, ' ');
	return { label: words.charAt(0).toUpperCase() + words.slice(1), unit: seconds ? 's' : null };
}

/** The help text under an option: the driver's comment, first letter capitalised, a full stop at the end where it is a sentence. */
export function helpText(doc: string | null | undefined): string | null {
	const text = doc?.trim().replace(/^with `simulate`:\s*/i, ''); // under the simulation's own options the dialog says that already
	return text ? text.charAt(0).toUpperCase() + text.slice(1) : null;
}

/** The default as the muted text of an empty field. */
export function defaultText(p: Param): string {
	if (p.required) return 'required';
	if (p.default === null || p.default === undefined || p.default === '') return 'not set';
	return typeof p.default === 'object' ? JSON.stringify(p.default) : String(p.default);
}

/** Whether the person changed an option: the field holds something, the box differs from the default, or a secret is chosen. */
export function isChanged(p: Param, v: OptionState | undefined): boolean {
	if (!v) return false;
	if (v.secret !== null) return true;
	if (p.type === 'bool') return v.touched && v.checked !== Boolean(p.default);
	return v.text.trim() !== '';
}

/** The state of an option put back to its default. */
export const reset = (p: Param): OptionState => ({ text: '', checked: Boolean(p.default), touched: false, secret: null });

const CONNECTION_NAMES = new Set(['port', 'serial_port', 'host', 'baudrate']);
const isConnection = (p: Param) => p.choices === 'serial_ports' || p.choices === 'ip_addresses' || CONNECTION_NAMES.has(p.name);
const isSimulated = (p: Param) => p.name.startsWith('simulate_');

/**
 * Which options the dialog shows where. `simulate` is the switch at the top; with it on the options of the simulation (`simulate_*`) come up
 * and the connection (port, address, baud rate) is not needed, with it off the simulation's options are out of the way. Required options and
 * those picked from a list come first; the rest is under "more options", unless it is so little that hiding it saves nothing.
 */
export function splitOptions(params: Param[], simulating: boolean, changed: (p: Param) => boolean): { simulate: Param | null; simulation: Param[]; main: Param[]; more: Param[] } {
	const simulate = params.find((p) => p.name === 'simulate' && p.type === 'bool') ?? null;
	const rest = params.filter((p) => p !== simulate && p.name !== 'channel_names' && p.name !== 'inverted_channels');
	const simulation: Param[] = []; // the simulation's own options, shown with its switch
	const main: Param[] = [];
	const more: Param[] = [];
	for (const p of rest) {
		if (isSimulated(p) && simulate) {
			if (simulating) simulation.push(p);
			else if (changed(p)) more.push(p); // set, though the simulation is off: not hidden
		} else if (p.required || (p.choices && !(simulating && isConnection(p)))) main.push(p);
		else more.push(p);
	}
	if (main.length === 0 && more.length <= 4) return { simulate, simulation, main: more, more: [] };
	return { simulate, simulation, main, more };
}

/**
 * An id to start from when a device is added: the driver's name without its maker (`pfeiffer_tpg` -> `tpg`, as people say "the TPG") and
 * without `simulated_`, or the name of the Python file; with a number when that id is taken (`tpg_2`). The person can type another.
 */
export function suggestId(name: string, maker: string | null | undefined, taken: readonly string[]): string {
	let base = name.replace(/^.*[\\/]/, '').replace(/\.py$/, '').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
	const prefix = (maker ?? '').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
	for (const lead of [prefix, 'simulated']) {
		const without = lead && base.startsWith(`${lead}_`) ? base.slice(lead.length + 1) : base;
		if (/^[a-z]/.test(without)) base = without; // what is left must still be an id
	}
	if (!/^[a-z]/.test(base)) base = 'device';
	if (!taken.includes(base)) return base;
	for (let n = 2; ; n++) if (!taken.includes(`${base}_${n}`)) return `${base}_${n}`;
}
