import { type ReactNode, useEffect, useRef, useState } from 'react';
import { Button, Dialog, DialogBody, DialogFooter, ErrorText, FormRow, Icon, Input, Segmented, Select, StatusDot, Switch } from './ui';
import { dialogSettle, dialogStep, type Step } from './steps';
import { CATEGORY_ICONS, type DriverGroup, DriverName, DriverPicker, fullName, groupDrivers, subtitle } from './DriverPicker';
import { api, DeviceFile, DriverInfo, PackageContents, PythonInfo, ShippedDriver } from './api';
import { type DeviceInfo, getStore, isService, Param, Schema, useDeviceInfo } from './store';
import { ChannelLabels, labelsProblem } from './ChannelLabels';
import { defaultText, helpText, isChanged, optionLabel, reset, splitOptions, suggestId } from './optionForm';
import { channelLists, type Inverted, invertedFrom, invertedToOption, type Labels, labelsFrom, labelsToOption, withFallback } from './channelNames';

type OptionValue = { text: string; checked: boolean; touched: boolean; secret: string | null };

const SNAKE = /^[a-z][a-z0-9]*(_[a-z0-9]+)*$/;

const secretName = (v: unknown): string | null =>
	// a reference is an object with exactly one key, "secret", whose value is text (as the server reads it)
	v !== null && typeof v === 'object' && !Array.isArray(v) && Object.keys(v).length === 1 && typeof (v as { secret?: unknown }).secret === 'string' ? (v as { secret: string }).secret : null;

function initialValues(schema: Schema, config: Record<string, unknown> | null): Record<string, OptionValue> {
	return Object.fromEntries(
		schema.config.map((p) => {
			const value = config?.[p.name];
			const secret = secretName(value);
			const text = value === undefined || secret !== null || typeof value === 'boolean' ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value);
			return [p.name, { text, checked: typeof value === 'boolean' ? value : Boolean(p.default), touched: typeof value === 'boolean', secret }];
		}),
	);
}

/** The options the user filled in; what was left empty stays at the default of the device. */
function buildConfig(schema: Schema, values: Record<string, OptionValue>, kept: Record<string, unknown>): Record<string, unknown> {
	const config: Record<string, unknown> = { ...kept };
	for (const p of schema.config) {
		const v = values[p.name];
		if (!v) continue;
		if (v.secret !== null) {
			if (!v.secret) throw new Error(`Choose the secret for "${p.name}"`);
			config[p.name] = { secret: v.secret };
		} else if (p.type === 'bool') {
			if (v.touched || p.required) config[p.name] = v.checked;
		} else if (v.text.trim() === '') {
			if (p.required) throw new Error(`"${p.name}" is required`);
		} else if (p.type === 'int' || p.type === 'float') {
			const number = Number(v.text);
			if (Number.isNaN(number) || (p.type === 'int' && !Number.isInteger(number))) throw new Error(`"${p.name}" must be ${p.type === 'int' ? 'a whole number' : 'a number'}`);
			config[p.name] = number;
		} else if (p.type === 'json') {
			try {
				config[p.name] = JSON.parse(v.text);
			} catch {
				throw new Error(`"${p.name}" must be JSON`);
			}
		} else {
			config[p.name] = v.text;
		}
	}
	return config;
}

/** An option the driver offers a list for (the connected units): a drop-down with a button that looks again. A value that is set but not in
 *  the list (the unit is in use by the running device, or unplugged) stays selectable. Typing is not needed, but an empty choice means the default. */
/** Where the lists of an option come from: a C# driver, or a Python file or package whose device finds them in its own environment. */
/** A driver is a C# driver, or (shipped) a Python driver that comes with LabOrchestra: the server finds out which. */
type ChoiceSource = { driver: string; shipped?: boolean } | { file: string } | { package: string; entry: string | null; python: string | null };

/** The devices an option of kind "devices" or "devices:<profile>" may name (`DeviceRef`): those of this server with that profile, by id. */
export function deviceChoices(kind: string, devices: Record<string, DeviceInfo>): { value: string; label: string }[] {
	const profile = kind.startsWith('devices:') ? kind.slice('devices:'.length) : null;
	return Object.entries(devices)
		.filter(([, info]) => !isService(info) && (profile === null || (info.schema?.profiles?.some((p) => p.name === profile) ?? false)))
		.sort(([a], [b]) => a.localeCompare(b))
		.map(([id, info]) => ({ value: id, label: info.schema?.class ? `${id} (${info.schema.class})` : id }));
}

const isDeviceKind = (choices: Param['choices']): choices is string => typeof choices === 'string' && (choices === 'devices' || choices.startsWith('devices:'));

