// What the Settings page asks a server: the recordings folder, the event log, network, AI access, remote workers, Python environments and
// secrets. Made up (an example lab computer, "lab-pc") and kept in memory, so that every control works and shows what it would do, and
// nothing outside the browser tab is touched.
import type { AllowedDevice, EnvironmentInfo, EventLogInfo, InstrumentNetworkInfo, McpInfo, NetworkInfo, PythonInfo, RecordingFolder, SeenDevice, TokenInfo } from '../api';
import { LookupError, NotInTheDemo } from './errors';

const DAY = 86400;
const now = () => Math.floor(Date.now() / 1000);
const ago = (seconds: number) => new Date(Date.now() - seconds * 1000).toISOString();
const MB = 1024 * 1024;

type Methods = Record<string, (...args: any[]) => unknown>; // eslint-disable-line @typescript-eslint/no-explicit-any

/** The answers of the settings, and what changes them. `emit` tells the page that the instrument addresses changed. */
export function createServerSettings(emit: (event: string, ...args: unknown[]) => void, numbering: { get(): boolean; set(on: boolean): void }): Methods {
	// --- recordings folder ---
	let pattern = '~/LabOrchestra-Recordings/{year}-{month}-{day}';
	const expand = (text: string) => {
		const d = new Date();
		const two = (n: number) => String(n).padStart(2, '0');
		return text.replace(/\{year\}/g, String(d.getFullYear())).replace(/\{month\}/g, two(d.getMonth() + 1)).replace(/\{day\}/g, two(d.getDate()))
			.replace(/\{date\}/g, `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`).replace(/\{time\}/g, `${two(d.getHours())}-${two(d.getMinutes())}`)
			.replace(/^~/, '/Users/anna');
	};
	const folder = (text: string): RecordingFolder => {
		const missing = [...text.matchAll(/\{([a-z_]+\.[a-z_.0-9]+)\}/g)].map((m) => m[1]!);
		return { pattern: text, folder: expand(text).replace(/\{[^}]*\}/g, '…'), missing, free_bytes: 412 * 1024 * MB, exists: true, fixed: null, numbering: numbering.get(), numbering_fixed: null, next_number: 1 };
	};

	// --- event log ---
	const log: EventLogInfo = { max_mb: 1024, default_mb: 1024, least_mb: 100, used_bytes: 38 * MB, file_bytes: 52 * MB, logs_bytes: 11 * MB, logs_files: 9, logs_days: 30, events_days: 90, history_days: 30, default_history_days: 30, history_days_fixed: null, fixed: null };

	// --- other computers ---
	const network: NetworkInfo = { wanted: false, active: false, problem: null, port: 5096, names: [], urls: [], fingerprint: null, not_after: null, days_left: null, expires_soon: false };
	let mcp: McpInfo = { mode: 'off', modes: ['off', 'read_only', 'control'], url: 'http://localhost:5095/mcp', local: false, tokens: [] };
	let tokens: TokenInfo[] = [{ id: 'w1', kind: 'worker', device: 'laser_bench', label: 'Laser bench PC', created: now() - 21 * DAY }];
	let nextToken = 2;

	// --- the network card of the instruments, with a few devices that asked for an address ---
	const dhcp: InstrumentNetworkInfo = {
		experimental: false, autostart: true, firewall: null, enabled: false, adapter: 'eth1', address: '192.168.50.1', pool_start: '192.168.50.20', pool_end: '192.168.50.250', lease_s: 604800, problem: null, socket_problem: null, local: true,
		adapters: [
			{ id: 'eth1', name: 'Ethernet 2', description: 'Intel I210 Gigabit (instruments)', address: '192.168.50.1', mask: '255.255.255.0', has_gateway: false, unfit: null, warning: null },
			{ id: 'eth0', name: 'Ethernet', description: 'Intel I219-LM (university network)', address: '10.20.4.31', mask: '255.255.255.0', has_gateway: true, unfit: 'This card has a gateway: it belongs to another network.', warning: null },
		],
		devices: [
			{ mac: '00:1a:2b:3c:4d:5e', name: 'smaract_mcs2', ip: '192.168.50.20', last_seen: ago(40), vendor_class: 'SmarAct', hostname: 'mcs2-0041', problem: null, used_by: [], web: true },
			{ mac: '00:30:53:11:22:33', name: 'baumer_camera', ip: '192.168.50.21', last_seen: ago(95), vendor_class: null, hostname: 'VLXT-06M', problem: null, used_by: ['camera'], web: false },
		] as AllowedDevice[],
		unknown: [{ mac: '3c:ec:ef:00:aa:b1', vendor_class: 'Pfeiffer Vacuum', hostname: 'TPG366', requested_ip: null, first_seen: ago(600), last_seen: ago(12), count: 14 }] as SeenDevice[],
		ignored: [],
	};
	const sameCard = () => dhcp.adapters.find((a) => a.id === dhcp.adapter);
	const nextAddress = () => {
		const used = new Set(dhcp.devices.map((d) => d.ip));
		const [a, b, c, first] = dhcp.pool_start.split('.').map(Number) as [number, number, number, number];
		const last = Number(dhcp.pool_end.split('.')[3]);
		for (let i = first; i <= last; i++) if (!used.has(`${a}.${b}.${c}.${i}`)) return `${a}.${b}.${c}.${i}`;
		throw new RangeError('There is no free address in the range');
	};
	const take = (list: SeenDevice[], mac: string) => { const i = list.findIndex((d) => d.mac === mac); if (i < 0) throw new LookupError('That device is not in the list'); return list.splice(i, 1)[0]!; };

	// --- Python ---
	let environments: EnvironmentInfo[] = [
		{ key: 'a41f9c', python: '3.13.1', dependencies: ['laborchestra', 'pyserial'], size_mb: 64, last_used: now() - 60, used_by: ['pressure', 'turbo', 'rf'] },
		{ key: '77be02', python: '3.12.8', dependencies: ['laborchestra', 'pyvisa', 'numpy'], size_mb: 142, last_used: now() - 3 * DAY, used_by: ['waveplates'] },
		{ key: 'c9d310', python: '3.11.9', dependencies: ['laborchestra', 'labjack-ljm'], size_mb: 71, last_used: now() - 48 * DAY, used_by: [] },
	];
	const pythons: PythonInfo[] = [
		{ version: '3.13.1', path: '/Users/anna/.local/share/uv/python/cpython-3.13.1-macos-aarch64/bin/python3.13', implementation: 'CPython' },
		{ version: '3.12.8', path: '/opt/homebrew/bin/python3.12', implementation: 'CPython' },
	];
	let secrets = ['slack_token', 'openai_key'];

	return {
		get_recording_directory: () => folder(pattern),
		preview_recording_directory: (text: string) => folder(text),
		set_recording_directory: (text: string) => { pattern = text; return folder(pattern); },
		set_recording_numbering: (on: boolean) => { numbering.set(on); return folder(pattern); },

		get_event_log_settings: () => ({ ...log }),
		set_event_log_limit: (mb: number) => { log.max_mb = mb; return { ...log }; },
		set_history_days: (days: number) => { log.history_days = days; return { ...log }; },

		get_network: () => network,
		get_instrument_network: () => ({ ...structuredClone(dhcp), unknown: dhcp.enabled ? structuredClone(dhcp.unknown) : [] }), // nothing listens while it is off, so nobody has asked yet
		set_instrument_network: (enabled: boolean, adapter: string | null, start: string | null, end: string | null, lease: number | null) => {
			const card = dhcp.adapters.find((a) => a.id === adapter);
			if (enabled && !card) throw new RangeError('Choose the network card of the instruments');
			if (enabled && card?.unfit) throw new RangeError(card.unfit);
			dhcp.enabled = enabled;
			if (adapter) { dhcp.adapter = adapter; dhcp.address = card?.address ?? null; }
			if (start) dhcp.pool_start = start;
			if (end) dhcp.pool_end = end;
			if (lease) dhcp.lease_s = lease;
			emit('instrument_network');
			return null;
		},
		allow_network_device: (mac: string, name: string, ip: string | null) => {
			const seen = dhcp.unknown.find((d) => d.mac === mac);
			const known = dhcp.devices.find((d) => d.mac === mac);
			if (!seen && !known) throw new LookupError('That device is not in the list');
			if (!/^[a-z][a-z0-9_]*$/.test(name)) throw new TypeError('The name is lower case letters, digits and _, starting with a letter');
			if (dhcp.devices.some((d) => d.name === name && d.mac !== mac)) throw new RangeError(`The name ${name} is used by another device`);
			const address = ip || known?.ip || nextAddress();
			if (dhcp.devices.some((d) => d.ip === address && d.mac !== mac)) throw new RangeError(`The address ${address} is given to another device`);
			if (!address.startsWith(sameCard()?.address.split('.').slice(0, 3).join('.') + '.')) throw new RangeError('The address is not in the network of the card');
			if (known) { known.name = name; known.ip = address; }
			else { const s = take(dhcp.unknown, mac); dhcp.devices.push({ mac, name, ip: address, last_seen: s.last_seen, vendor_class: s.vendor_class, hostname: s.hostname, problem: null, used_by: [], web: null }); }
			emit('instrument_network');
			return { mac, name, ip: address };
		},
		ignore_network_device: (mac: string) => { dhcp.ignored.push(take(dhcp.unknown, mac)); emit('instrument_network'); return null; },
		unignore_network_device: (mac: string) => { dhcp.unknown.push(take(dhcp.ignored, mac)); emit('instrument_network'); return null; },
		forget_network_device: (mac: string) => {
			const i = dhcp.devices.findIndex((d) => d.mac === mac);
			if (i >= 0) dhcp.devices.splice(i, 1);
			else dhcp.ignored = dhcp.ignored.filter((d) => d.mac !== mac);
			emit('instrument_network');
			return null;
		},
		allow_dhcp_in_firewall: () => { throw new NotInTheDemo('Changing the firewall'); },
		list_ip_addresses: () => dhcp.enabled ? dhcp.devices.map((d) => ({ value: d.ip, label: `${d.name} (${d.ip})` })) : [],

		get_mcp: () => ({ ...mcp }),
		set_mcp_mode: (mode: string) => { mcp = { ...mcp, mode: mode as McpInfo['mode'] }; return null; },
		create_mcp_token: (label: string, mode: string) => {
			const id = `m${nextToken++}`;
			const token = `demo-${Math.random().toString(36).slice(2, 10)}${Math.random().toString(36).slice(2, 10)}`;
			mcp = { ...mcp, mode: mcp.mode === 'off' ? (mode as McpInfo['mode']) : mcp.mode, tokens: [...mcp.tokens, { id, label, mode, created: now() }] };
			return { token, id, label, mode, url: mcp.url };
		},
		install_mcp: () => { throw new NotInTheDemo('Setting up an AI client'); },

		list_tokens: () => tokens,
		create_worker_token: (device: string, label: string) => {
			const id = `w${nextToken++}`;
			tokens = [...tokens, { id, kind: 'worker', device, label, created: now() }];
			return { token: `demo-${Math.random().toString(36).slice(2, 12)}`, id, device, label };
		},
		revoke_token: (id: string) => {
			tokens = tokens.filter((t) => t.id !== id);
			mcp = { ...mcp, tokens: mcp.tokens.filter((t) => t.id !== id) };
			return null;
		},

		list_environments: () => environments,
		clean_up_environments: (days: number) => { environments = environments.filter((e) => e.used_by.length > 0 || now() - e.last_used < days * DAY); return environments; },
		list_pythons: () => pythons,
		install_python: () => { throw new NotInTheDemo('Installing Python'); },
		list_secrets: () => secrets,
		set_secret: (name: string) => { if (!secrets.includes(name)) secrets = [...secrets, name].sort(); return null; },
		delete_secret: (name: string) => { secrets = secrets.filter((s) => s !== name); return null; },
		list_serial_ports: () => [{ value: 'COM3', label: 'COM3 — USB Serial Port (FTDI)' }, { value: 'COM4', label: 'COM4 — Prolific USB-to-Serial' }, { value: 'COM7', label: 'COM7 — Silicon Labs CP210x' }],
		list_choices: () => [],
		scaffold_ai_guides: () => ({ written: [], kept: [] }),
	};
}
