// The simulated instruments of the demo: what a device does when it is told something, and how its values move by themselves. They start
// from the real answers of a server (fixtures.json) and follow the same state shapes, actions and units as the drivers, so the dashboard
// cannot tell them from the real ones. Not a copy of the drivers: only as much physics as it takes to look alive.
import { applyPatch, type Patch } from '../patch';
import type { DeviceInfo } from '../store';
import { resolutionBandwidth } from './scope';

export type Changes = Record<string, unknown>;

/** One simulated device: its snapshot, and the changes since the last announcement (sent as one patch by the hub). */
export class SimDevice {
	pending: Changes = {};
	revision = 1;
	/** a behaviour's own bookkeeping */
	since = 0;
	/** called when the picture of an instrument has to start anew (an averaged spectrum) */
	onReset?: () => void;
	jogs?: Record<number, { speed: number; until: number }>;
	constructor(
		readonly id: string,
		public info: DeviceInfo,
		private readonly registry: Registry,
	) {}
	get state(): any { return this.info.state; } // eslint-disable-line @typescript-eslint/no-explicit-any
	other(id: string): SimDevice | undefined { return this.registry.get(id); }
	/** Sets a value of the state by its path ("channels.1.pressure"). */
	set(path: string, value: unknown) {
		const patch: Patch = { set: { [path]: value } };
		this.info = { ...this.info, state: applyPatch(this.info.state!, patch) };
		this.pending[path] = value;
	}
	channel(index: number): any { return this.state.channels[index]; } // eslint-disable-line @typescript-eslint/no-explicit-any
	setChannel(index: number, field: string, value: unknown) { this.set(`channels.${index}.${field}`, value); }
}
export type Registry = { get(id: string): SimDevice | undefined };

/** `channel` is the index of the channel an action of a channel was called on. */
export type ActionFn = (device: SimDevice, channel: number, ...args: any[]) => void; // eslint-disable-line @typescript-eslint/no-explicit-any
export type Behaviour = {
	actions?: Record<string, ActionFn>;
	/** Called about every 100 ms; `dt` in seconds. */
	tick?: (device: SimDevice, now: number, dt: number) => void;
	/** Set once at the start, on top of what the fixtures hold. */
	start?: (device: SimDevice) => void;
};

const gauss = () => { let u = 0; for (let i = 0; i < 6; i++) u += Math.random(); return (u - 3) / 0.7071; };
const toward = (value: number, target: number, step: number) => (Math.abs(target - value) <= step ? target : value + Math.sign(target - value) * step);

// --- vacuum: the pumps decide where the pressure goes (the demo's dashboard has both) ------------------------------------------
const pumpsRunning = (device: SimDevice) => {
	const turbo = device.other('turbo');
	if (!turbo) return 1; // nothing to follow: the pressure stays where it is
	const speeds = (turbo.state.channels as { actual_speed: number; target_speed: number }[]).map((c) => c.actual_speed / (c.target_speed || 1));
	return Math.min(1, Math.min(...speeds));
};

const pressure: Behaviour = {
	start(device) {
		if (device.state.channels?.[0]?.pressure != null) device.set('channels.0.pressure', 0.037);
		if (device.state.channels?.[1]?.pressure != null) device.set('channels.1.pressure', 1.8e-8);
	},
	tick(device, now, dt) {
		device.since += dt;
		if (device.since < 0.5) return; // a controller sends a line every second or so
		const spent = device.since;
		device.since = 0;
		const f = pumpsRunning(device);
		// on a log scale toward what the pumps allow: fore vacuum 0.037 mbar and chamber 1.8e-8 with them at speed, 5 and 1e-3 without
		const goals = [Math.log10(0.037) * f + Math.log10(5) * (1 - f), Math.log10(1.8e-8) * f + Math.log10(1e-3) * (1 - f)];
		goals.forEach((goal, i) => {
			const ch = device.channel(i);
			if (ch.pressure === null) return;
			const here = Math.log10(ch.pressure);
			const next = toward(here, goal, 0.25 * spent) + 0.012 * gauss();
			device.setChannel(i, 'pressure', Number(Math.pow(10, next).toPrecision(5)));
		});
	},
	actions: {
		set_gauge_on(device, channel, isOn: boolean) {
			if (device.channel(channel).is_on === null) throw new Error('This gauge cannot be switched on and off');
			device.setChannel(channel, 'is_on', Boolean(isOn));
			device.setChannel(channel, 'status', isOn ? 'ok' : 'off');
		},
	},
};

