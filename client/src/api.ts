import type { ProcedureListing } from './procedureForm';
import { invokeHub, RunInfo, Schema } from './store';

export type DeviceFile = { file: string; devices: string[] };
export type DriverInfo = { driver: string; class: string; doc: string | null; title?: string | null; maker?: string | null; category?: string | null };
export type ShippedDriver = { name: string; doc: string | null; title?: string | null; maker?: string | null; category?: string | null };
/** An entry of devices.json: {"noise": {"secret": "name"}} in config refers to a secret. */
export type DeviceEntry = {
	file: string | null;
	driver: string | null;
	python: string | null;
	config: Record<string, unknown> | null;
	description: string | null;
	/** A worker on another machine provides this device. */
	remote?: boolean;
	/** A device that an installed Python package offers: the package (a pip requirement, or a folder) and the name of its entry point. */
	package?: string | null;
	entry?: string | null;
};
export type NetworkInfo = { wanted: boolean; active: boolean; problem: string | null; port: number; names: string[]; urls: string[]; fingerprint: string | null; not_after: string | null; days_left: number | null; expires_soon: boolean };
export type NetworkAdapter = { id: string; name: string; description: string; address: string; mask: string; has_gateway: boolean; unfit: string | null; warning: string | null };
/** A device that asked for an address and is not allowed (or is ignored). */
export type SeenDevice = { mac: string; vendor_class: string | null; hostname: string | null; requested_ip: string | null; first_seen: string; last_seen: string; count: number };
export type AllowedDevice = {
	mac: string;
	name: string;
	ip: string;
	last_seen: string | null;
	/** what the device calls itself, when it said so */
	vendor_class: string | null;
	hostname: string | null;
	/** why it gets no answer now (an address outside the card's network, a conflict it reported), or an earlier conflict */
	problem: string | null;
	/** the devices of devices.json whose options hold this address */
	used_by: string[];
	/** whether it listens on port 80 (a web page to open), null while that is not known yet */
	web: boolean | null;
};
export type InstrumentNetworkInfo = {
	experimental: boolean;
	autostart: boolean;
	/** Windows Firewall: whether a rule lets the DHCP requests in, and the rules that block LabOrchestra there; null without a Windows Firewall. */
	firewall: { state: 'allowed' | 'missing' | 'unknown'; blocked: string[]; problem: string | null } | null;
	enabled: boolean;
	adapter: string | null;
	address: string | null;
	pool_start: string;
	pool_end: string;
	lease_s: number;
	problem: string | null;
	socket_problem: string | null;
	/** The browser runs on the server's own computer: only there it can be switched on and off. */
	local: boolean;
	adapters: NetworkAdapter[];
	devices: AllowedDevice[];
	unknown: SeenDevice[];
	ignored: SeenDevice[];
};
export type McpInfo = { mode: 'off' | 'read_only' | 'control'; modes: string[]; url: string; local: boolean; tokens: { id: string; label: string; mode: string | null; created: number }[] };
export type McpToken = { token: string; id: string; label: string; mode: string; url: string };
export type Preset = { id: string; title: string; procedure: string; params: Record<string, unknown>; builtin: boolean; missing: string[]; procedure_title: string | null; error: string | null };
export type PresetListing = { presets: Preset[]; problem: string | null };
export type EventLogInfo = { max_mb: number; default_mb: number; least_mb: number; used_bytes: number; file_bytes: number; logs_bytes: number; logs_files: number; logs_days: number; events_days: number; history_days: number; default_history_days: number; history_days_fixed: string | null; fixed: string | null };
export type RecordingFolder = { numbering?: boolean; numbering_fixed?: string | null; next_number?: number; pattern: string; folder?: string; missing?: string[]; free_bytes?: number | null; exists?: boolean; fixed: string | null; problem?: string };
export type TokenInfo = { id: string; kind: string; device: string | null; label: string; created: number };
export type CreatedToken = { token: string; id: string; device: string; label: string };

export type EnvironmentInfo = {
	key: string;
	python: string | null;
	dependencies: string[];
	size_mb: number;
	last_used: number;
	used_by: string[];
};
export type PythonInfo = { version: string; path: string; implementation: string | null };

/** A tag key that recordings had: how often, whether its values were mostly numbers, its text values (most used first). */
/** `unit`: the unit typed last with this key ("833 kHz" is stored as 833 with the unit kHz). */
export type TagSuggestion = { key: string; count: number; numeric: boolean; unit?: string | null; values: string[] };
export type TemplateInfo = { id: string; title: string; description: string; profile: string | null; source: string; /** "action": the template is filled in for one action of a device (the parameter scan). */ needs?: string | null };
export type Scaffolded = { device: string; file: string; path: string; template: string };

