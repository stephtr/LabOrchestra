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

const SUPERSCRIPT: Record<string, string> = { '-': '⁻', '0': '⁰', '1': '¹', '2': '²', '3': '³', '4': '⁴', '5': '⁵', '6': '⁶', '7': '⁷', '8': '⁸', '9': '⁹' };
/** "10⁻⁸": a power of ten as it is printed. */
export const powerOfTen = (exponent: number) => `10${String(exponent).replace(/[-\d]/g, (c) => SUPERSCRIPT[c]!)}`;

/** `abs` (> 0) with `digits` significant digits, a 0 at the end kept: 3.7 -> "3.70", 9.996 -> "10.0", 1003.5 -> "1000". */
function significant(abs: number, digits: number): string {
	const rounded = Number(abs.toPrecision(digits));
	return rounded.toFixed(Math.max(0, digits - 1 - Math.floor(Math.log10(rounded))));
}

/** A reading as an instrument shows it: `digits` significant digits (3: "0.0354", "4.92", "823", "3.70": a 0 at the end is a digit too), from
 *  10 000 on in groups of three ("12 300"), and below `small` (0.001) or from 100 000 on in scientific notation ("1.73 × 10⁻⁸"). The minus is
 *  U+2212. `keepZeros` false drops the zeros at the end (an axis label: "10", not "10.0"). */
export function formatReading(value: number, digits = 3, small = 1e-3, keepZeros = true): string {
	if (value === 0 || !Number.isFinite(value)) return String(value);
	const sign = value < 0 ? '−' : '';
	const abs = Math.abs(value);
	if (abs >= 1e5 || abs < small) {
		const [mantissa, exponent] = abs.toExponential(digits - 1).split('e') as [string, string];
		return `${sign}${keepZeros ? mantissa : Number(mantissa)}${THIN}×${THIN}${powerOfTen(Number(exponent))}`;
	}
	const text = keepZeros ? significant(abs, digits) : String(Number(abs.toPrecision(digits)));
	return sign + (abs >= 1e4 ? text.replace(/\B(?=(\d{3})+$)/, THIN) : text);
}

/** Where a reading of this unit turns to scientific notation: a pressure from the hundredths on ("3.66 × 10⁻²" mbar, as a gauge shows it), others
 *  below 0.001. */
export const scientificBelow = (unit: string | undefined) => (unit && ['mbar', 'bar', 'hPa', 'kPa', 'Pa', 'Torr', 'mTorr', 'psi'].includes(unit) ? 0.1 : 1e-3);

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
	return siText(value, unit, digits, false);
}

/** formatSI for a reading: a 0 at the end of the significant digits stays ("1.00 kHz"). */
export const formatSIReading = (value: number, unit: string, digits = 3) => siText(value, unit, digits, true);

function siText(value: number, unit: string, digits: number, keepZeros: boolean): string {
	if (value === 0 || !Number.isFinite(value)) return `${value} ${unit}`;
	const prefixes = ['p', 'n', 'µ', 'm', '', 'k', 'M', 'G'];
	const exponent = Math.max(-4, Math.min(3, Math.floor(Math.log10(Math.abs(value)) / 3)));
	const scaled = value / 10 ** (exponent * 3);
	const text = keepZeros ? (scaled < 0 ? '-' : '') + significant(Math.abs(scaled), digits) : String(Number(scaled.toPrecision(digits)));
	return `${text} ${prefixes[exponent + 4]}${unit}`;
}

/** A value in a unit of its own: with an SI prefix where the unit takes one (V, Hz, s, A, W), else the number (with k, M, G from 10 000 on) and the
 * unit after it (`64 px`, `1.05M counts`); the unit `1` is a plain number. */
export function formatValue(value: number, unit: string | undefined, digits = 4): string {
	if (!unit || ['V', 'Hz', 's', 'A', 'W'].includes(unit)) return formatSI(value, unit ?? 'V', digits);
	const size = Math.abs(value);
	const [scaled, suffix] = size >= 1e9 ? [value / 1e9, 'G'] : size >= 1e6 ? [value / 1e6, 'M'] : size >= 1e4 ? [value / 1e3, 'k'] : [value, ''];
	return `${Number(scaled.toPrecision(digits))}${suffix}${unit === '1' ? '' : ` ${unit}`}`;
}

/** How a channel's name (snake_case, as scripts use it: `fore_vacuum`) is shown: "Fore vacuum". */
export const channelTitle = (name: string) => name.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());
/** What a channel is called on screen: its label ("RF out", from the option channel_names), else its name in words ("rf_out" -> "Rf out"). */
export function channelLabel(channel: unknown): string | undefined {
	const c = channel as { label?: unknown; name?: unknown } | null | undefined;
	if (typeof c?.label === 'string' && c.label) return c.label;
	return typeof c?.name === 'string' && c.name ? channelTitle(c.name) : undefined;
}

/** A state field in words, with each channel by what it is called: "channels.0.actual_speed" -> "Prevacuum · actual speed",
 * "generator.channels.0.frequency" -> "generator · RF out · frequency". A list element without a name keeps its place ("values.2"). */
export function fieldLabel(state: unknown, path: string): string {
	const words: string[] = [];
	let at: unknown = state;
	for (const key of path.split('.')) {
		const next = Array.isArray(at) ? at[Number(key)] : at && typeof at === 'object' ? (at as Record<string, unknown>)[key] : undefined;
		const named = Array.isArray(at) ? channelLabel(next) : undefined;
		if (named) words.splice(-1, 1, named);
		else if (words.length && /^\d+$/.test(key)) words.push(`${words.pop()}.${key}`);
		else words.push(key.replaceAll('_', ' '));
		at = next;
	}
	return words.join(' · ');
}