const turbo: Behaviour = {
	start(device) {
		for (const i of [0, 1]) { device.setChannel(i, 'is_running', true); device.setChannel(i, 'actual_speed', 1000); device.setChannel(i, 'current', 0.31); device.setChannel(i, 'power', 7.4); }
	},
	tick(device, _now, dt) {
		device.state.channels.forEach((ch: any, i: number) => { // eslint-disable-line @typescript-eslint/no-explicit-any
			const goal = ch.is_running ? ch.target_speed * (ch.is_standby ? 0.66 : 1) : 0;
			if (ch.actual_speed === goal && ch.current === (goal ? 0.31 : 0)) return;
			const speed = toward(ch.actual_speed, goal, (goal > ch.actual_speed ? 80 : 120) * dt);
			device.setChannel(i, 'actual_speed', speed);
			const accelerating = speed < goal ? 1 : 0;
			const current = speed === 0 ? 0 : Number((0.31 + 0.9 * accelerating).toFixed(2));
			device.setChannel(i, 'current', current);
			device.setChannel(i, 'power', Number((current * ch.voltage).toFixed(1)));
		});
	},
	actions: {
		start(device, channel) { device.setChannel(channel, 'is_running', true); },
		stop(device, channel) { device.setChannel(channel, 'is_running', false); device.setChannel(channel, 'is_standby', false); },
		set_speed(device, channel, speed: number) { device.setChannel(channel, 'target_speed', Number(speed)); },
		set_standby(device, channel, isStandby: boolean) { device.setChannel(channel, 'is_standby', Boolean(isStandby)); },
	},
};

// --- a source of radio frequency ---------------------------------------------------------------------------------------------------
const generator: Behaviour = {
	actions: {
		set_frequency(device, channel, frequency: number) { device.setChannel(channel, 'frequency', Number(frequency)); },
		set_power(device, channel, power: number) { device.setChannel(channel, 'power', Number(power)); },
		set_on(device, channel, isOn: boolean) { device.setChannel(channel, 'is_on', Boolean(isOn)); },
	},
};

// --- stages: a move takes the time it would take (the waveplates are quick, the nano positioners slow) -----------------------------
const rate = (ch: any) => (ch.velocity ?? ((ch.speed ?? 100) / 100) * 90); // eslint-disable-line @typescript-eslint/no-explicit-any
const positioner: Behaviour = {
	tick(device, now, dt) {
		device.state.channels.forEach((ch: any, i: number) => { // eslint-disable-line @typescript-eslint/no-explicit-any
			const jog = device.jogs?.[i];
			if (jog && now < jog.until) {
				const position = ch.actual_position + jog.speed * rate(ch) * dt;
				device.setChannel(i, 'actual_position', Number(position.toFixed(4)));
				device.setChannel(i, 'target_position', Number(position.toFixed(4)));
				if (!ch.is_moving) device.setChannel(i, 'is_moving', true);
				return;
			}
			if (jog) { delete device.jogs![i]; device.setChannel(i, 'is_moving', false); return; }
			if (!ch.is_moving) return;
			const position = toward(ch.actual_position, ch.target_position, rate(ch) * dt);
			device.setChannel(i, 'actual_position', Number(position.toFixed(4)));
			if (position === ch.target_position) device.setChannel(i, 'is_moving', false);
		});
	},
	actions: {
		set_position(device, channel, position: number) { device.setChannel(channel, 'target_position', Number(position)); device.setChannel(channel, 'is_moving', true); },
		move_by(device, channel, distance: number) {
			device.setChannel(channel, 'target_position', Number((device.channel(channel).target_position + Number(distance)).toFixed(4)));
			device.setChannel(channel, 'is_moving', true);
		},
		stop(device, channel) {
			delete device.jogs?.[channel];
			device.setChannel(channel, 'target_position', device.channel(channel).actual_position);
			device.setChannel(channel, 'is_moving', false);
		},
		home(device, channel) {
			device.setChannel(channel, 'target_position', 0);
			device.setChannel(channel, 'is_moving', true);
			if ('is_referenced' in device.channel(channel)) device.setChannel(channel, 'is_referenced', true);
		},
		calibrate(device, channel) { if ('is_referenced' in device.channel(channel)) device.setChannel(channel, 'is_referenced', true); },
		set_speed(device, channel, percent: number) { device.setChannel(channel, 'speed', Number(percent)); },
		set_velocity(device, channel, velocity: number) { device.setChannel(channel, 'velocity', Number(velocity)); },
		set_mode(device, channel, mode: string) { device.setChannel(channel, 'mode', mode); },
		jog(device, channel, speed: number) {
			device.jogs ??= {};
			device.jogs[channel] = { speed: Math.max(-1, Math.min(1, Number(speed))), until: performance.now() + 250 };
		},
		update_positions() {},
	},
};


