import { HubConnection, HubConnectionBuilder, HubConnectionState } from '@microsoft/signalr';
import { MessagePackHubProtocol } from '@microsoft/signalr-protocol-msgpack';
import { useRef, useSyncExternalStore } from 'react';
import { applyPatch, Patch } from './patch';

/** The wire protocol this client speaks; the server refuses a version it does not understand. */
export const PROTOCOL = 2;

export type Param = { name: string; type: string; default: unknown; required: boolean; /** picked from a list: `"serial_ports"` (the serial ports of the server's computer), `"ip_addresses"` (the instruments that the DHCP server for instruments gives an address to), `"devices"` / `"devices:<profile>"` (the devices of this server, with that profile), `"lookup"` (the driver's own method finds them: `list_choices`); `null` or missing: typed */ choices?: string | null; /** options the list depends on (a C# driver's `DependsOn`): sent with the request (`list_choices_for`), looked up again when they change */ choices_depend_on?: string[] | null; /** the only values it takes (a `Literal[...]`, an `Enum` or a `Choices([...])` of a Python driver) */ values?: unknown[]; /** what the dialog shows for each of `values`, when it is not the value itself (`Choices([("auto", "From *IDN?")])`) */ labels?: string[]; /** it may be null (`float | None`) */ nullable?: boolean; /** the comment behind the option in the driver: the help text under it in the device dialog */ doc?: string | null };
/** `of_channel`: an action of one channel (its first parameter is `channel`, given apart from the arguments); missing from an older worker. */
export type ActionSchema = { name: string; doc: string | null; params: Param[]; of_channel?: boolean };
export const isChannelAction = (action: ActionSchema): boolean => action.of_channel ?? action.params[0]?.name === 'channel';
export type Schema = {
	id: string;
	class: string;
	doc: string | null;
	config: Param[];
	actions: ActionSchema[];
	persist: string[];
	/** The profiles the device conforms to, and the units of its state fields by path ("channels.*.pressure": "mbar"). */
	/** `at`: the state key under which the profile's fields live (a device that is two things at once, e.g. oscilloscope + generator). */
	profiles?: { name: string; version: number; at?: string }[];
	units?: Record<string, string>;
	streams?: string[];
	/** A built-in widget of the client for this device (e.g. "oscilloscope"); without one the generated card is used. */
	widget?: string | null;
	/** What a newer LabOrchestra offers that the device's file does not use yet (the server lists them in .laborchestra/improvements.md). */
	improvements?: { id: string; reason: string }[];
	/** "service": a background task (shown in its own section, kept off the dashboards); an instrument is a "device". */
	kind?: 'device' | 'service';
};
export type DeviceInfo = {
	status: string;
	error: string | null;
	/** The latest error or offline reason, kept while the device starts again (then `error` is empty), until it is ready or stopped: so that it can be read and copied. */
	last_error?: string | null;
	last_error_at?: string | null;
	schema: Schema | null;
	/** "service" for a background service; known even when it never registered (it failed to start). */
	kind?: string | null;
	state: Record<string, unknown> | null;
	revision: number;
	/** The device file changed after the device started. */
	changed?: boolean;
	/** The file of the device was removed or renamed: it runs on what it loaded and will not start again. */
	file_missing?: boolean;
	/** Dependencies its environment could not get (not on PyPI, not in the workspace's vendor folder). */
	missing_packages?: string[] | null;
	/** Set while the worker uses much memory or keeps a processor core busy (not an error: the device runs). */
	resources?: { memory_mb: number; cpu_cores: number; cpu_share: number; high_memory: boolean; high_cpu: boolean } | null;
	/** The device runs in somebody's editor (laborchestra dev), not in a worker of the server. */
	in_editor?: boolean;
	/** Counts every change on the server; a snapshot that is older than what we have is ignored. */
	version?: number;
};
/** A background task rather than an instrument. */
export const isService = (info: { kind?: string | null; schema?: { kind?: string } | null } | undefined) => (info?.schema?.kind ?? info?.kind) === 'service';
export type ConnectionState = 'login' | 'connecting' | 'connected' | 'reconnecting';
export type LogEntry = {
	seq: number;
	time: string;
	level: string;
	source: string;
	logger: string;
	message: string;
	traceback: string | null;
};
/** The recording in progress (active: false when none). */
export type RecordingStatus = { active: boolean; name?: string; start_time?: string; elapsed_s?: number; events?: number; /** names get a running number in front */ numbering?: boolean; /** who started it: ui, script, run:<id>, ... */ started_by?: string; tags?: Record<string, unknown>; /** units of tags typed with one: "833 kHz" is tag 833, unit kHz */ tag_units?: Record<string, string> };
/** A run of a procedure. */
export type RunInfo = {
	preset?: string | null;
	id: string;
	procedure: string;
	file: string;
	source_hash: string;
	params: Record<string, unknown>;
	devices: string[];
	caller: string;
	started: number;
	ended: number | null;
	status: string;
	progress: { done: number; total: number | null; label: string | null } | null;
	message: string | null;
	error: { type: string; message: string; traceback?: string } | null;
	result: unknown;
	reason: string | null;
	/** What the procedure reported with lab.report(...): a message, a picture (image: its MIME type; the bytes come from get_report_image), or both. */
	reports?: ReportEntry[];
};
export type ReportEntry = { n: number; time: number; title: string | null; text: string | null; image: string | null };
/** A report as the server announces it: the run, its procedure, who started it, the entry. */
export type ReportEvent = { run: string; procedure: string; caller: string; entry: ReportEntry };
/** A run that has not reached an outcome yet (its process may still be shutting down for a moment after that). */
export const runIsActive = (run: RunInfo) => ['preparing', 'starting', 'running', 'paused', 'aborting'].includes(run.status);
/** `workspace_problems`: workspace files the server could not read (devices.json; broken views come with the views); each stays untouched until it is fixed. */
export type ServerInfo = { workspace: string; devices_file: boolean; version: string; workspace_problems?: WorkspaceProblem[] };
export type WorkspaceProblem = { file: string; message: string };
/** A newer version of LabOrchestra than the running one. */
export type UpdateNotice = { version: string; notes: string };
type Store = {
	update: UpdateNotice | null;
	info: ServerInfo | null;
	connection: ConnectionState;
	devices: Record<string, DeviceInfo>;
	logs: Record<string, LogEntry[]>;
	/** The views of the dashboard by id, as the JSON text the server stores. */
	views: Record<string, string>;
	recording: RecordingStatus;
	/** The latest runs of procedures by id (the running ones are kept up to date by events). */
	runs: Record<string, RunInfo>;
	/** Counts every time the connection was made or restored and everything fetched: a page that loaded something once loads it again when this changes. */
	epoch: number;
	loginError: string | null;
};