function ChoiceSelect({ source, param, inputId, value, onChange, depends }: { source: ChoiceSource | null; param: Param; inputId: string; value: OptionValue; onChange: (v: OptionValue) => void; /** the options the list depends on, as typed so far */ depends?: Record<string, string> }) {
	const [found, setFound] = useState<{ value: string; label: string }[] | null>(null);
	const [problem, setProblem] = useState<string | null>(null);
	// "Other": typed instead of picked (a file the list does not know, a unit that is not found now)
	const [typing, setTyping] = useState(false);
	const look = () => {
		setFound(null);
		setProblem(null);
		(param.choices === 'serial_ports' ? api.listSerialPorts()
			: param.choices === 'ip_addresses' ? api.listIpAddresses()
			: isDeviceKind(param.choices) ? Promise.resolve(deviceChoices(param.choices, getStore().devices))
			: source && 'driver' in source ? api.listChoices({ driver: source.driver, option: param.name, ...(param.choices_depend_on?.length ? { options: depends ?? {} } : {}) })
			: api.listChoices({ ...(source as Exclude<ChoiceSource, { driver: string }>), option: param.name })).then(setFound, (e: Error) => { setFound([]); setProblem(e.message); });
	};
	const dependsKey = JSON.stringify(depends ?? {});
	useEffect(() => {
		// a dependency that is typed: looked up when the typing pauses
		const timer = setTimeout(look, depends ? 400 : 0);
		return () => clearTimeout(timer);
	}, [JSON.stringify(source), param.name, dependsKey]); // eslint-disable-line react-hooks/exhaustive-deps
	const listed = found ?? [];
	const ports = param.choices === 'serial_ports';
	const addresses = param.choices === 'ip_addresses';
	const devices = isDeviceKind(param.choices);
	const typed = (placeholder: string, back: boolean) => (
		<div className="flex gap-1.5">
			<Input id={inputId} data-testid={`choice-${param.name}`} className="min-w-0 flex-1" placeholder={placeholder} value={value.text} onChange={(e) => onChange({ ...value, text: e.target.value })} />
			{back ? <Button type="button" data-testid={`choice-list-${param.name}`} onClick={() => setTyping(false)} title="Pick from the list">List</Button>
				: <Button type="button" data-testid={`choice-refresh-${param.name}`} onClick={look} title="Look again">Refresh</Button>}
		</div>
	);
	if (typing) return typed(param.required ? 'required' : 'type it', true);
	if (found !== null && listed.length === 0)
		return ( // nothing to choose from (none plugged in, none registered, or a simulated device): it can be typed
			<div className="flex flex-col gap-1">
				{typed(ports ? 'no serial port found; type one, e.g. "COM3"' : addresses ? 'type the address, e.g. 192.168.50.20' : param.required ? 'type it' : 'type it, or leave it empty', false)}
				{problem ? <p className="text-xs text-warn">{problem}</p>
					: devices ? <p className="text-xs text-faint">{param.choices === 'devices' ? 'There is no other device yet.' : `No device with the profile ${(param.choices as string).slice('devices:'.length)} yet: add it first, or type its id.`}</p>
					: !ports && !addresses && <p className="text-xs text-faint">Nothing found. A unit that another program or a running device has open is not listed.</p>}
			</div>
		);
	return (
		<div className="flex flex-col gap-1">
			<div className="flex gap-1.5">
				<Select id={inputId} data-testid={`choice-${param.name}`} className="min-w-0 flex-1" value={value.text} onChange={(e) => (e.target.value === '\u0000other' ? setTyping(true) : onChange({ ...value, text: e.target.value }))}>
					<option value="">{found === null ? 'looking…' : param.required || ports || devices || addresses ? 'choose…' : 'the first one found'}</option>
					{value.text && !listed.some((c) => c.value === value.text) && <option value={value.text}>{value.text} (not found now)</option>}
					{listed.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
					{found !== null && <option value={'\u0000other'}>Other (type it)…</option>}
				</Select>
				<Button type="button" data-testid={`choice-refresh-${param.name}`} onClick={look} title="Look again">Refresh</Button>
			</div>
			{problem && <p className="text-xs text-warn">{problem}</p>}
		</div>
	);
}

/** A help text: what is between backticks reads as code. */
function Help({ text }: { text: string }) {
	return (
		<p className="text-xs leading-snug text-faint">
			{text.split('`').map((part, i) => (i % 2 ? <code key={i} className="rounded bg-raised px-1 py-px font-mono text-[11px] text-muted">{part}</code> : part))}
		</p>
	);
}

/** A row of the form: what it is on the left (with a note under it), the field and its help on the right. */
function Row({ label, htmlFor, title, strong, required, note, help, error, children, testId }: { label: string; htmlFor?: string; title?: string; strong?: boolean; required?: boolean; note?: ReactNode; help?: string | null; error?: string | null; children: ReactNode; testId?: string }) {
	return (
		<div className="grid min-w-0 gap-x-4 gap-y-1 sm:grid-cols-[9.5rem_minmax(0,1fr)]" data-testid={testId}>
			<div className="flex min-w-0 flex-col sm:pt-1.5">
				<label className={`text-sm leading-5 ${strong ? 'font-medium text-ink' : 'text-muted'}`} htmlFor={htmlFor} title={title}>
					{label}
					{required && <span className="text-bad" title="required"> *</span>}
				</label>
				{note}
			</div>
			<div className="flex min-w-0 flex-col gap-1.5">
				<div className="flex min-h-8 items-center">{children}</div>
				{help && <Help text={help} />}
				{error && <span role="alert" className="text-xs text-bad">{error}</span>}
			</div>
		</div>
	);
}

const NO_SPINNER = '[appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none';

/** `within`: the prefix the options around it share (`simulate_` under the simulation's switch), left out of the label. */
function OptionField({ param, source, value, secrets, onChange, depends, within }: { param: Param; source: ChoiceSource | null; value: OptionValue; secrets: string[]; onChange: (v: OptionValue) => void; depends?: Record<string, string>; within?: string }) {
	// A text option that looks like a serial port, in a file that does not say so (port: str, not SerialPort): the file is not changed, but the list can be used here
	const [portList, setPortList] = useState(false);
	const looksLikePort = !param.choices && param.type === 'str' && /^(port|serial_port|com_port)$/.test(param.name) && source !== null && !('driver' in source && !source.shipped); // C# drivers list their units themselves
	if (portList) param = { ...param, choices: 'serial_ports' };
	const placeholder = defaultText(param);
	const inputId = `opt-${param.name}`;
	const { label, unit } = optionLabel(param.name, within);
	const changed = isChanged(param, value);
	const number = param.type === 'int' || param.type === 'float';
	const control =
		param.type === 'bool' ? (
			<Switch id={inputId} checked={value.checked} onChange={(v) => onChange({ ...value, checked: v, touched: true })} />
		) : value.secret !== null ? (
			<Select id={inputId} className="w-full" value={value.secret} onChange={(e) => onChange({ ...value, secret: e.target.value })}>
				<option value="">choose a secret…</option>
				{secrets.map((s) => <option key={s}>{s}</option>)}
			</Select>
		) : param.values ? (
			<Select id={inputId} data-testid={`choice-${param.name}`} className="min-w-40 max-w-full" value={value.text} onChange={(e) => onChange({ ...value, text: e.target.value })}>
				<option value="">{param.required ? 'choose…' : param.labels && param.values.includes(param.default) ? `${param.labels[param.values.indexOf(param.default)]} (default)` : `${placeholder} (default)`}</option>
				{param.values.map((v, i) => {
					const text = param.type === 'json' ? JSON.stringify(v) : String(v);
					return <option key={text} value={text}>{param.labels?.[i] ?? String(v)}</option>;
				})}
			</Select>
		) : param.choices && (source || param.choices === 'serial_ports' || param.choices === 'ip_addresses' || isDeviceKind(param.choices)) ? (
			<div className="min-w-0 flex-1"><ChoiceSelect source={source} param={param} inputId={inputId} value={value} onChange={onChange} depends={depends} /></div>
		) : number ? (
			// a number is short: a field of its size, the unit inside it
			<span className="relative w-40 max-w-full">
				<Input id={inputId} className={`w-full tabular-nums ${NO_SPINNER} ${unit ? 'pr-8' : ''}`} type="number" step="any" placeholder={placeholder} value={value.text} onChange={(e) => onChange({ ...value, text: e.target.value })} />
				{unit && <span className="pointer-events-none absolute right-2.5 top-1/2 -translate-y-1/2 text-xs text-faint">{unit}</span>}
			</span>
		) : (
			<Input id={inputId} className={`w-full ${param.type === 'json' ? 'font-mono text-xs' : ''}`} type="text" placeholder={placeholder} value={value.text} onChange={(e) => onChange({ ...value, text: e.target.value })} />
		);
	const links = (
		<>
			{changed && !param.required && (
				<button type="button" data-testid={`option-reset-${param.name}`} className="self-start text-[11px] text-accent hover:underline" title={`Back to the default (${placeholder})`} onClick={() => onChange(reset(param))}>reset</button>
			)}
			{looksLikePort && value.secret === null && (
				<button type="button" data-testid={`choice-ports-${param.name}`} className="self-start text-[11px] text-faint hover:text-ink" onClick={() => setPortList(!portList)}>
					{portList ? 'type it' : 'pick a serial port'}
				</button>
			)}
			{param.type !== 'bool' && (secrets.length > 0 || value.secret !== null) && (
				<button type="button" className="self-start text-[11px] text-faint hover:text-ink" onClick={() => onChange({ ...value, secret: value.secret === null ? '' : null })}>
					{value.secret === null ? 'use a secret' : 'use a value'}
				</button>
			)}
		</>
	);
	return (
		<Row label={label} htmlFor={inputId} title={param.name} strong={changed} required={param.required} note={links} help={helpText(param.doc)} testId={`option-${param.name}`}>
			{control}
		</Row>
	);
}

/** Add a device (deviceId null) or change one: choose the file, fill in the options the file offers. */
/** A free id for a copy: gauge -> gauge_2 (gauge_2 -> gauge_3). */
export function copyId(of: string, taken: readonly string[]): string {
	const base = of.replace(/_\d+$/, '');
	for (let n = 2; ; n++) if (!taken.includes(`${base}_${n}`)) return `${base}_${n}`;
}

/** The line of an error that says what went wrong: the last one of a traceback ("ValueError: Set port, or simulate"). */
const lastLine = (text: string) => text.trim().split('\n').filter((l) => l.trim()).at(-1)?.trim() ?? text;

/** After "Add device": shows whether the new device starts. One that runs closes the dialog, unless it has channels to tell apart: then
 * their labels are asked for here (with what each one reads). One that does not start says why, and the options can be changed at once. */
function StartStep({ id, entry, labelled, fallback, actions, close, onEdit }: { id: string; entry: Record<string, unknown>; /** it has channel labels to ask for */ labelled: boolean; fallback: Labels; actions: string[]; close: () => void; onEdit?: (id: string) => void }) {
	const info = useDeviceInfo(id);
	const [labels, setLabels] = useState<Labels>({});
	const [error, setError] = useState<string | null>(null);
	const [saving, setSaving] = useState(false);
	const lists = channelLists(info?.state);
	const count = labelled ? lists.reduce((n, l) => n + l.channels.length, 0) : 0;
	const status = info?.status ?? 'starting';
	const runs = (status === 'ready' || status === 'degraded') && !!info?.state;
	// why it does not run: kept while it tries again (the status is then "starting" between the attempts)
	const reason = runs ? null : (info?.error ?? info?.last_error ?? null);
	useEffect(() => {
		if (runs && count < 2) close(); // it runs and there is nothing to tell apart
	}, [runs, count]); // eslint-disable-line react-hooks/exhaustive-deps
	async function save() {
		const problem = labelsProblem(info?.state ?? null, labels, fallback, actions);
		if (problem) return setError(problem);
		const option = labelsToOption(withFallback(labels, fallback));
		if (option === null) return close();
		setSaving(true);
		try {
			const config = { ...((entry.config as Record<string, unknown> | null) ?? {}), channel_names: option };
			await api.updateDevice(id, { ...entry, config });
			close();
		} catch (e) {
			setError((e as Error).message);
		} finally {
			setSaving(false);
		}
	}
	const naming = runs && count >= 2;
	return (
		<form className="flex min-h-0 flex-col" data-testid="channel-naming" onSubmit={(e) => { e.preventDefault(); void save(); }}>
			<DialogBody>
				{naming ? (
					<>
						<StatusDot tone="good" label={`${id} runs. Label its channels:`} />
						<ChannelLabels device={id} state={info!.state} units={info?.schema?.units} actions={actions} labels={labels} fallback={fallback} onChange={setLabels} />
					</>
				) : reason !== null ? (
					<div className="flex flex-col gap-2" data-testid="start-failed">
						<StatusDot tone="bad" label={status === 'offline' ? `${id} was added, but does not reach its instrument` : `${id} was added, but does not start`} />
						{/* what went wrong is the last line of a traceback: that first, the rest on request */}
						<p className="whitespace-pre-wrap rounded-md bg-bad/10 px-3 py-2 text-sm text-ink" data-testid="start-reason">{lastLine(reason)}</p>
						{reason.trim().includes('\n') && (
							<details className="group text-xs text-muted">
								<summary className="flex cursor-pointer list-none items-center gap-1 hover:text-ink"><Icon name="chevron-right" size={12} className="transition-transform group-open:rotate-90" />The whole error</summary>
								<pre className="mt-1.5 max-h-48 overflow-auto whitespace-pre-wrap rounded-md bg-raised px-3 py-2 font-mono text-[11px] text-ink">{reason}</pre>
							</details>
						)}
						<p className="text-xs text-muted">It keeps trying by itself. If an option is wrong (the port, the address), change it now.</p>
					</div>
				) : (
					<div className="flex flex-col gap-1.5" data-testid="channel-naming-waiting">
						<StatusDot tone="busy" pulse label={`Starting ${id}…`} />
						<p className="text-xs text-muted">
							{labelled ? 'Once it runs it says how many channels it has, and you can label them here.' : 'This closes by itself when it runs. The first start of a Python device can take a minute: its environment is set up.'}
						</p>
					</div>
				)}
				{error && <ErrorText testId="dialog-error">{error}</ErrorText>}
			</DialogBody>
			<DialogFooter>
				<Button type="button" variant="ghost" data-testid="channel-naming-skip" onClick={close}>{naming ? 'Skip' : 'Close'}</Button>
				{naming && <Button variant="primary" data-testid="channel-naming-save" disabled={saving}>Save labels</Button>}
				{!naming && reason !== null && onEdit && <Button type="button" variant="primary" data-testid="start-change-options" onClick={() => onEdit(id)}>Change options…</Button>}
			</DialogFooter>
		</form>
	);
}

/** A part of the form that is rarely needed, folded away under a line; `open`: how it starts. */
function Fold({ title, note, open: start = false, testId, children }: { title: string; note?: string; open?: boolean; testId: string; children: ReactNode }) {
	const [open, setOpen] = useState(start);
	return (
		<details open={open} onToggle={(e) => setOpen(e.currentTarget.open)} data-testid={testId} className="group border-t border-line pt-3">
			<summary className="flex cursor-pointer list-none items-center gap-1.5 text-sm text-muted hover:text-ink">
				<Icon name="chevron-right" size={14} className="transition-transform group-open:rotate-90" />
				{title}
				{note && <span className="text-xs text-faint">{note}</span>}
			</summary>
			<div className="mt-4 flex flex-col gap-4">{children}</div>
		</details>
	);
}

/** Adds (deviceId null), changes (deviceId) or duplicates a device (copyOf: a new device filled in from that one's entry in devices.json; it is
 * added only when saved, so that a port can be changed first). */
export function DeviceDialog({ deviceId, copyOf, takenIds = [], onClose, onNewPython, onEdit }: { deviceId: string | null; copyOf?: string; takenIds?: readonly string[]; onClose: () => void; onNewPython?: () => void; /** change the options of a device that was just added and does not start */ onEdit?: (id: string) => void }) {
	const editing = deviceId !== null;
	const from = deviceId ?? copyOf ?? null; // whose entry fills the form
	const saved = useRef<Record<string, unknown> | null>(null); // the options now in devices.json (when changing or duplicating)
	const [id, setId] = useState(deviceId ?? (copyOf ? copyId(copyOf, takenIds) : ''));
	const [kind, setKind] = useState<'file' | 'driver' | 'remote' | 'package'>('file');
	const [file, setFile] = useState('');
	const [driver, setDriver] = useState('');
	const [drivers, setDrivers] = useState<DriverInfo[]>([]);
	const [shipped, setShipped] = useState<ShippedDriver[]>([]);
	const [python, setPython] = useState('');
	const [pythons, setPythons] = useState<PythonInfo[]>([]);
	useEffect(() => void api.listPythons().then(setPythons, () => setPythons([])), []);
	const [description, setDescription] = useState('');
	const [files, setFiles] = useState<DeviceFile[]>([]);
	const [secrets, setSecrets] = useState<string[]>([]);
	const [schema, setSchema] = useState<Schema | null>(null);
	const [describing, setDescribing] = useState(false);
	const [values, setValues] = useState<Record<string, OptionValue>>({});
	const [idProblem, setIdProblem] = useState<string | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [saving, setSaving] = useState(false);
	const [pkg, setPkg] = useState('');
	const [pkgEntry, setPkgEntry] = useState('');
	// the labels of the channels (the option channel_names), edited apart from the other options: one field per channel
	const [labels, setLabels] = useState<Labels>({});
	const [inverted, setInverted] = useState<Inverted>({}); // positioners: channels whose plus points the other way on the screen (the option inverted_channels)
	const live = useDeviceInfo(from ?? undefined); // the device's state: how many channels it has, and what they read
	// after "Add device": the device starts, and once it says how many channels it has, its channels are labelled
	const [naming, setNaming] = useState<{ id: string; entry: Record<string, unknown>; labelled: boolean } | null>(null);
	// the id of a new device is suggested from the driver until the person types one
	const [idTyped, setIdTyped] = useState(false);
	const [picking, setPicking] = useState(false); // choosing another driver for a device that has one chosen
	const [again, setAgain] = useState(0); // asks for the driver's options once more (the same driver chosen after it could not be read)
	const [contents, setContents] = useState<PackageContents | null>(null);
	// a driver that comes with LabOrchestra as a Python file (devices.json names it as "driver", like a C# driver)
	const shippedPython = kind === 'driver' && shipped.some((s) => s.name === driver);
	const choiceSource: ChoiceSource | null =
		kind === 'driver' ? (driver ? { driver, shipped: shippedPython } : null) : kind === 'package' ? (contents && pkg.trim() ? { package: pkg.trim(), entry: pkgEntry || contents?.entry || null, python: python.trim() || null } : null) : kind === 'file' && file ? { file } : null;

	useEffect(() => {
		void Promise.all([api.listDeviceFiles(), api.listSecrets(), api.listDrivers(), api.listShippedDrivers()]).then(([f, s, d, sh]) => {
			setShipped(sh);
			setFiles(f);
			setSecrets(s);
			setDrivers(d);
		}, (e: Error) => setError(e.message));
		if (from !== null) {
			void api.getDeviceEntry(from).then((entry) => {
				saved.current = entry.config;
				setPython(entry.python ?? '');
				setDescription(entry.description ?? '');
				// an older entry may name a shipped driver as "file": "shipped:<name>"; it is a driver
				const oldShipped = entry.file?.startsWith('shipped:') ? entry.file.slice('shipped:'.length) : null;
				setKind(entry.remote ? 'remote' : entry.package ? 'package' : entry.driver || oldShipped ? 'driver' : 'file');
				setPkg(entry.package ?? '');
				setPkgEntry(entry.entry ?? '');
				setDriver(entry.driver ?? oldShipped ?? '');
				setFile(oldShipped ? '' : (entry.file ?? ''));
			}, (e: Error) => setError(e.message));
		}
	}, [from]);

	const chosen = kind === 'file' ? file : kind === 'driver' ? driver : '';

	// A new device gets an id to start from, made from what was chosen; typed over at will (it is selected when the form appears)
	useEffect(() => {
		if (editing || copyOf || idTyped) return;
		const name = kind === 'package' ? pkgEntry : chosen;
		if (!name) return;
		const maker = kind === 'driver' ? (shipped.find((x) => x.name === driver)?.maker ?? drivers.find((x) => x.driver === driver)?.maker) : null;
		setId(suggestId(name, maker, takenIds));
	}, [kind, chosen, pkgEntry, idTyped, shipped, drivers]); // eslint-disable-line react-hooks/exhaustive-deps
	const formShown = !editing && !copyOf && !picking && (kind === 'remote' || schema !== null);
	useEffect(() => {
		if (!formShown) return;
		const field = document.getElementById('device-id') as HTMLInputElement | null;
		field?.focus();
		field?.select();
	}, [formShown, kind, chosen]);

	/** Looks into the package: builds its environment the first time (that can take a while) and shows what it offers. */
	async function lookInside(entry: string | null) {
		setError(null);
		setDescribing(true);
		setSchema(null);
		try {
			const found = await api.describePackage(pkg.trim(), entry, python.trim() || null);
			setContents(found);
			setPkgEntry(found.entry ?? '');
			if (found.schema) {
				setSchema(found.schema);
				setValues(initialValues(found.schema, saved.current));
				setLabels(labelsFrom(saved.current?.channel_names));
				setInverted(invertedFrom(saved.current?.inverted_channels));
			}
		} catch (e) {
			setContents(null);
			setError((e as Error).message);
		} finally {
			setDescribing(false);
		}
	}
	useEffect(() => {
		if (kind === 'package' && from !== null && pkg && !contents) void lookInside(pkgEntry || null);
	}, [kind, from, pkg]); // eslint-disable-line react-hooks/exhaustive-deps
	useEffect(() => {
		if (!chosen) return;
		let current = true;
		setDescribing(true);
		setSchema(null);
		setError(null);
		(kind === 'file' ? api.describeDeviceFile(chosen) : api.describeDriver(chosen)).then(
			(described) => {
				if (!current) return;
				// the form appears: a step of its own, or part of the one in which the chosen driver still glides to its place
				settle(() => {
					setSchema(described);
					setValues(initialValues(described, saved.current));
					setLabels(labelsFrom(saved.current?.channel_names));
					setInverted(invertedFrom(saved.current?.inverted_channels));
					setDescribing(false);
				});
			},
			(e: Error) => {
				if (!current) return;
				setError(e.message);
				setDescribing(false);
			},
		);
		return () => {
			current = false;
		};
	}, [kind, chosen, editing, again]);

	// options in devices.json that the file does not offer are kept as they are
	const kept = Object.fromEntries(Object.entries(saved.current ?? {}).filter(([k]) => schema && !schema.config.some((p) => p.name === k)));

	async function save(close: () => void) {
		setError(null);
		if (!SNAKE.test(id)) {
			// said under the field and the cursor put there: in a long dialog the error at its end would be out of sight
			setIdProblem(id ? 'The id must be snake_case: lowercase letters, digits and underscores' : 'Give the device an id, such as vacuum_pressure');
			const field = document.getElementById('device-id');
			field?.scrollIntoView({ block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
			field?.focus({ preventScroll: true });
			return;
		}
		if (kind === 'package' && (!pkg.trim() || !pkgEntry || !schema)) return setError('Look inside the package and choose one of its devices');
		if (kind !== 'remote' && kind !== 'package' && (!chosen || !schema)) return setError(kind === 'file' ? 'Choose a device file' : 'Choose a driver');
		const labelParam = schema?.config.find((p) => p.name === 'channel_names');
		const labelling = labelParam !== undefined && from !== null; // a new device is labelled once it runs (see naming)
		const fallback = labelsFrom(labelParam?.default);
		const actions = schema?.actions?.map((a) => a.name) ?? [];
		if (labelling) {
			const problem = labelsProblem(live?.state ?? null, labels, fallback, actions);
			if (problem) return setError(problem);
		}
		setSaving(true);
		try {
			const config = schema ? buildConfig(schema, values, kept) : {};
			delete config.channel_names;
			const option = labelling ? labelsToOption(withFallback(labels, fallback)) : (saved.current?.channel_names ?? null);
			if (option !== null && option !== undefined) config.channel_names = option;
			delete config.inverted_channels;
			const turned = labelling && schema?.config.some((p) => p.name === 'inverted_channels') ? invertedToOption(inverted) : (saved.current?.inverted_channels ?? null);
			if (turned !== null && turned !== undefined) config.inverted_channels = turned;
			const entry =
				kind === 'remote'
					? { remote: true, description: description.trim() || null }
					: kind === 'package'
						? { package: pkg.trim(), entry: pkgEntry, python: python.trim() || null, config: Object.keys(config).length ? config : null, description: description.trim() || null }
						: {
							...(kind === 'file' ? { file, python: python.trim() || null } : shippedPython ? { driver, python: python.trim() || null } : { driver }),
							config: Object.keys(config).length ? config : null,
							description: description.trim() || null,
						};
			await (editing ? api.updateDevice(id, entry) : api.addDevice(id, entry));
			// a new device: the dialog stays until it runs (and asks for the labels of its channels), or says why it does not
			if (!editing && kind !== 'remote') settle(() => setNaming({ id, entry, labelled: labelParam !== undefined && !copyOf }));
			else close();
		} catch (e) {
			setError((e as Error).message);
		} finally {
			setSaving(false);
		}
	}

	/** The drivers that come with LabOrchestra (Python files and C#, one list) grouped by what the instrument is: a person looks for "PicoScope", not for a language. */
	const instrumentGroups = (() => {
		const sorted = groupDrivers([
			...shipped.map((s) => ({ name: s.name, title: s.title, maker: s.maker, category: s.category, doc: s.doc })),
			...drivers.map((d) => ({ name: d.driver, title: d.title, maker: d.maker, category: d.category, doc: d.doc })),
		]);
		const own = (file === '' || files.some((f) => f.file === file) ? files : [...files, { file, devices: [] }])
			.map((f) => ({ value: `file:${f.file}`, title: f.file, doc: f.devices.length > 0 ? `Used by ${f.devices.join(', ')}.` : null }));
		return own.length > 0 ? [{ key: 'workspace', label: 'Your Python files', items: own }, ...sorted] : sorted;
	})();
	/** The choice in the one list: `file:devices/x.py` or `driver:name`. */
	const choice = kind === 'file' ? (file ? `file:${file}` : '') : kind === 'driver' ? (driver ? `driver:${driver}` : '') : '';
	const picked = instrumentGroups.flatMap((g) => g.items.map((d) => ({ ...d, key: g.key }))).find((d) => d.value === choice);
	// The steps of the dialog are view transitions (steps.ts): the dialog changes its size smoothly, and what was clicked glides to where it
	// stands afterwards (a tile to the header of its list, the chosen driver's row to the card that then stands for it).
	const dialogElement = () => document.querySelector<HTMLDialogElement>('dialog[data-testid="device-dialog"]');
	const step: Step = (update, glide) => dialogStep(dialogElement(), update, glide);
	const settle = (update: () => void) => dialogSettle(dialogElement(), update);
	function choose(value: string) {
		const row = document.querySelector<HTMLElement>(`[data-testid="device-option-${CSS.escape(value)}"]`);
		step(() => take(value), { name: 'chosen-driver', from: row, to: () => document.getElementById('device-choice') });
	}
	function take(value: string) {
		setPicking(false);
		if (value === choice) {
			// the same one again: its options are there already; asked for anew only if they could not be read
			if (!schema) setAgain((n) => n + 1);
			return;
		}
		const [which, ...rest] = value.split(':');
		const name = rest.join(':');
		if (which === 'driver') { setKind('driver'); setDriver(name); setFile(''); }
		else { setKind('file'); setFile(name); setDriver(''); }
		setSchema(null);
	}
	// the options: which come first, which are folded away (see splitOptions); the channels have a tab of their own when the device has some
	const [tab, setTab] = useState<'options' | 'channels'>('options');
	const hasChannelTab = from !== null && (schema?.config.some((p) => p.name === 'channel_names') ?? false);
	const simulating = values.simulate?.checked ?? false;
	const split = schema ? splitOptions(schema.config, simulating, (q) => isChanged(q, values[q.name])) : null;
	const channelCount = channelLists(live?.state).reduce((n, l) => n + l.channels.length, 0);
	const renderOption = (p: Param, within?: string) => (
		<OptionField key={p.name} param={p} within={within} source={choiceSource} secrets={secrets} depends={p.choices_depend_on?.length ? Object.fromEntries(p.choices_depend_on.map((n) => [n, values[n]?.text ?? ''])) : undefined}
			value={values[p.name] ?? { text: '', checked: false, touched: false, secret: null }} onChange={(v) => setValues((all) => ({ ...all, [p.name]: v }))} />
	);
	// a Python device: where its Python comes from is the file's business; the person may override it here
	const isPython = kind === 'file' || kind === 'package' || shippedPython;
	return (
		<Dialog title={editing ? `Change ${deviceId}` : copyOf ? `Duplicate ${copyOf}` : 'Add a device'} testId="device-dialog" onClose={onClose} top={!editing}>
			{(close) => naming ? (
				<StartStep id={naming.id} entry={naming.entry} labelled={naming.labelled} onEdit={onEdit} fallback={labelsFrom(schema?.config.find((p) => p.name === 'channel_names')?.default)} actions={schema?.actions?.map((a) => a.name) ?? []} close={close} />
			) : (
				<form className="flex min-h-0 flex-col" onSubmit={(e) => { e.preventDefault(); void save(close); }}>
					<DialogBody>
						{!editing && kind !== 'file' && kind !== 'driver' && (
							<button type="button" data-testid="kind-device" className="flex items-center gap-1 self-start text-xs text-accent hover:underline" onClick={() => step(() => { setKind(driver && !file ? 'driver' : 'file'); setSchema(null); })}>
								<Icon name="chevron-left" size={12} />Choose from the drivers instead
							</button>
						)}
						{kind === 'remote' && <p className="text-sm text-muted">The device runs in a worker on another machine. After adding it, create a token for it under “Remote workers”.</p>}
						{(kind === 'file' || kind === 'driver') && (
							<FormRow label="Device" htmlFor="device-choice">
								{choice && !picking ? (
									<div id="device-choice" data-testid="field-device" data-value={choice} className="flex items-center gap-3 rounded-lg border border-line bg-field px-3 py-2">
										<Icon name={CATEGORY_ICONS[picked?.key ?? (kind === 'file' ? 'workspace' : 'other')] ?? 'more'} size={20} className="text-muted" />
										<div className="flex min-w-0 flex-1 flex-col">
											<span className="truncate text-sm text-ink">{picked ? <DriverName d={picked} /> : choice.replace(/^(file|driver):/, '')}</span>
											{picked && subtitle(picked.title, picked.doc) && <span className="truncate text-xs text-muted">{subtitle(picked.title, picked.doc)}</span>}
										</div>
										{!editing && <Button type="button" data-testid="device-change" onClick={() => step(() => setPicking(true))}>Change…</Button>}
									</div>
								) : (
									<DriverPicker groups={instrumentGroups} onChoose={choose} step={step} />
								)}
								{editing && deviceId && shippedPython && (
									<p className="mt-1 text-xs text-muted">This driver comes with LabOrchestra and is updated with it. <button type="button" data-testid="customize-driver" className="text-accent hover:underline" onClick={() => void api.customizeShippedDriver(deviceId).then(onClose, (e: Error) => setError(e.message))}>Make my own copy to change it…</button></p>
								)}
								{!editing && choice && picking && (
									<button type="button" data-testid="device-keep" className="mt-1 self-start text-xs text-accent hover:underline" onClick={() => step(() => setPicking(false))}>
										Keep {picked ? fullName(picked) : choice.replace(/^(file|driver):/, '')}
									</button>
								)}
								{!editing && (!choice || picking) && (
									<p className="mt-1 text-xs text-muted">
										Your instrument is not listed? A driver for it is a Python file.{' '}
										{onNewPython && <button type="button" data-testid="new-python-driver" className="text-accent hover:underline" onClick={onNewPython}>Write a new Python driver…</button>}{' '}
										A device can also come from a{' '}
										<button type="button" data-testid="kind-package" title="A device that a Python package offers (entry point laborchestra.devices)" className="text-accent hover:underline" onClick={() => step(() => { setKind('package'); setPicking(false); setSchema(contents?.schema ?? null); })}>Python package</button>
										{' '}or run on{' '}
										<button type="button" data-testid="kind-remote" title="The device runs in a worker on another machine, which connects with a token" className="text-accent hover:underline" onClick={() => step(() => { setKind('remote'); setPicking(false); setSchema(null); })}>another computer</button>.
									</p>
								)}
							</FormRow>
						)}
						{kind === 'package' && (
							<>
								<FormRow label="Package" htmlFor="device-package">
									<span className="flex gap-2">
										<Input id="device-package" data-testid="field-package" className="flex-1 font-mono" value={pkg} disabled={editing} placeholder="laborchestra-elliptec==1.2, or a folder" onChange={(e) => { setPkg(e.target.value); setContents(null); setSchema(null); }} />
										<Button type="button" data-testid="look-inside" icon="search" disabled={!pkg.trim() || describing} onClick={() => void lookInside(null)}>Look inside</Button>
									</span>
								</FormRow>
								{contents && (
									<div className="flex flex-col gap-2 text-sm" data-testid="package-contents">
										<FormRow label="Device" htmlFor="device-entry">
											<Select id="device-entry" data-testid="field-entry" value={pkgEntry} disabled={editing} onChange={(e) => { setPkgEntry(e.target.value); void lookInside(e.target.value); }}>
												<option value="">choose…</option>
												{contents.devices.map((d) => <option key={d.name} value={d.name}>{d.name} ({d.package} {d.version})</option>)}
											</Select>
										</FormRow>
										{contents.devices.length === 0 && <p className="text-warn">This package offers no devices (entry point group laborchestra.devices).</p>}
										{contents.widgets.length > 0 && <p className="text-xs text-faint">It also brings widgets: {contents.widgets.map((w) => w.name).join(', ')}. You find them under “Add widget” once the device is added.</p>}
									</div>
								)}
							</>
						)}
						{describing && <p className="text-sm text-muted" data-testid="describing">Loading what {kind === 'package' ? 'the package' : 'the file'} offers… (the first time it may need to set up an environment)</p>}
						{!editing && (kind === 'remote' || (schema && !picking)) && (
							<Row label="Id" htmlFor="device-id" strong error={idProblem} help={idProblem ? null : `What the device is called in scripts (lab.${SNAKE.test(id) ? id : '<id>'}), on the dashboard and in recordings.`}>
								<Input id="device-id" data-testid="field-id" className="w-full font-mono" value={id} placeholder="e.g. vacuum_pressure" onChange={(e) => { setId(e.target.value); setIdTyped(true); setIdProblem(null); }} />
							</Row>
						)}
						{schema && !picking && (
							<section className="flex flex-col gap-4" data-testid="options">
								{hasChannelTab && (
									<Segmented label="Show" value={tab} options={[{ value: 'options', label: 'Options', testId: 'tab-options' }, { value: 'channels', label: channelCount > 0 ? `Channels (${channelCount})` : 'Channels', testId: 'tab-channels' }]} onChange={(t) => setTab(t as 'options' | 'channels')} />
								)}
								{tab === 'options' && (
									<>
										{kind === 'package' && schema.doc && <p className="text-sm text-muted">{schema.doc}</p>}
										{schema.config.length === 0 && <p className="text-sm text-faint">This device has no options.</p>}
										{split?.simulate && (
											// the simulation and its own options, set apart: amber while the device runs without its instrument
											<div className={`-mx-3 flex flex-col gap-4 rounded-lg px-3 py-3 transition-colors ${simulating ? 'bg-warn/10' : 'bg-raised/60'}`} data-testid="simulation">
												{renderOption(split.simulate)}
												{split.simulation.map((q) => renderOption(q, 'simulate_'))}
											</div>
										)}
										{split?.main.map((q) => renderOption(q))}
										{Object.keys(kept).length > 0 && <p className="text-xs text-warn">Not offered by this file, kept as they are: {Object.keys(kept).join(', ')}</p>}
									</>
								)}
							</section>
						)}
						{schema && !picking && from !== null && hasChannelTab && tab === 'channels' && (
							<ChannelLabels device={id} state={live?.state ?? null} units={live?.schema?.units ?? schema.units} actions={schema.actions?.map((a) => a.name) ?? []}
								labels={labels} fallback={labelsFrom(schema.config.find((p) => p.name === 'channel_names')?.default)} onChange={setLabels}
								before={editing && live?.state ? Object.fromEntries(channelLists(live.state).map((l) => [l.path, l.channels.map((c) => String(c.name ?? ''))])) : undefined}
								inverted={schema.config.some((p) => p.name === 'inverted_channels') ? inverted : undefined} onInvert={setInverted} />
						)}
						{(kind === 'remote' || (schema && !picking && tab === 'options')) && (
							<>
								<Row label="Description" htmlFor="device-description" help="A note for this lab: what the device is for or what is connected to it. AI assistants read it too.">
									<Input id="device-description" aria-label="Description (optional)" className="w-full" placeholder="optional" value={description} onChange={(e) => setDescription(e.target.value)} />
								</Row>
								{schema && !picking && split && split.more.length > 0 && (() => {
									const changedMore = split.more.filter((q) => isChanged(q, values[q.name])).length;
									return (
										<Fold key={chosen || pkgEntry} testId="more-options" title="More options" open={changedMore > 0} note={changedMore > 0 ? `${split.more.length}, ${changedMore} changed` : `${split.more.length}, all at their defaults`}>
											{split.more.map((q) => renderOption(q))}
										</Fold>
									);
								})()}
								{isPython && (schema || editing) && !picking && (
									<Fold testId="advanced" title="Advanced">
										<FormRow label="Python (optional)" htmlFor="device-python" hint={kind === 'package' ? 'Empty: any Python the package runs on.' : 'Empty: the file decides (requires-python in its “# /// script” header), else Python 3.11 or newer. Use this for another version, or the path of a particular interpreter (a 32-bit one for a 32-bit vendor library).'}>
										<Input id="device-python" list="pythons" value={python} placeholder='a version such as "3.12", or a path to an interpreter' onChange={(e) => setPython(e.target.value)} />
										<datalist id="pythons">
											{pythons.map((p) => <option key={p.path} value={p.path}>{`${p.implementation ?? 'Python'} ${p.version}`}</option>)}
										</datalist>
									</FormRow>
									</Fold>
								)}
							</>
						)}
						{error && <ErrorText testId="dialog-error">{error}</ErrorText>}
					</DialogBody>
					<DialogFooter>
						<Button type="button" variant="ghost" onClick={close}>Cancel</Button>
						<Button variant="primary" data-testid="save-device" disabled={saving || describing || picking || (kind !== 'remote' && !schema)}>{editing ? 'Save' : 'Add device'}</Button>
					</DialogFooter>
				</form>
			)}
		</Dialog>
	);
}