export type PluginInfo = { file: string; drivers: string[]; reloadable: boolean; generation: number; problem?: string; builtin?: boolean };

export type ScaffoldedPlugin = { path: string; driver: string; project: string; output: string; files: string[] };

export type ScaffoldedProcedure = { procedure: string; file: string; path: string; template: string };
export type ScaffoldedWidget = { widget: string; name: string; file: string; path: string; template: string };

export type PackageContents = {
	devices: { name: string; value: string; package: string | null; version: string | null }[];
	widgets: { name: string; package: string | null; file: string | null; error: string | null }[];
	entry: string | null;
	schema: Schema | null;
};

export const api = {
	listServiceTemplates: () => invokeHub<TemplateInfo[]>('list_service_templates'),
	scaffoldService: (template: string, id: string, python: string | null) => invokeHub<Scaffolded>('scaffold_service', template, id, python),
	listPresets: () => invokeHub<PresetListing>('list_presets'),
	savePreset: (id: string, title: string, procedure: string, params: Record<string, unknown>) => invokeHub('save_preset', id, title, procedure, params),
	deletePreset: (id: string) => invokeHub('delete_preset', id),
	startPreset: (id: string, params: Record<string, unknown>) => invokeHub<RunInfo>('start_preset', id, params),
	setRecordingNumbering: (numbering: boolean) => invokeHub<RecordingFolder>('set_recording_numbering', numbering),
	listProcedures: () => invokeHub<ProcedureListing[]>('list_procedures'),
	startProcedure: (name: string, params: Record<string, unknown>) => invokeHub<RunInfo>('start_procedure', name, params),
	abortRun: (id: string, force = false) => invokeHub('abort_run', id, force),
	getTagSuggestions: () => invokeHub<TagSuggestion[]>('get_tag_suggestions'),
	getReportImage: (run: string, n: number) => invokeHub<{ mime: string; data: Uint8Array }>('get_report_image', run, n),
	pauseRun: (id: string, pause: boolean) => invokeHub(pause ? 'pause_run' : 'resume_run', id),
	/** A numeric state field over time as [unix time, value] pairs (the server keeps one value per ten seconds for 30 days). */
	history: (device: string, path: string, since: number, until: number, maxPoints: number) => invokeHub<[number, number][]>('get_history', device, path, since, until, maxPoints),
	openFile: (path: string, how: 'editor' | 'folder') => invokeHub<string>('open_file', path, how),
	describePackage: (pkg: string, entry: string | null, python: string | null) => invokeHub<PackageContents>('describe_package', pkg, entry, python),
	listProcedureTemplates: () => invokeHub<TemplateInfo[]>('list_procedure_templates'),
	scaffoldProcedure: (template: string, name: string, device: string | null, action: string | null) => invokeHub<ScaffoldedProcedure>('scaffold_procedure', template, name, device, action),
	listWidgetTemplates: () => invokeHub<TemplateInfo[]>('list_widget_templates'),
	scaffoldWidget: (template: string, name: string) => invokeHub<ScaffoldedWidget>('scaffold_widget', template, name),
	scaffoldAiGuides: () => invokeHub<{ written: string[]; kept: string[] }>('scaffold_ai_guides'),
	listPlugins: () => invokeHub<{ plugins: PluginInfo[]; still_loaded: number }>('list_plugins'),
	scaffoldPlugin: (name: string) => invokeHub<ScaffoldedPlugin>('scaffold_plugin', name),
	listDeviceTemplates: () => invokeHub<TemplateInfo[]>('list_device_templates'),
	scaffoldDevice: (template: string, id: string, connection: string, python: string | null) => invokeHub<Scaffolded>('scaffold_device', template, id, connection, python),
	listEnvironments: () => invokeHub<EnvironmentInfo[]>('list_environments'),
	cleanUpEnvironments: (days: number) => invokeHub<EnvironmentInfo[]>('clean_up_environments', days),
	listPythons: () => invokeHub<PythonInfo[]>('list_pythons'),
	installPython: () => invokeHub('install_python'),
	listDeviceFiles: () => invokeHub<DeviceFile[]>('list_device_files'),
	listShippedDrivers: () => invokeHub<ShippedDriver[]>('list_shipped_drivers'),
	loadDemo: () => invokeHub<{ devices: string[]; files: string[] }>('load_demo'),
	customizeShippedDriver: (device: string) => invokeHub<string>('customize_shipped_driver', device),
	describeDeviceFile: (file: string) => invokeHub<Schema>('describe_device_file', file),
	listDrivers: () => invokeHub<DriverInfo[]>('list_drivers'),
	describeDriver: (driver: string) => invokeHub<Schema>('describe_driver', driver),
	/** The list an option is picked from: of a C# driver (`driver`), or found by a Python device's own lookup (`file` or `package`). `options`: the
	 * options typed so far, for a list that depends on them. */
	listChoices: (request: { option: string; driver?: string; file?: string; package?: string; entry?: string | null; python?: string | null; options?: Record<string, string> }) =>
		invokeHub<{ value: string; label: string }[]>('list_choices', request),
	listSerialPorts: () => invokeHub<{ value: string; label: string }[]>('list_serial_ports'),
	listDeviceEntries: () => invokeHub<Record<string, DeviceEntry>>('list_device_entries'),
	getDeviceEntry: (id: string) => invokeHub<DeviceEntry>('get_device_entry', id),
	/** The files of the workspace that use these channels of a device by name (before a label that changes the name is saved). */
	findChannelNameUses: (device: string, names: string[]) => invokeHub<Record<string, string[]>>('find_channel_name_uses', device, names),
	addDevice: (id: string, entry: Partial<DeviceEntry>) => invokeHub('add_device', id, entry),
	updateDevice: (id: string, entry: Partial<DeviceEntry>) => invokeHub('update_device', id, entry),
	removeDevice: (id: string) => invokeHub('remove_device', id),
	restartDevice: (id: string) => invokeHub('restart_device', id),
	stopDevice: (id: string) => invokeHub('stop_device', id),
	startDevice: (id: string) => invokeHub('start_device', id),
	endEditorSession: (id: string) => invokeHub('end_editor_session', id),
	createWorkerToken: (device: string, label: string) => invokeHub<CreatedToken>('create_worker_token', device, label),
	getNetwork: () => invokeHub<NetworkInfo>('get_network'),
	getInstrumentNetwork: () => invokeHub<InstrumentNetworkInfo>('get_instrument_network'),
	setInstrumentNetwork: (enabled: boolean, adapter: string | null, poolStart: string | null, poolEnd: string | null, leaseSeconds: number | null) => invokeHub('set_instrument_network', enabled, adapter, poolStart, poolEnd, leaseSeconds),
	allowNetworkDevice: (mac: string, name: string, ip: string | null) => invokeHub<{ mac: string; name: string; ip: string }>('allow_network_device', mac, name, ip),
	ignoreNetworkDevice: (mac: string) => invokeHub('ignore_network_device', mac),
	forgetNetworkDevice: (mac: string) => invokeHub('forget_network_device', mac),
	unignoreNetworkDevice: (mac: string) => invokeHub('unignore_network_device', mac),
	allowDhcpInFirewall: () => invokeHub('allow_dhcp_in_firewall'),
	listIpAddresses: () => invokeHub<{ value: string; label: string }[]>('list_ip_addresses'),
	getMcp: () => invokeHub<McpInfo>('get_mcp'),
	setMcpMode: (mode: string) => invokeHub('set_mcp_mode', mode),
	createMcpToken: (label: string, mode: string) => invokeHub<McpToken>('create_mcp_token', label, mode),
	installMcp: (client: string, mode: string) => invokeHub<{ output: string; mode: string }>('install_mcp', client, mode),
	getEventLogSettings: () => invokeHub<EventLogInfo>('get_event_log_settings'),
	setHistoryDays: (days: number) => invokeHub<EventLogInfo>('set_history_days', days),
	setEventLogLimit: (megabytes: number) => invokeHub<EventLogInfo>('set_event_log_limit', megabytes),
	getRecordingFolder: () => invokeHub<RecordingFolder>('get_recording_directory'),
	previewRecordingFolder: (pattern: string) => invokeHub<RecordingFolder>('preview_recording_directory', pattern),
	setRecordingFolder: (pattern: string) => invokeHub<RecordingFolder>('set_recording_directory', pattern),
	listTokens: () => invokeHub<TokenInfo[]>('list_tokens'),
	revokeToken: (id: string) => invokeHub('revoke_token', id),
	listSecrets: () => invokeHub<string[]>('list_secrets'),
	setSecret: (name: string, value: string) => invokeHub('set_secret', name, value),
	deleteSecret: (name: string) => invokeHub('delete_secret', name),
};