/** Called with the list of runtime widgets (see runtimeWidgets.tsx) after connecting and whenever the server announces a change. */
let widgetsHandler: ((listing: unknown) => void) | null = null;
export const setWidgetsHandler = (handler: (listing: unknown) => void) => void (widgetsHandler = handler);

/** Called when procedure files change on the server. */
const proceduresListeners = new Set<() => void>();
export function onProceduresChanged(listener: () => void): () => void {
	proceduresListeners.add(listener);
	return () => void proceduresListeners.delete(listener);
}

/** Called when a run reports something (lab.report): the popups. */
const reportListeners = new Set<(report: ReportEvent) => void>();
export function onReport(listener: (report: ReportEvent) => void): () => void {
	reportListeners.add(listener);
	return () => void reportListeners.delete(listener);
}

/** Called when the instrument network changed on the server (settings, devices, or a device that asked): see instrumentNetwork.ts. */
const instrumentNetworkListeners = new Set<() => void>();
export function onInstrumentNetworkChanged(listener: () => void): () => void {
	instrumentNetworkListeners.add(listener);
	return () => void instrumentNetworkListeners.delete(listener);
}

const TOKEN_KEY = 'laborchestra.token';
const DEMO_KEY = 'laborchestra.demo';
/** The page runs on simulated instruments in the browser, without a server (demo/): `?demo` in the address, or a build with VITE_DEMO=1. */
export const isDemo = (): boolean => import.meta.env.VITE_DEMO === '1' || sessionStorage.getItem(DEMO_KEY) === '1';
export const getToken = () => localStorage.getItem(TOKEN_KEY) ?? '';
let store: Store = { update: null, info: null, connection: 'connecting', devices: {}, logs: {}, views: {}, recording: { active: false }, runs: {}, epoch: 0, loginError: null };
const subscribedLogs = new Set<string>();
const listeners = new Set<() => void>();
/** What the store needs of a connection to the server: the SignalR connection, or the simulated one of the demo (demo/hub.ts). */
export type Hub = {
	state: HubConnectionState;
	invoke<T = unknown>(method: string, ...args: unknown[]): Promise<T>;
	// eslint-disable-next-line @typescript-eslint/no-explicit-any
	on(event: string, handler: (...args: any[]) => void): void;
	stop(): Promise<void>;
};
let hub: Hub | null = null;
let attempt = 0;