// --- oscilloscopes: the picture is made by scope.ts when a client asks for the display stream; here are the settings ------------------
const updateBandwidth = (d: SimDevice) => d.set('fft_resolution_bandwidth', Number(resolutionBandwidth(d.state.fft_window_function, d.state.fft_length, d.state.sample_rate).toPrecision(9)));
const oscilloscope: Behaviour = {
	start(device) {
		device.set('ffts_per_second', 90);
		if (device.info.schema?.class === 'ParticleTracker') {
			// as the driver sets them at its start: the frame rate is the sample rate, and each channel's axis suits what it measures (range in thousandths)
			device.set('sample_rate', 200);
			[[320, 200000], [240, 150000], [2000, 2500000], [52000, 60000000], [0.5, 1000]].forEach(([offset, range], i) => { device.setChannel(i, 'offset', offset); device.setChannel(i, 'range', range); });
		}
		updateBandwidth(device);
	},
	tick(device) {
		// the tracker measures the camera's frames: when the camera stops, it stops with it (and says why, as the driver does)
		if (device.info.schema?.class !== 'ParticleTracker' || !device.state.is_running) return;
		const camera = device.other('camera');
		if (camera && !camera.state.is_running) { device.set('is_running', false); device.set('stop_reason', 'The camera stopped.'); }
	},
	actions: {
		start(device) {
			device.set('is_running', true);
			device.set('stop_reason', null);
			if (device.info.schema?.class === 'ParticleTracker') device.other('camera')?.set('is_running', true); // it starts the camera it watches
		},
		stop(device) { device.set('is_running', false); },
		set_active(device, channel, isActive: boolean) { device.setChannel(channel, 'is_active', Boolean(isActive)); device.onReset?.(); },
		set_range(device, channel, range: number) { device.setChannel(channel, 'range', Number(range)); },
		set_coupling(device, channel, coupling: string) { device.setChannel(channel, 'coupling', coupling); },
		set_sample_rate(device, _c, rate: number) { device.set('sample_rate', Number(rate)); updateBandwidth(device); device.onReset?.(); },
		set_fft_length(device, _c, length: number) { device.set('fft_length', Number(length)); updateBandwidth(device); device.onReset?.(); },
		set_display_mode(device, _c, mode: string) { device.set('display_mode', mode); },
		set_fft_averaging_duration(device, _c, duration: number) { device.set('fft_averaging_duration', Number(duration)); device.onReset?.(); },
		set_fft_window_function(device, _c, name: string) { device.set('fft_window_function', name); updateBandwidth(device); device.onReset?.(); },
		reset_fft_storage(device) { device.onReset?.(); },
		set_record_data(device, _c, record: boolean) { device.set('record_data', Boolean(record)); },
		'generator.set_frequency'(device, channel, frequency: number) { device.set(`generator.channels.${channel}.frequency`, Number(frequency)); },
		'generator.set_power'(device, channel, power: number) { device.set(`generator.channels.${channel}.power`, Number(power)); },
		'generator.set_on'(device, channel, isOn: boolean) { device.set(`generator.channels.${channel}.is_on`, Boolean(isOn)); },
	},
};


// --- cameras: the picture is made by camera.ts; here are the settings and the counters ----------------------------------------------
const camera: Behaviour = {
	tick(device, _now, dt) {
		if (!device.state.is_running) return;
		device.since += dt;
		if (device.since < 0.5) return;
		const rate = device.state.frame_rate_target || Math.min(200, 1000 / device.state.exposure);
		device.since = 0;
		device.set('frame_rate', Number((rate * (1 + 0.004 * gauss())).toFixed(2)));
		device.set('frames_acquired', device.state.frames_acquired + Math.round(rate * 0.5));
		device.set('buffer_usage', Number((0.02 + 0.01 * Math.random()).toFixed(3)));
	},
	actions: {
		start(device) { device.set('is_running', true); device.set('frames_acquired', 0); },
		stop(device) { device.set('is_running', false); device.set('frame_rate', 0); },
		set_exposure(device, _c, exposure: number) { device.set('exposure', Math.max(device.state.exposure_min, Math.min(device.state.exposure_max, Number(exposure)))); },
		set_frame_rate(device, _c, rate: number) { device.set('frame_rate_target', Number(rate)); },
		set_roi(device, _c, x: number, y: number, width: number, height: number) { device.set('roi', { x, y, width, height }); },
		set_processing(device, _c, mode: string, frames: number, normalizePower: boolean) { device.set('processing', { ...device.state.processing, mode, frames, normalize_power: normalizePower }); },
		take_reference(device) { device.set('has_reference', true); },
		clear_reference(device) { device.set('has_reference', false); },
		set_record_data(device, _c, record: boolean) { device.set('record_data', Boolean(record)); },
	},
};