/**
 * The text of a number field after Arrow up or down (`direction` 1 or -1): the digit left of the caret goes up or down by one, carrying over as on an
 * instrument's knob ("0.095", caret after the 9, up: "0.105"). The other digits and the number of decimals stay, and so does anything around the number
 * (a unit, an SI prefix: "1.5 MHz"). With no digit left of the caret (at the start) the first digit counts. The caret ends right after the digit that changed.
 * Null when the text has no number.
 */
export function stepDigit(text: string, caret: number, direction: 1 | -1): { text: string; caret: number } | null {
	const numbers = [...text.matchAll(/[-+]?(?:\d+(?:\.\d*)?|\.\d+)/g)];
	// the number the caret is in or at the end of, else the last one before it, else the first
	const m = numbers.find((n) => caret >= n.index && caret <= n.index + n[0].length) ?? numbers.filter((n) => n.index + n[0].length <= caret).at(-1) ?? numbers[0];
	if (!m) return null;
	const token = m[0];
	const start = m.index;
	const at = Math.min(Math.max(caret - start, 0), token.length);
	let digit = -1;
	for (let i = at - 1; i >= 0 && digit < 0; i--) if (/\d/.test(token[i]!)) digit = i;
	for (let i = at; i < token.length && digit < 0; i++) if (/\d/.test(token[i]!)) digit = i;
	if (digit < 0) return null;
	const point = token.includes('.') ? token.indexOf('.') : token.length;
	const decimals = Math.max(0, token.length - point - 1);
	const place = digit < point ? point - digit - 1 : point - digit;
	const value = Number(token) + direction * 10 ** place;
	const plain = (Object.is(Number(value.toFixed(decimals)), -0) ? 0 : value).toFixed(decimals) + (token.endsWith('.') ? '.' : '');
	const next = token.startsWith('+') && !plain.startsWith('-') ? `+${plain}` : plain; // a plus typed in front stays
	// the caret goes right after the digit that changed, counted from the end, so the next press changes the same place value
	const fromEnd = token.length - digit - 1;
	return { text: text.slice(0, start) + next + text.slice(start + token.length), caret: start + next.length - fromEnd };
}

/** The thin space (U+2009) that groups the digits of a number field in threes. */
export const THIN = '\u2009';

/** Digits in groups of three, thin spaces between, on both sides of the point ("-1234567.12345" -> "-1 234 567.123 45"); the rest of the text stays. */
export function groupDigits(text: string): string {
	return text.replace(/(\d+)(?:\.(\d+))?/g, (_, whole: string, fraction?: string) =>
		whole.replace(/\B(?=(\d{3})+$)/g, THIN) + (fraction === undefined ? '' : `.${fraction.replace(/(\d{3})(?=\d)/g, `$1${THIN}`)}`));
}

/**
 * The text of a number field as `parse` and `stepDigit` take it: without the thin spaces of `groupDigits`, a comma as the decimal point (when there is no
 * point; with both, the commas group thousands) and the minus sign U+2212 as "-". `caret` (a place in `text`) is mapped along.
 */
export function plainNumber(text: string, caret = text.length): { text: string; caret: number } {
	const strip = (t: string) => t.split(THIN).join('').replace(/\u2212/g, '-');
	const all = strip(text);
	const both = all.includes('.') && all.includes(',');
	const fix = (t: string) => (both ? t.replace(/,/g, '') : t.replace(/,/g, '.'));
	return { text: fix(all), caret: fix(strip(text.slice(0, caret))).length };
}

/** Where `plainCaret` (a place in the text without thin spaces) is in `grouped`: right after the same digit, before a thin space that follows it. */
export function groupedCaret(grouped: string, plainCaret: number): number {
	let seen = 0;
	for (let i = 0; i < grouped.length; i++) {
		if (seen === plainCaret) return i;
		if (grouped[i] !== THIN) seen++;
	}
	return grouped.length;
}

/** How many decimals a number is written with (0.005 -> 3, 2.5e-7 -> 8, 10 -> 0), at most 9. */
export function decimalsOf(x: number): number {
	if (!Number.isFinite(x) || x === 0) return 0;
	const [mantissa = '', exponent = '0'] = Number(Math.abs(x).toPrecision(12)).toExponential().split('e');
	const digits = (mantissa.split('.')[1] ?? '').length - Number(exponent);
	return Math.min(9, Math.max(0, digits));
}

const FIELD_PREFIXES = ['p', 'n', 'µ', 'm', '', 'k', 'M', 'G', 'T'];

/**
 * A value of a number field with a unit (`NumberField unit="Hz"`): the number in the SI prefix that suits it, with at least three decimals and more when
 * the value has them (up to nine), so every digit there can be stepped: 1.5e6 Hz -> "1.500" and "M", 1500012.5 Hz -> "1.500 012 5" (grouped) and "M".
 */
export function siField(value: number, digits = 3): { text: string; prefix: string } {
	const exponent = value === 0 || !Number.isFinite(value) ? 0 : Math.max(-4, Math.min(4, Math.floor(Math.log10(Math.abs(value)) / 3)));
	const scaled = Number((value / 10 ** (exponent * 3)).toPrecision(12));
	return { text: scaled.toFixed(Math.max(digits, decimalsOf(scaled))), prefix: FIELD_PREFIXES[exponent + 4]! };
}