function set(change: Partial<Store>) {
	store = { ...store, ...change };
	listeners.forEach((listener) => listener());
	for (const waiter of [...connectionWaiters]) waiter();
}

/** Those who wait for the connection to be up (see whenConnected). */
const connectionWaiters = new Set<() => void>();
const isUp = () => hub !== null && hub.state === HubConnectionState.Connected && store.connection === 'connected';

/** Resolves with the connection as soon as it is up and the first sync is done. A page that asks for something right after it was loaded, or
 *  while the server restarts, waits for that instead of failing with "Cannot send data if the connection is not in the 'Connected' State". */
function whenConnected(timeoutMs = 15_000): Promise<Hub> {
	if (isUp()) return Promise.resolve(hub!);
	if (store.connection === 'login') return Promise.reject(new RemoteError('Not signed in'));
	return new Promise((resolve, reject) => {
		const timer = setTimeout(() => {
			connectionWaiters.delete(check);
			reject(new RemoteError('There is no connection to the server (still trying)'));
		}, timeoutMs);
		const check = () => {
			if (!isUp()) return;
			clearTimeout(timer);
			connectionWaiters.delete(check);
			resolve(hub!);
		};
		connectionWaiters.add(check);
	});
}

const subscribe = (listener: () => void) => {
	listeners.add(listener);
	return () => void listeners.delete(listener);
};

/** The whole store: the component renders again at every change, also of every device's state. Prefer `useStoreFields` or `useStoreSelect`. */
export function useStore(): Store {
	return useSyncExternalStore(subscribe, () => store);
}

/** The store as it is now, for event handlers (no subscription). */
export const getStore = (): Store => store;

/** A part of the store: the component renders again only when that part changes (`equal`, by default the same value). Parts that did not
 *  change keep their identity (`set` replaces only what changed, and a device patch only that device), so `s => s.devices[id]` is enough for
 *  one device. */
export function useStoreSelect<T>(select: (s: Store) => T, equal: (a: T, b: T) => boolean = Object.is): T {
	const last = useRef<{ value: T } | null>(null);
	return useSyncExternalStore(subscribe, () => {
		const next = select(store);
		if (last.current && equal(last.current.value, next)) return last.current.value;
		last.current = { value: next };
		return next;
	});
}

/** Some fields of the store (`const { runs, epoch } = useStoreFields('runs', 'epoch')`): renders again only when one of them changes. */
export function useStoreFields<K extends keyof Store>(...keys: K[]): Pick<Store, K> {
	return useStoreSelect(
		(s) => Object.fromEntries(keys.map((k) => [k, s[k]])) as Pick<Store, K>,
		(a, b) => keys.every((k) => a[k] === b[k]),
	);
}

/** One device (undefined while there is none): renders again only when that device changes. */
export const useDeviceInfo = (id: string | undefined): DeviceInfo | undefined => useStoreSelect((s) => (id ? s.devices[id] : undefined));

