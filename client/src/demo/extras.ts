// What a server does besides the devices, as far as the demo shows it: the history of a value (what changed since the page was opened, and a calm past before it),
// recordings (a name and a clock, no files) and runs of procedures (progress that takes a few seconds, and for the detuning scan the
// generator really moves).
import type { RecordingStatus, RunInfo } from '../store';
import type { SimDevice } from './devices';
import fixtures from './fixtures.json';

type Emit = (event: string, ...args: unknown[]) => void;
type Context = { emit: Emit; device: (id: string) => SimDevice | undefined };

// --- history ---
const hash = (text: string) => { let h = 2166136261; for (const c of text) h = Math.imul(h ^ c.charCodeAt(0), 16777619); return h >>> 0; };
const random = (seed: number) => () => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return seed / 4294967296; };
const valueAt = (state: unknown, path: string): unknown => path.split('.').reduce<unknown>((node, key) => (node && typeof node === 'object' ? (node as Record<string, unknown>)[key] : undefined), state);

type Series = { points: [number, number][]; waiting: [number, number] | null };

/** How much faster time goes in the history than on the clock: a second of the visit is a minute of history, so a trace of the last 6 hours
 *  fills with what the visitor did within 6 minutes, and a pump stopped for half a minute is half an hour wide, not a line at the edge. */
const TIME_LAPSE = 60;

/** The history of the numeric fields, as a server keeps it, in time lapse: since the page was opened, every change (at most four a second per
 *  field), and before that a calm past made up for the field, which ends at the value it had when the page was opened. The past depends on the
 *  time only, so a trace widget that asks again gets the same curve, moved on, with the new points added. */
export class History {
	private readonly start = Date.now() / 1000;
	private readonly startStates = new Map<string, unknown>();
	private readonly series = new Map<string, Series>();
	constructor(private readonly device: (id: string) => SimDevice | undefined, ids: Iterable<string>) {
		for (const id of ids) this.startStates.set(id, this.device(id)?.state); // states are never changed in place, so a reference is a snapshot
	}

	/** Notes the changes of a device (its pending paths) and writes what waited for its second. */
	record(id: string, changes: Record<string, unknown>) {
		const t = Date.now() / 1000;
		for (const [path, value] of Object.entries(changes)) {
			if (typeof value !== 'number' || !Number.isFinite(value)) continue;
			const key = `${id} ${path}`;
			let s = this.series.get(key);
			if (!s) this.series.set(key, (s = { points: [], waiting: null }));
			const last = s.points[s.points.length - 1];
			if (last && t - last[0] < 0.25) s.waiting = [t, value];
			else { s.points.push([t, value]); s.waiting = null; }
			if (s.points.length > 20_000) s.points = halve(s.points); // a page open for hours: the older half at half the resolution
		}
	}
	flush() {
		const t = Date.now() / 1000;
		for (const s of this.series.values()) {
			const last = s.points[s.points.length - 1];
			if (s.waiting && (!last || t - last[0] >= 0.25)) { s.points.push(s.waiting); s.waiting = null; }
		}
	}

	get(id: string, path: string, since: number, until: number, maxPoints: number): [number, number][] {
		const s = this.series.get(`${id} ${path}`);
		const atStart = Number(valueAt(this.startStates.has(id) ? this.startStates.get(id) : this.device(id)?.state, path));
		const first = Number.isFinite(atStart) ? atStart : s?.points[0]?.[1];
		if (first === undefined) return [];
		const now = Date.now() / 1000;
		const lapse = (t: number) => now - (now - t) * TIME_LAPSE; // the time of history a moment of the visit stands for
		const start = lapse(this.start);
		const width = Math.max(1, (until - since) / Math.max(2, Math.min(maxPoints, 1000)));
		const points: [number, number][] = [];
		// the made-up past, on a grid of whole steps, so the same times (and values) come back at every look
		for (let t = Math.ceil(since / width) * width; t < start; t += width) points.push([t, pastValue(`${id}.${path}`, first, start - t, t)]);
		if (start >= since) points.push([start, first]);
		// what happened since, as the mean of steps of the visit's own time (at least two seconds: a few readings each, so it is as calm as a
		// server's history; fixed steps of that clock, so they do not flicker while the time lapse moves them)
		const raw = (s?.points ?? []).filter(([t]) => lapse(t) >= since - width && lapse(t) <= until);
		const recorded = thin(raw, Math.max(2, width / TIME_LAPSE));
		if (recorded.length) recorded[recorded.length - 1]![0] = raw[raw.length - 1]![0]; // the step still filling ends at the newest reading
		for (const [t, v] of recorded) { const at = lapse(t); if (at >= since && at <= until) points.push([at, v]); }
		return points;
	}
}

