/** Labels and names of channels, as the host gives them (python/src/laborchestra/_channels.py, server Drivers/ChannelNames.cs: keep the three
 * alike). What a lab types is the label ("RF out"); the name in scripts is made from it every time (`rf_out`), never kept apart from it, so that
 * it follows the signal when the cables are swapped. Used by the device dialog to show the names and what is wrong before anything is saved. */

/** What a device has in a script besides its actions (`lab.<device>.<this>`): a channel cannot be called like that. */
export const DEVICE_MEMBERS = new Set(['id', 'state', 'status', 'schema', 'changed', 'error', 'call', 'channels', 'wait_for', 'wait_ready', 'restart', 'get_logs']);

const SNAKE = /^[a-z][a-z0-9]*(_[a-z0-9]+)*$/;

/** The name of a label: "Fore vacuum" -> "fore_vacuum", "N₂ line" -> "n2_line", "1st" -> "channel_1st"; "" when nothing is left. */
export function snakeName(text: string): string {
	const ascii = text.normalize('NFKD').replace(/[^\x00-\x7f]/g, '');
	const name = (ascii.toLowerCase().match(/[a-z0-9]+/g) ?? []).join('_');
	return name && /^[0-9]/.test(name) ? `channel_${name}` : name;
}

/** "channel_0" -> "Channel 0". */
export const humanize = (name: string) => name.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());

/** The label of a text given: as typed, except a snake_case name, which reads as words ("pump" -> "Pump"). */
export const labelOf = (text: string) => (SNAKE.test(text.trim()) ? humanize(text.trim()) : text.trim());

/** The name of a channel without a label: `channel_0` in the top-level list, `<mount>_0` in a mounted one (`generator_0`). */
export const defaultName = (path: string, index: number) =>
	path === 'channels' ? `channel_${index}` : `${snakeName(path.slice(0, path.lastIndexOf('.')).replace(/\./g, '_'))}_${index}`;

export type ChannelList = { path: string; channels: Record<string, unknown>[] };

/** Every list of channels in a state, by its path (`channels`, `generator.channels`). */
export function channelLists(state: Record<string, unknown> | null | undefined): ChannelList[] {
	const found: ChannelList[] = [];
	const walk = (node: Record<string, unknown>, path: string) => {
		for (const [key, value] of Object.entries(node)) {
			const here = path ? `${path}.${key}` : key;
			if (key === 'channels' && Array.isArray(value) && value.length > 0 && value.every((c) => c !== null && typeof c === 'object' && !Array.isArray(c)))
				found.push({ path: here, channels: value as Record<string, unknown>[] });
			else if (value !== null && typeof value === 'object' && !Array.isArray(value)) walk(value as Record<string, unknown>, here);
		}
	};
	if (state) walk(state, '');
	return found;
}

/** The labels typed per list (an empty text: the default). */
export type Labels = Record<string, string[]>;

/** The option channel_names as labels per list: a list is for the top-level `channels`. */
export function labelsFrom(value: unknown): Labels {
	const texts = (v: unknown) => (Array.isArray(v) ? v.map((t) => (t === null || t === undefined ? '' : String(t))) : []);
	if (Array.isArray(value)) return { channels: texts(value) };
	if (value !== null && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, texts(v)]));
	return {};
}

/** What to save when some labels are typed: the option replaces the driver's own labels, so a field left empty keeps the driver's label
 * (not "Channel 1") in a list where something else is typed. */
export function withFallback(labels: Labels, fallback: Labels): Labels {
	return Object.fromEntries(Object.entries(labels).map(([path, list]) => {
		if (!list.some((t) => t.trim())) return [path, list];
		const length = Math.max(list.length, fallback[path]?.length ?? 0);
		return [path, Array.from({ length }, (_, i) => list[i]?.trim() || fallback[path]?.[i] || '')];
	}));
}

/** The option to save: a list when only the top-level channels have labels, an object by path otherwise, null when there is no label at all. */
export function labelsToOption(labels: Labels): string[] | Record<string, string[]> | null {
	const trimmed = Object.entries(labels)
		.map(([path, list]) => {
			const texts = list.map((t) => t.trim());
			while (texts.length > 0 && texts[texts.length - 1] === '') texts.pop();
			return [path, texts] as const;
		})
		.filter(([, texts]) => texts.length > 0);
	if (trimmed.length === 0) return null;
	if (trimmed.length === 1 && trimmed[0]![0] === 'channels') return trimmed[0]![1];
	return Object.fromEntries(trimmed);
}

/** The channels turned round on the screen (the option inverted_channels, the same shape with true or false per channel). */
export type Inverted = Record<string, boolean[]>;

export function invertedFrom(value: unknown): Inverted {
	const flags = (v: unknown) => (Array.isArray(v) ? v.map((t) => t === true) : []);
	if (Array.isArray(value)) return { channels: flags(value) };
	if (value !== null && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, flags(v)]));
	return {};
}

/** The option to save: a list when only top-level channels are inverted, an object by path otherwise, null when none is. */
export function invertedToOption(inverted: Inverted): boolean[] | Record<string, boolean[]> | null {
	const kept = Object.entries(inverted)
		.map(([path, list]) => {
			const flags = [...list];
			while (flags.length > 0 && !flags[flags.length - 1]) flags.pop();
			return [path, flags] as const;
		})
		.filter(([, flags]) => flags.length > 0);
	if (kept.length === 0) return null;
	if (kept.length === 1 && kept[0]![0] === 'channels') return kept[0]![1];
	return Object.fromEntries(kept);
}

export type Row = { path: string; index: number; name: string; label: string; problem: string | null };

/** What every channel will be called, as the host decides it (`name_channels`): the defaults are taken first, then each label in order; a
 * label whose name is taken (another channel, an action, a member of a device in a script) is not used and says why. */
export function checkLabels(lists: { path: string; count: number }[], labels: Labels, actions: Iterable<string>): Row[] {
	// a mounted profile's list is a member too (lab.osc.generator[0])
	const members = new Set([...DEVICE_MEMBERS, ...lists.filter((l) => l.path !== 'channels').map((l) => l.path.slice(0, -'.channels'.length).replaceAll('.', '_'))]);
	// an action of a part (aom.set_on) reserves its mount and its own name (lab.laser.aom.set_on is the action, never a channel)
	const reserved = new Set([...members, ...[...actions].flatMap((a) => [a.split('.')[0], a.split('.').at(-1)!])]);
	const used = new Set(lists.flatMap((l) => Array.from({ length: l.count }, (_, i) => defaultName(l.path, i))));
	const rows: Row[] = [];
	for (const { path, count } of lists) {
		for (let i = 0; i < count; i++) {
			let name = defaultName(path, i);
			let label = humanize(name);
			let problem: string | null = null;
			const raw = labels[path]?.[i] ?? '';
			if (raw.trim()) {
				const wish = snakeName(raw);
				if (!wish) problem = 'needs a letter or a digit for its name in scripts';
				else if (reserved.has(wish)) problem = `would be ${wish} in scripts, which is ${members.has(wish) ? 'taken by the device itself' : 'an action of the device'}`;
				else if (used.has(wish) && wish !== name) problem = `would be ${wish} in scripts, like another channel`;
				else {
					used.delete(name);
					name = wish;
					label = labelOf(raw);
					used.add(name);
				}
			}
			rows.push({ path, index: i, name, label, problem });
		}
	}
	return rows;
}