/** The token of a one-time login code (the tray app opens the dashboard with one, so that the passphrase is never on a command line). */
async function redeem(code: string): Promise<string | null> {
	try {
		const response = await fetch('/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code }) });
		return response.ok ? ((await response.json()) as { token: string }).token : null;
	} catch {
		return null;
	}
}

/** Reads a token (#token=...) or a one-time login code (#login=...) from the address once, then connects with the stored token. */
let demoConnecting: Promise<void> | undefined;
export async function start() {
	if (new URLSearchParams(location.search).has('demo')) sessionStorage.setItem(DEMO_KEY, '1'); // stays through the pages (the address loses its query)
	if (isDemo()) return demoConnecting ??= connectDemo(); // once: a hashchange (back to a page of the demo) calls start() again
	const fragment = new URLSearchParams(location.hash.slice(1));
	const code = fragment.get('login');
	const fromUrl = fragment.get('token') ?? (code ? await redeem(code) : null);
	if (fromUrl) localStorage.setItem(TOKEN_KEY, fromUrl);
	// a code that was used before (a reload, a bookmark) leaves the stored token, if any, in charge
	if (fromUrl || code) history.replaceState(null, '', location.pathname + location.search);
	const token = localStorage.getItem(TOKEN_KEY);
	if (token) await connect(token);
	else set({ connection: 'login' });
}

export async function login(token: string) {
	localStorage.setItem(TOKEN_KEY, token.trim());
	set({ loginError: null });
	await connect(token.trim());
}

export function logout() {
	localStorage.removeItem(TOKEN_KEY);
	void hub?.stop();
	hub = null;
	set({ connection: 'login', devices: {} });
}

async function tokenIsValid(token: string): Promise<boolean | null> {
	try {
		const response = await fetch('/hub/control/negotiate?negotiateVersion=1', {
			method: 'POST',
			headers: { Authorization: `Bearer ${token}` },
		});
		if (response.status === 401 || response.status === 403) return false;
		return response.ok ? true : null;
	} catch {
		return null; // server not reachable
	}
}

async function connect(token: string) {
	const mine = ++attempt;
	set({ connection: 'connecting', loginError: null });
	await hub?.stop();
	for (;;) {
		const valid = await tokenIsValid(token);
		if (mine !== attempt) return;
		if (valid === false) {
			localStorage.removeItem(TOKEN_KEY);
			set({ connection: 'login', loginError: 'The token was not accepted.' });
			return;
		}
		if (valid) break;
		await new Promise((resolve) => setTimeout(resolve, 1000));
	}
	const connection = new HubConnectionBuilder()
		.withUrl(`/hub/control?client=ui&protocol=${PROTOCOL}`, { accessTokenFactory: () => token })
		.withHubProtocol(new MessagePackHubProtocol())
		.withAutomaticReconnect({ nextRetryDelayInMilliseconds: () => 1000 })
		.build();
	wire(connection);
	connection.onreconnecting(() => set({ connection: 'reconnecting' }));
	// everything may have changed while we were away: fetch it all again
	connection.onreconnected(() => void syncUntilItWorks(connection));
	hub = connection;
	for (;;) {
		try {
			await connection.start();
			break;
		} catch {
			if (mine !== attempt) return;
			await new Promise((resolve) => setTimeout(resolve, 1000));
		}
	}
	await sync(connection);
}

/** What the server announces: the same for the real connection and the demo's. */
function wire(connection: Hub) {
	connection.on('device', (id: string, info: DeviceInfo) => set({ devices: take(store.devices, id, info) }));
	connection.on('device_patch', (id: string, revision: number, patch: Patch, version?: number) => {
		const info = store.devices[id];
		if (info?.state && info.revision + 1 === revision) {
			try {
				set({ devices: { ...store.devices, [id]: { ...info, state: applyPatch(info.state, patch), revision, version: version ?? info.version } } });
				return;
			} catch {
				/* does not fit: fetch the whole device */
			}
		}
		void resyncDevice(connection, id); // a patch was missed
	});
	connection.on('device_removed', (id: string) => {
		const { [id]: _removed, ...rest } = store.devices;
		set({ devices: rest });
	});
	connection.on('widgets', (listing: unknown) => widgetsHandler?.(listing));
	connection.on('run', (run: RunInfo) => set({ runs: { ...store.runs, [run.id]: run } }));
	connection.on('procedures', () => proceduresListeners.forEach((l) => l()));
	connection.on('report', (report: ReportEvent) => reportListeners.forEach((l) => l(report)));
	connection.on('recording', (recording: RecordingStatus) => set({ recording }));
	connection.on('views', (views: Record<string, string>) => set({ views }));
	connection.on('instrument_network', () => instrumentNetworkListeners.forEach((l) => l()));
	connection.on('info', (info: ServerInfo) => set({ info }));
	connection.on('update_available', (update: UpdateNotice | null) => set({ update }));
	connection.on('log', (entry: LogEntry) => {
		if (!subscribedLogs.has(entry.source)) return;
		set({ logs: { ...store.logs, [entry.source]: mergeLogs(store.logs[entry.source] ?? [], [entry]) } });
	});
}

/** The demo: a connection that answers in the browser (its own chunk, loaded only here). */
async function connectDemo() {
	const { createDemoHub } = await import('./demo/hub');
	const connection = createDemoHub();
	wire(connection);
	hub = connection;
	await sync(connection);
}

/** Right after a reconnect the server may not be ready for the call yet: try again until it works or the connection is gone. */
async function syncUntilItWorks(connection: Hub) {
	while (connection.state === HubConnectionState.Connected) {
		try {
			await sync(connection);
			return;
		} catch {
			await new Promise((resolve) => setTimeout(resolve, 1000));
		}
	}
}

async function sync(connection: Hub) {
	const [fetched, info, views, recording] = await Promise.all([
		connection.invoke<Record<string, DeviceInfo>>('list_devices'),
		connection.invoke<ServerInfo>('get_info'),
		connection.invoke<Record<string, string>>('list_views'),
		connection.invoke<RecordingStatus>('get_recording'),
	]);
	// merged after the last await: an event that came while any of these were asked is in store.devices and must not be overwritten
	// (it was, when the merge came before the other calls: after a server restart the page kept a device "starting" that was ready)
	let devices: Record<string, DeviceInfo> = {};
	for (const [id, info] of Object.entries(fetched)) devices = take(devices, id, info);
	for (const [id, known] of Object.entries(store.devices)) if (id in fetched) devices = take(devices, id, known); // events that came while we asked
	set({ connection: 'connected', devices, info, views, recording, epoch: store.epoch + 1 });
	connection.invoke<UpdateNotice | null>('get_update').then((update) => set({ update }), () => undefined);
	connection.invoke<RunInfo[]>('list_runs', 50).then((list) => set({ runs: Object.fromEntries(list.map((r) => [r.id, r])) }), () => undefined);
	// (the server answers once its widgets are built; if it cannot answer, the "widgets" event that follows brings the list)
	connection.invoke('list_widgets').then((listing) => widgetsHandler?.(listing), () => undefined);
	await Promise.all([...subscribedLogs].map((source) => loadLogs(connection, source)));
}

/** Adds a snapshot of a device unless we already have a newer one. */
function take(devices: Record<string, DeviceInfo>, id: string, info: DeviceInfo): Record<string, DeviceInfo> {
	const known = devices[id];
	if (known && (known.version ?? -1) > (info.version ?? -1)) return devices;
	return { ...devices, [id]: info };
}

const resyncing = new Set<string>();

async function resyncDevice(connection: Hub, id: string) {
	if (resyncing.has(id)) return;
	resyncing.add(id);
	try {
		const info = await connection.invoke<DeviceInfo>('get_device', id);
		set({ devices: take(store.devices, id, info) });
	} finally {
		resyncing.delete(id);
	}
}

function mergeLogs(a: LogEntry[], b: LogEntry[]): LogEntry[] {
	const bySeq = new Map([...a, ...b].map((e) => [e.seq, e]));
	return [...bySeq.values()].sort((x, y) => x.seq - y.seq).slice(-500);
}

async function loadLogs(connection: Hub, source: string) {
	await connection.invoke('subscribe_logs', source);
	const entries = await connection.invoke<LogEntry[]>('get_logs', source, null, 0, 200);
	set({ logs: { ...store.logs, [source]: mergeLogs(store.logs[source] ?? [], entries) } });
}

/** Follow the log of "server" or "device:<id>" (live, with the latest entries first loaded). */
export async function subscribeLogs(source: string) {
	subscribedLogs.add(source);
	try {
		if (isUp()) await loadLogs(hub!, source);
	} catch {
		/* the connection dropped just now: it is subscribed again after the reconnect (sync) */
	}
}

export function unsubscribeLogs(source: string) {
	subscribedLogs.delete(source);
	if (isUp()) hub!.invoke('unsubscribe_logs', source).catch(() => undefined);
}

export class RemoteError extends Error {
	constructor(
		message: string,
		public type?: string,
		public traceback?: string,
	) {
		super(message);
	}
}

function toRemoteError(e: unknown): Error {
	const text = e instanceof Error ? e.message : String(e);
	const start = text.indexOf('{');
	if (start >= 0) {
		try {
			const data = JSON.parse(text.slice(start)) as { type?: string; message?: string; traceback?: string };
			return new RemoteError(data.message ?? text, data.type, data.traceback ?? undefined);
		} catch {
			/* not JSON */
		}
	}
	return new RemoteError(text);
}

/** Calls a method of the server; errors become RemoteError with the type and message of the cause. */
export async function invokeHub<T = unknown>(method: string, ...args: unknown[]): Promise<T> {
	const connection = await whenConnected();
	try {
		return await connection.invoke<T>(method, ...args);
	} catch (e) {
		throw toRemoteError(e);
	}
}

/** Calls an action of a device. An action of a channel (its first parameter is `channel`) gets the channel apart, as an index or a name,
 * and its other arguments only; without one, a device with one channel uses that one. */
export const callAction = (device: string, name: string, args: unknown[], channel?: number | string) =>
	channel === undefined ? invokeHub('action', device, name, args) : invokeHub('channel_action', device, channel, name, args);

let lastSave: Promise<unknown> = Promise.resolve();
/** One save after the other: the server runs the calls of a client in parallel, and an older layout must not overtake a newer one. */
export function saveView(id: string, view: unknown): Promise<unknown> {
	const save = () => invokeHub('save_view', id, JSON.stringify(view));
	lastSave = lastSave.then(save, save);
	return lastSave;
}
export const deleteView = (id: string) => invokeHub('delete_view', id);