/** The made-up value of a field `age` seconds before the page was opened: slow swings (a day's temperature, a pump's cycle) and a little noise
 *  that end at nothing, so the curve meets the value at the start. Pressures swing by factors, other values by a little; whole numbers (a
 *  turbo pump's speed, a count) stay as they were. */
function pastValue(key: string, value: number, age: number, t: number): number {
	if (Number.isInteger(value)) return value;
	const rand = random(hash(key));
	const swings = [5.3 * 3600, 1.9 * 3600, 2400].map((period) => ({ period, phase: rand() * 2 * Math.PI, size: 0.4 + rand() * 0.6 }));
	// of the time itself, not of the age: the start moves back with the time lapse, and the curve must not change shape while it does
	const at = swings.reduce((sum, w) => sum + w.size * Math.sin(w.phase + (2 * Math.PI * t) / w.period), 0) / 2;
	const noise = random(hash(`${key}@${Math.round(t)}`))() - 0.5;
	const fade = Math.min(1, age / 1800); // the last half hour leads into the value at the start
	const offset = (at + noise * 0.2) * fade; // little noise: each point is the mean of a step, as the points since the start
	return value > 0 && value < 1 ? Number((value * 10 ** (0.06 * offset)).toPrecision(5)) : value * (1 + 0.003 * offset);
}

/** Averages the points of each step of `width` seconds (steps on whole multiples, so they do not move between looks). */
function thin(points: [number, number][], width: number): [number, number][] {
	const out: [number, number][] = [];
	let step = NaN;
	let n = 0, ts = 0, vs = 0;
	const put = () => { if (n) out.push([ts / n, vs / n]); };
	for (const [t, v] of points) {
		const here = Math.floor(t / width);
		if (here !== step) { put(); step = here; n = 0; ts = 0; vs = 0; }
		n++; ts += t; vs += v;
	}
	put();
	return out;
}

function halve(points: [number, number][]): [number, number][] {
	const half = Math.floor(points.length / 2);
	const older: [number, number][] = [];
	for (let i = 0; i + 1 < half; i += 2) older.push([(points[i]![0] + points[i + 1]![0]) / 2, (points[i]![1] + points[i + 1]![1]) / 2]);
	return [...older, ...points.slice(older.length * 2)];
}

// --- recordings ---
export class Recorder {
	status: RecordingStatus = { active: false, numbering: true };
	private count = 0;
	private timer: ReturnType<typeof setInterval> | null = null;
	constructor(private readonly ctx: Context) {}
	private publish() { this.ctx.emit('recording', this.status); }
	start(name: string, tags: Record<string, unknown> | null, by = 'ui') {
		if (this.status.active) throw new Error('A recording is already running');
		const label = this.status.numbering ? `${++this.count}${name ? ' ' + name : ''}` : name;
		this.status = { active: true, name: label, start_time: new Date().toISOString(), numbering: this.status.numbering, started_by: by, tags: tags ?? {}, tag_units: {} };
		this.publish();
		this.timer = setInterval(() => this.publish(), 1000);
		return this.status;
	}
	stop() {
		if (this.timer) clearInterval(this.timer);
		this.timer = null;
		this.status = { active: false, numbering: this.status.numbering };
		this.publish();
		return null;
	}
}

// --- runs ---
const PROCEDURES = fixtures.list_procedures as unknown as { name: string; title: string; file: string; devices: string[]; params: { name: string; default: unknown }[] }[];
const PRESETS = (fixtures.list_presets as unknown as { presets: { id: string; procedure: string; params: Record<string, unknown> }[] }).presets;
/** a run of the demo takes seconds, not the minutes it would take with real instruments */
const SPEED = 12;

export class Runs {
	runs = new Map<string, RunInfo>();
	private next = 1;
	private timers = new Map<string, ReturnType<typeof setInterval>>();
	/** what a procedure does in its `finally`, also when it is aborted */
	private finishers = new Map<string, () => void>();
	constructor(private readonly ctx: Context, private readonly recorder: Recorder) {}
	list() { return [...this.runs.values()].sort((a, b) => b.started - a.started); }
	private publish(run: RunInfo) { this.ctx.emit('run', { ...run }); }