// --- any other device: what its profile's actions say, done to the state ------------------------------------------------------------
// A driver the demo has no physics for (lasers, power supplies, analog inputs, a polarimeter, ...) still answers: `set_x` puts the value into
// the field that holds it (`target_x`, `x` or `is_x`, of the channel or of the device or part the action belongs to), and the reading that
// follows a set value (`actual_x`) goes toward it. Nothing is made up beyond that.
const holderOf = (device: SimDevice, name: string, channel: number) => {
	const dot = name.lastIndexOf('.');
	const base = dot >= 0 ? name.slice(0, dot) : '';
	const owner = base ? base.split('.').reduce((node: any, key) => node?.[key], device.state) : device.state; // eslint-disable-line @typescript-eslint/no-explicit-any
	const path = channel >= 0 ? `${base ? `${base}.` : ''}channels.${channel}` : base;
	return { holder: channel >= 0 ? owner?.channels?.[channel] : owner, path, verb: name.slice(dot + 1) };
};
export const genericAction = (name: string): ActionFn => (device, channel, ...args) => {
	const { holder, path, verb } = holderOf(device, name, channel);
	if (!holder) return;
	const put = (field: string, value: unknown) => device.set(path ? `${path}.${field}` : field, value);
	if (verb === 'start' || verb === 'stop') { if ('is_running' in holder) put('is_running', verb === 'start'); return; }
	if (!verb.startsWith('set_')) return; // a command (clear, calibrate, ...) has nothing to show here
	const x = verb.slice(4);
	const field = [`target_${x}`, x, `is_${x}`].find((f) => f in holder);
	if (!field) return;
	const value = args[0];
	put(field, typeof holder[field] === 'boolean' ? Boolean(value) : typeof holder[field] === 'number' && value !== null ? Number(value) : value);
};
const generic: Behaviour = {
	tick(device, _now, dt) {
		const move = (holder: any, path: string) => { // eslint-disable-line @typescript-eslint/no-explicit-any
			for (const key of Object.keys(holder)) {
				if (!key.startsWith('target_')) continue;
				const actual = `actual_${key.slice(7)}`;
				if (typeof holder[key] !== 'number' || typeof holder[actual] !== 'number') continue;
				const goal = holder.is_on === false || holder.is_running === false ? 0 : holder[key];
				if (holder[actual] === goal) continue;
				const next = Math.abs(goal - holder[actual]) < 1e-3 * (Math.abs(goal) + 1) ? goal : holder[actual] + (goal - holder[actual]) * Math.min(1, 3 * dt);
				device.set(path ? `${path}.${actual}` : actual, Number(next.toPrecision(6)));
			}
		};
		move(device.state, '');
		for (const { path, channels } of listsOf(device.state)) channels.forEach((c, i) => move(c, `${path}.${i}`));
	},
};
const listsOf = (state: any): { path: string; channels: any[] }[] => { // eslint-disable-line @typescript-eslint/no-explicit-any
	const found: { path: string; channels: any[] }[] = []; // eslint-disable-line @typescript-eslint/no-explicit-any
	const walk = (node: any, path: string) => { // eslint-disable-line @typescript-eslint/no-explicit-any
		for (const [key, value] of Object.entries(node ?? {})) {
			const here = path ? `${path}.${key}` : key;
			if (key === 'channels' && Array.isArray(value)) found.push({ path: here, channels: value });
			else if (value && typeof value === 'object' && !Array.isArray(value)) walk(value, here);
		}
	};
	walk(state, '');
	return found;
};

/** The behaviour of a device by the profile it has (and, for what is not in a profile, its class). */
export function behaviourOf(info: DeviceInfo): Behaviour {
	const profiles = (info.schema?.profiles ?? []).map((p) => p.name);
	if (info.schema?.class === 'PfeifferTpg') return pressure;
	if (profiles.includes('oscilloscope')) return oscilloscope;
	if (profiles.includes('camera')) return camera;
	if (profiles.includes('turbo_pump')) return turbo;
	if (profiles.includes('frequency_generator')) return generator;
	if (profiles.includes('positioner')) return positioner;
	return generic;
}
