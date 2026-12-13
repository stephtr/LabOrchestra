/** The unit of a state field, from the schema's units ("channels.*.pressure": "mbar"); a list index in the path stands for any index. */
export function unitFor(units: Record<string, string> | undefined, path: string): string | undefined {
	if (!units) return undefined;
	return units[path] ?? units[path.replace(/(^|\.)\d+(?=\.|$)/g, '$1*')];
}

/** A number for reading, without a unit: up to 5 significant digits, exponent notation for very large and very small values (12.346, 3.2e-7, 1.5e+6). */
export function formatNumber(value: number): string {
	if (value === 0 || !Number.isFinite(value)) return String(value);
	const abs = Math.abs(value);
	if (abs >= 1e5 || abs < 1e-3) return value.toExponential(2);
	return String(Number(value.toPrecision(5)));
}

const SI_PREFIX: Record<string, number> = { '': 0, p: -12, n: -9, 'µ': -6, 'μ': -6, u: -6, m: -3, k: 3, K: 3, M: 6, G: 9, T: 12 };

/** What a person types, with an SI prefix and the unit or without: parseSI("1.5 MHz", "Hz") = 1.5e6, parseSI("200 µs", "s") = 2e-4, parseSI("2e6", "Hz")
 * = 2e6, parseSI("3 k", "Hz") = 3000. The unit is optional (case ignored), a comma is a decimal point. NaN if it is not such a number. */
export function parseSI(text: string, unit = ''): number {
	const match = /^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*(.*?)\s*$/.exec(text.replace(',', '.'));
	if (!match) return NaN;
	let rest = match[2]!;
	if (unit && rest.toLowerCase().endsWith(unit.toLowerCase())) rest = rest.slice(0, rest.length - unit.length).trimEnd();
	const exponent = SI_PREFIX[rest];
	if (exponent === undefined) return NaN;
	// divided for small prefixes: 200 / 1e6 is 2e-4 exactly, 200 * 1e-6 is not
	return exponent < 0 ? Number(match[1]) / 10 ** -exponent : Number(match[1]) * 10 ** exponent;
}

/** "867 kHz", "1.5MHz", "2e6" or "100" (Hz) -> Hz; NaN if it is not a frequency. parseSI(text, "Hz"). */
export function parseFrequency(text: string): number {
	return parseSI(text, 'Hz');
}

const SIZE_FACTOR: Record<string, number> = { '': 1, k: 1 / 1024, m: 1, g: 1024, t: 1024 * 1024 };

/** "1024", "1024 MB", "512 M", "3GB", "1.5 gb", "2 TB" -> megabytes (1 GB = 1024 MB; no suffix: MB); NaN if it is not a size. */
export function parseSizeMb(text: string): number {
	const match = /^\s*(\d+(?:[.,]\d+)?|[.,]\d+)\s*([kKmMgGtT]?)(?:i?[bB])?\s*$/.exec(text);
	if (!match) return NaN;
	return Number(match[1]!.replace(',', '.')) * SIZE_FACTOR[match[2]!.toLowerCase()]!;
}

/** 1024 -> "1 GB", 512 -> "512 MB", 1536 -> "1.5 GB": the form a person types it in (parseSizeMb reads it back). */
export function formatSizeMb(mb: number): string {
	if (mb >= 1024 * 1024 && mb % (1024 * 1024) === 0) return `${mb / 1024 / 1024} TB`;
	if (mb >= 1024 && Number.isInteger((mb / 1024) * 10)) return `${Number((mb / 1024).toFixed(1))} GB`;
	return `${Number(mb.toFixed(2))} MB`;
}

/** A value with an SI prefix and its unit, as a person reads and types it (parseSI reads it back): formatSI(1.5e6, "Hz") = "1.5 MHz",
 * formatSI(2e-4, "s") = "200 µs". `digits`: significant digits (4). */
export function formatSI(value: number, unit: string, digits = 4): string {
	if (value === 0 || !Number.isFinite(value)) return `${value} ${unit}`;
	const prefixes = ['p', 'n', 'µ', 'm', '', 'k', 'M', 'G'];
	const exponent = Math.max(-4, Math.min(3, Math.floor(Math.log10(Math.abs(value)) / 3)));
	const scaled = value / 10 ** (exponent * 3);
	return `${Number(scaled.toPrecision(digits))} ${prefixes[exponent + 4]}${unit}`;
}

/** How a channel's name (snake_case, as scripts use it: `fore_vacuum`) is shown: "Fore vacuum". */
export const channelTitle = (name: string) => name.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());
/** What a channel is called on screen: its label ("RF out", from the option channel_names), else its name in words ("rf_out" -> "Rf out"). */
export function channelLabel(channel: unknown): string | undefined {
	const c = channel as { label?: unknown; name?: unknown } | null | undefined;
	if (typeof c?.label === 'string' && c.label) return c.label;
	return typeof c?.name === 'string' && c.name ? channelTitle(c.name) : undefined;
}
