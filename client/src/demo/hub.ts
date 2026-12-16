// The demo's connection: what a server answers, in the browser. The store talks to a `Hub` (store.ts); this one has the example workspace of
// a real server (fixtures.json) and simulated instruments (devices.ts), keeps the layouts in this browser, and says "not in the demo" to
// everything else. Streams (oscilloscope, camera) come from streams.ts.
import { HubConnectionState } from '@microsoft/signalr';
import type { DeviceEntry } from '../api';
import { channelLists, invertedFrom, labelOf, labelsFrom, snakeName } from '../channelNames';
import type { DeviceInfo, Hub, RecordingStatus, Schema, ServerInfo } from '../store';
import { behaviourOf, type Behaviour, genericAction, SimDevice } from './devices';
import { LookupError, NotInTheDemo } from './errors';
import { History, Recorder, Runs } from './extras';
import fixtures from './fixtures.json';
import demoViews from './views.json';
import { createServerSettings } from './server';

const TICK_MS = 100;

type Handler = (...args: unknown[]) => void;

export { NotInTheDemo };

let current: DemoHub | null = null;
/** The running demo (for the streams, which read the devices' state). */
export const demoHub = (): DemoHub => current ?? (() => { throw new Error('The demo is not running'); })();
export type DemoHub = Hub & { device(id: string): SimDevice | undefined };