	start(name: string, given: Record<string, unknown>, preset: string | null = null): RunInfo {
		const procedure = PROCEDURES.find((p) => p.name === name);
		if (!procedure) throw new Error(`There is no procedure ${name}`);
		const params = { ...Object.fromEntries(procedure.params.map((p) => [p.name, p.default])), ...given };
		const busy = [...this.runs.values()].find((r) => ['running', 'paused'].includes(r.status) && r.devices.some((d) => procedure.devices.includes(d)));
		if (busy) throw new Error(`${procedure.devices.join(', ')} is reserved by the run ${busy.id} (${busy.procedure})`);
		const run: RunInfo = {
			id: `r${String(this.next++).padStart(4, '0')}`, procedure: procedure.name, file: procedure.file, source_hash: 'demo', params, devices: procedure.devices, caller: 'ui',
			started: Date.now() / 1000, ended: null, status: 'running', progress: { done: 0, total: null, label: null }, message: null, error: null, result: null, reason: null, preset,
		};
		this.runs.set(run.id, run);
		this.publish(run);
		this.script(run);
		return run;
	}
	startPreset(id: string, params: Record<string, unknown>) {
		const preset = PRESETS.find((p) => p.id === id);
		if (!preset) throw new Error(`There is no preset ${id}`);
		return this.start(preset.procedure, { ...preset.params, ...params }, id);
	}

	/** What the run does, in steps of one tick (a quarter of a second of the demo). */
	private script(run: RunInfo) {
		const step = 0.25;
		let steps: { label: string; seconds: number; act?: () => void }[] = [];
		let finish: () => void = () => undefined;
		if (run.procedure === 'detuning_scan') {
			const rf = this.ctx.device(String(run.devices[0] ?? 'rf'));
			const channel = Number(run.params.channel ?? 0);
			const start = rf?.channel(channel).frequency as number;
			const offsets = (Array.isArray(run.params.offsets_khz) ? run.params.offsets_khz : []) as number[];
			const seconds = Math.min(Number(run.params.duration_s ?? 60), 60) / SPEED * 4;
			steps = offsets.map((offset, i) => ({
				label: `${offset} kHz`, seconds,
				act: () => { rf?.setChannel(channel, 'frequency', start + offset * 1e3); if (this.recorder.status.active) this.recorder.stop(); this.recorder.start(`${run.params.name ?? 'scan'}_${String(i).padStart(3, '0')}`, null, `run:${run.id}`); },
			}));
			finish = () => { rf?.setChannel(channel, 'frequency', start); if (this.recorder.status.active) this.recorder.stop(); };
		} else if (run.procedure === 'timed_recording') {
			const total = Number(run.params.duration_s ?? 30);
			steps = [{ label: 'recording', seconds: Math.max(2, total / SPEED), act: () => { if (!this.recorder.status.active) this.recorder.start(String(run.params.name ?? ''), null, `run:${run.id}`); } }];
			finish = () => { if (this.recorder.status.active) this.recorder.stop(); };
		} else {
			steps = [{ label: 'working', seconds: 4 }];
		}
		this.finishers.set(run.id, finish);
		let index = 0, left = 0;
		this.timers.set(run.id, setInterval(() => {
			const current = this.runs.get(run.id)!;
			if (current.status === 'paused') return;
			if (left <= 0) {
				if (index >= steps.length) { this.end(run, 'finished'); return; }
				const next = steps[index]!;
				left = next.seconds;
				next.act?.();
				current.message = next.label;
			}
			left -= step;
			if (left <= 0) index += 1;
			current.progress = { done: Math.min(index, steps.length), total: steps.length, label: current.message };
			this.publish(current);
		}, step * 1000));
	}
	private end(run: RunInfo, status: string, reason: string | null = null) {
		clearInterval(this.timers.get(run.id));
		this.timers.delete(run.id);
		this.finishers.get(run.id)?.();
		this.finishers.delete(run.id);
		const done = this.runs.get(run.id)!;
		done.status = status; done.ended = Date.now() / 1000; done.reason = reason; done.message = status === 'finished' ? 'Done' : reason;
		this.publish(done);
	}
	abort(id: string) {
		const run = this.runs.get(id);
		if (!run || run.ended) return null;
		this.end(run, 'aborted', 'Aborted by you');
		return null;
	}
	pause(id: string, paused: boolean) {
		const run = this.runs.get(id);
		if (!run || run.ended) return null;
		run.status = paused ? 'paused' : 'running';
		this.publish(run);
		return null;
	}
}