export function createDemoHub(): DemoHub {
	const handlers = new Map<string, Handler[]>();
	const emit = (event: string, ...args: unknown[]) => (handlers.get(event) ?? []).forEach((h) => h(...args));

	let version = Date.now() * 100;
	const devices = new Map<string, SimDevice>();
	const behaviours = new Map<string, Behaviour>();
	const registry = { get: (id: string) => devices.get(id) };
	for (const [id, info] of Object.entries(fixtures.list_devices as unknown as Record<string, DeviceInfo>)) {
		devices.set(id, new SimDevice(id, { ...info, version: ++version }, registry));
		behaviours.set(id, behaviourOf(info));
	}
	// the behaviours set their starting values before anybody looks
	for (const [id, device] of devices) { behaviours.get(id)?.start?.(device); device.pending = {}; device.info = { ...device.info, version: ++version }; }
	const history = new History((id) => devices.get(id), devices.keys());

	// --- the layouts: the example view, and what the visitor changed (in memory: a reload starts again, so there are never widgets of devices that no longer exist) ---
	// views.json is the demo's own (not recorded: a recording would take whatever the workspace of that computer shows)
	const exampleViews: Record<string, string> = Object.fromEntries(Object.entries(demoViews).map(([id, view]) => [id, JSON.stringify(view)]));
	let views: Record<string, string> = { ...exampleViews };
	const removed = new Set<string>(); // deleted examples stay gone for this visit
	const saveViews = () => emit('views', views);

	// --- time ---
	let last = performance.now();
	const timer = setInterval(() => {
		const now = performance.now();
		const dt = Math.min(1, (now - last) / 1000);
		last = now;
		for (const [id, device] of devices) {
			behaviours.get(id)?.tick?.(device, now, dt);
			if (Object.keys(device.pending).length === 0) continue;
			const patch = { set: device.pending };
			history.record(id, device.pending);
			device.pending = {};
			device.info = { ...device.info, revision: ++device.revision, version: ++version };
			emit('device_patch', id, device.revision, patch, device.info.version);
		}
		history.flush();
	}, TICK_MS);

	/** the channels an action addresses: a part's action ("generator.set_frequency") its part's, else the device's own */
	const channelsOf = (device: SimDevice, action: string) => (action.includes('.') ? device.state[action.split('.')[0]!]?.channels : device.state.channels) ?? [];
	const channelIndex = (device: SimDevice, channel: number | string, action: string): number => {
		const list = channelsOf(device, action) as { name?: string }[];
		const index = typeof channel === 'number' ? channel : list.findIndex((c) => c.name === channel);
		if (!(index >= 0 && index < list.length)) throw new RangeError(`${device.id} has no channel ${JSON.stringify(channel)}`);
		return index;
	};
	const call = (id: string, name: string, args: unknown[], channel?: number | string) => {
		const device = devices.get(id);
		if (!device) throw new LookupError(`There is no device ${id}`);
		const action = behaviours.get(id)?.actions?.[name] ?? genericAction(name);
		const schema = device.info.schema?.actions.find((a) => a.name === name);
		if (!schema) throw new LookupError(`${id} has no action ${name}`);
		const ofChannel = schema.of_channel ?? schema.params[0]?.name === 'channel';
		if (ofChannel) {
			const index = channel === undefined ? (channelsOf(device, name).length === 1 ? 0 : -1) : channelIndex(device, channel, name);
			if (index < 0) throw new TypeError(`${id}.${name} needs a channel`);
			action(device, index, ...args);
		} else {
			action(device, -1, ...args);
		}
		return null;
	};

	/** Stopping and starting a device (nothing real happens: the simulation stays, the page shows the lifecycle) */
	const setStatus = (id: string, status: string) => {
		const device = devices.get(id);
		if (!device) throw new LookupError(`There is no device ${id}`);
		device.info = { ...device.info, status, version: ++version, revision: ++device.revision };
		emit('device', id, device.info);
		return null;
	};
	const recorder = new Recorder({ emit, device: (id) => devices.get(id) });
	const runs = new Runs({ emit, device: (id) => devices.get(id) }, recorder);


	// --- adding, changing and removing devices: every driver that ran simulated on a real server (drivers.json, loaded when it is needed) ---
	const entries = structuredClone(fixtures.list_device_entries) as unknown as Record<string, DeviceEntry>;
	type DriverData = Record<string, { schema: Schema; info: DeviceInfo | null }>;
	const driverData = async () => (await import('./drivers.json')).default as unknown as DriverData;
	/** The labels and the turned channels of the options ("channel_names", "inverted_channels") put into the device's state, as the host does. */
	const applyConfig = (device: SimDevice, config: Record<string, unknown> | null | undefined) => {
		const labels = labelsFrom(config?.channel_names), inverted = invertedFrom(config?.inverted_channels);
		for (const { path, channels } of channelLists(device.state)) {
			channels.forEach((_, i) => {
				const text = labels[path]?.[i]?.trim();
				if (text) { device.set(`${path}.${i}.label`, labelOf(text)); device.set(`${path}.${i}.name`, snakeName(labelOf(text)) || `channel_${i}`); }
				if (path in inverted || 'is_inverted' in channels[i]!) device.set(`${path}.${i}.is_inverted`, inverted[path]?.[i] === true);
			});
		}
	};
	const announce = (device: SimDevice) => {
		device.pending = {};
		device.info = { ...device.info, revision: ++device.revision, version: ++version };
		emit('device', device.id, device.info);
	};
	const checkId = (id: string) => { if (!/^[a-z][a-z0-9_]*$/.test(id)) throw new TypeError('The id is lower case letters, digits and _, starting with a letter (it is the name in scripts)'); };
	const addDevice = async (id: string, entry: Partial<DeviceEntry>) => {
		checkId(id);
		if (devices.has(id)) throw new RangeError(`There is already a device ${id}`);
		const driver = entry.driver;
		if (!driver) throw new NotInTheDemo('Adding a device from a file or a package');
		const item = (await driverData())[driver];
		if (!item?.info) throw new NotInTheDemo(`The driver ${driver}`);
		const info = structuredClone(item.info) as DeviceInfo;
		const device = new SimDevice(id, { ...info, schema: { ...info.schema!, id }, version: ++version }, registry);
		devices.set(id, device);
		const behaviour = behaviourOf(info);
		behaviours.set(id, behaviour);
		behaviour.start?.(device);
		applyConfig(device, entry.config);
		entries[id] = { file: null, driver, python: null, config: null, description: null, ...entry };
		announce(device);
		return null;
	};
	const updateDevice = (id: string, entry: Partial<DeviceEntry>) => {
		const device = devices.get(id);
		if (!device) throw new LookupError(`There is no device ${id}`);
		entries[id] = { ...(entries[id] ?? { file: null, driver: null, python: null, config: null, description: null }), ...entry };
		applyConfig(device, entry.config);
		announce(device);
		return null;
	};
	const removeDevice = (id: string) => {
		if (!devices.delete(id)) throw new LookupError(`There is no device ${id}`);
		behaviours.delete(id);
		delete entries[id];
		emit('device_removed', id);
		return null;
	};
	/** The drivers of the lists: only those the demo can run (the list of a real server has more). */
	const offered = async <T,>(list: T[], name: (item: T) => string) => { const data = await driverData(); return list.filter((item) => data[name(item)]?.info); };

	const methods: Record<string, (...args: any[]) => unknown> = { // eslint-disable-line @typescript-eslint/no-explicit-any
		list_devices: () => Object.fromEntries([...devices].map(([id, d]) => [id, d.info])),
		get_device: (id: string) => devices.get(id)?.info ?? null,
		get_info: (): ServerInfo => ({ workspace: 'Demo', devices_file: true, version: 'demo', workspace_problems: [] }),
		get_update: () => null,
		get_recording: (): RecordingStatus => recorder.status,
		start_recording: (name: string, tags: Record<string, unknown> | null) => recorder.start(name, tags),
		stop_recording: () => recorder.stop(),
		discard_recording: () => recorder.stop(),
		take_snapshot: () => null,
		get_tag_suggestions: () => [
			{ key: 'measurement', count: 42, numeric: false, values: ['ground_state', 'calibration', 'noise_floor'] },
			{ key: 'expected_peak', count: 31, numeric: true, unit: 'kHz', values: [] },
			{ key: 'sample', count: 12, numeric: false, values: ['bead_1', 'bead_2'] },
		],
		list_runs: () => runs.list(),
		start_procedure: (name: string, params: Record<string, unknown>) => runs.start(name, params ?? {}),
		start_preset: (id: string, params: Record<string, unknown>) => runs.startPreset(id, params ?? {}),
		abort_run: (id: string) => runs.abort(id),
		pause_run: (id: string) => runs.pause(id, true),
		resume_run: (id: string) => runs.pause(id, false),
		get_history: (id: string, path: string, since: number, until: number, maxPoints: number) => history.get(id, path, since, until, maxPoints),
		list_widgets: () => ({ widgets: [], css_version: '', problem: null }),
		list_views: () => Object.fromEntries(Object.entries(views).filter(([id]) => !removed.has(id))),
		save_view: (id: string, json: string) => { views = { ...views, [id]: json }; removed.delete(id); saveViews(); return null; },
		delete_view: (id: string) => { const { [id]: _gone, ...rest } = views; views = rest; removed.add(id); saveViews(); return null; },
		list_device_entries: () => entries,
		get_device_entry: (id: string) => { const e = entries[id]; if (!e) throw new LookupError(`There is no device ${id}`); return e; },
		find_channel_name_uses: () => ({}),
		add_device: addDevice,
		update_device: updateDevice,
		remove_device: removeDevice,
		describe_driver: async (name: string) => { const item = (await driverData())[name]; if (!item) throw new LookupError(`There is no driver ${name}`); return item.schema; },
		list_plugins: () => fixtures.list_plugins,
		list_device_files: () => fixtures.list_device_files,
		list_shipped_drivers: () => offered(fixtures.list_shipped_drivers as { name: string }[], (d) => d.name),
		list_drivers: () => offered(fixtures.list_drivers as { driver: string }[], (d) => d.driver),
		stop_device: (id: string) => setStatus(id, 'stopped'),
		start_device: (id: string) => setStatus(id, 'ready'),
		restart_device: (id: string) => setStatus(id, 'ready'),
		list_procedures: () => fixtures.list_procedures,
		list_presets: () => fixtures.list_presets,
		subscribe_logs: () => null,
		unsubscribe_logs: () => null,
		get_logs: () => [],
		...createServerSettings(emit, { get: () => recorder.status.numbering !== false, set: (on) => { recorder.status = { ...recorder.status, numbering: on }; emit('recording', recorder.status); } }),
		action: (id: string, name: string, args: unknown[]) => call(id, name, args ?? []),
		channel_action: (id: string, channel: number | string, name: string, args: unknown[]) => call(id, name, args ?? [], channel),
	};

	return (current = {
		state: HubConnectionState.Connected,
		device: (id) => devices.get(id),
		on: (event, handler) => void handlers.set(event, [...(handlers.get(event) ?? []), handler as Handler]),
		invoke: async <T,>(method: string, ...args: unknown[]) => {
			const handler = methods[method];
			if (!handler) { console.debug(`[demo] not available: ${method}`); throw new NotInTheDemo(method.replace(/_/g, ' ')); }
			return handler(...args) as T;
		},
		stop: async () => clearInterval(timer),
	});
}
