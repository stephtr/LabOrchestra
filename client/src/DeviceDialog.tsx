import { type ReactNode, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Button, Checkbox, Dialog, DialogBody, DialogFooter, ErrorText, FormRow, Icon, IconButton, IconName, Input, Segmented, Select } from './ui';
import { api, DeviceFile, DriverInfo, PackageContents, PythonInfo, ShippedDriver } from './api';
import { Param, Schema, useDeviceInfo } from './store';
import { ChannelLabels, labelsProblem } from './ChannelLabels';
import { channelLists, type Inverted, invertedFrom, invertedToOption, type Labels, labelsFrom, labelsToOption, withFallback } from './channelNames';

type OptionValue = { text: string; checked: boolean; touched: boolean; secret: string | null };
/** The short words a driver names as its `category`, in the order of the list, with the name shown. Another word gets a group of its own (its words capitalized). */
const CATEGORIES: [string, string][] = [
	['oscilloscope', 'Oscilloscopes and digitizers'], ['source', 'Signal sources'], ['optics', 'Lasers and optics'], ['imaging', 'Cameras and spectrometers'],
	['motion', 'Positioners and motion'], ['vacuum', 'Vacuum'], ['environment', 'Temperature and environment'], ['electrical', 'Electrical measurement'],
	['power', 'Power supplies'], ['io', 'Digital I/O and infrastructure'], ['other', 'Other'], ['example', 'Examples'],
];
const CATEGORY_ORDER = CATEGORIES.map(([key]) => key);
/** The picture of each kind of instrument in the first step of choosing a driver. */
const CATEGORY_ICONS: Record<string, IconName> = {
	workspace: 'code', oscilloscope: 'scope', source: 'wave', optics: 'lens', imaging: 'camera', motion: 'move', vacuum: 'gauge', environment: 'thermometer',
	electrical: 'meter', power: 'bolt', io: 'chip', other: 'more', example: 'flask',
};
const categoryLabel = (key: string) => CATEGORIES.find(([k]) => k === key)?.[1] ?? key.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());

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

function ChoiceSelect({ source, param, inputId, value, onChange, depends }: { source: ChoiceSource | null; param: Param; inputId: string; value: OptionValue; onChange: (v: OptionValue) => void; /** the options the list depends on, as typed so far */ depends?: Record<string, string> }) {
	const [found, setFound] = useState<{ value: string; label: string }[] | null>(null);
	const [problem, setProblem] = useState<string | null>(null);
	// "Other": typed instead of picked (a file the list does not know, a unit that is not found now)
	const [typing, setTyping] = useState(false);
	const look = () => {
		setFound(null);
		setProblem(null);
		(param.choices === 'serial_ports' ? api.listSerialPorts()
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
				{typed(ports ? 'no serial port found; type one, e.g. "COM3"' : param.required ? 'type it' : 'type it, or leave it empty', false)}
				{problem ? <p className="text-xs text-warn">{problem}</p> : !ports && <p className="text-xs text-faint">Nothing found. A unit that another program or a running device has open is not listed.</p>}
			</div>
		);
	return (
		<div className="flex flex-col gap-1">
			<div className="flex gap-1.5">
				<Select id={inputId} data-testid={`choice-${param.name}`} className="min-w-0 flex-1" value={value.text} onChange={(e) => (e.target.value === '\u0000other' ? setTyping(true) : onChange({ ...value, text: e.target.value }))}>
					<option value="">{found === null ? 'looking…' : param.required || ports ? 'choose…' : 'the first one found'}</option>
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

function OptionField({ param, source, value, secrets, onChange, depends }: { param: Param; source: ChoiceSource | null; value: OptionValue; secrets: string[]; onChange: (v: OptionValue) => void; depends?: Record<string, string> }) {
	// A text option that looks like a serial port, in a file written before option_choices existed: the file is not changed, but the list can be used here
	const [portList, setPortList] = useState(false);
	const looksLikePort = !param.choices && param.type === 'str' && /^(port|serial_port|com_port)$/.test(param.name) && source !== null && !('driver' in source && !source.shipped); // C# drivers list their units themselves
	if (portList) param = { ...param, choices: 'serial_ports' };
	const placeholder = param.required ? 'required' : param.default === null || param.default === undefined ? 'default' : `default: ${JSON.stringify(param.default)}`;
	const inputId = `opt-${param.name}`;
	if (param.type === 'bool')
		return (
			<label className="flex items-center gap-2 h-8 self-end font-mono text-xs" data-testid={`option-${param.name}`}>
				<Checkbox id={inputId} checked={value.checked} onChange={(v) => onChange({ ...value, checked: v, touched: true })} />
				{param.name}
			</label>
		);
	return (
		<div className="flex min-w-0 flex-col gap-1" data-testid={`option-${param.name}`}>
			<div className="flex items-baseline justify-between gap-2 text-xs">
				<label className="truncate font-mono text-muted" htmlFor={inputId}>
					{param.name}
					{param.required && <span className="text-bad" title="required"> *</span>}
				</label>
				{looksLikePort && value.secret === null && (
					<button type="button" data-testid={`choice-ports-${param.name}`} className="flex-none text-faint hover:text-ink" onClick={() => setPortList(!portList)}>
						{portList ? 'type it' : 'pick a serial port'}
					</button>
				)}
				{(secrets.length > 0 || value.secret !== null) && (
					<button type="button" className="flex-none text-faint hover:text-ink" onClick={() => onChange({ ...value, secret: value.secret === null ? '' : null })}>
						{value.secret === null ? 'use a secret' : 'use a value'}
					</button>
				)}
			</div>
			{value.secret !== null ? (
				<Select id={inputId} value={value.secret} onChange={(e) => onChange({ ...value, secret: e.target.value })}>
					<option value="">choose a secret…</option>
					{secrets.map((s) => <option key={s}>{s}</option>)}
				</Select>
			) : param.values ? (
				<Select id={inputId} data-testid={`choice-${param.name}`} value={value.text} onChange={(e) => onChange({ ...value, text: e.target.value })}>
					<option value="">{param.required ? 'choose…' : placeholder}</option>
					{param.values.map((v) => {
						const text = param.type === 'json' ? JSON.stringify(v) : String(v);
						return <option key={text} value={text}>{String(v)}</option>;
					})}
				</Select>
			) : param.choices && (source || param.choices === 'serial_ports') ? (
				<ChoiceSelect source={source} param={param} inputId={inputId} value={value} onChange={onChange} depends={depends} />
			) : (
				<Input id={inputId} type={param.type === 'int' || param.type === 'float' ? 'number' : 'text'} step="any" placeholder={placeholder} value={value.text} onChange={(e) => onChange({ ...value, text: e.target.value })} />
			)}
		</div>
	);
}

/** Add a device (deviceId null) or change one: choose the file, fill in the options the file offers. */
/** A free id for a copy: gauge -> gauge_2 (gauge_2 -> gauge_3). */
type DriverChoice = { value: string; title: string; maker?: string | null; doc: string | null; place?: number };
/** The maker in bold: the start of the title when it names the maker ("Thorlabs Elliptec stages"), else put before it ("Pico Technology PicoScope …"). */
function DriverName({ d }: { d: DriverChoice }) {
	if (!d.maker) return <>{d.title}</>;
	const starts = d.title.toLowerCase().startsWith(d.maker.toLowerCase());
	return <><span className="font-semibold">{d.maker}</span>{starts ? d.title.slice(d.maker.length) : ` ${d.title}`}</>;
}
const fullName = (d: DriverChoice) => (d.maker && !d.title.toLowerCase().startsWith(d.maker.toLowerCase()) ? `${d.maker} ${d.title}` : d.title);
type DriverGroup = { key: string; label: string; items: DriverChoice[] };
/** The first sentence of a driver's description, without the marks of Markdown: enough to tell two drivers of one kind apart. */
function firstSentence(doc: string | null): string {
	const paragraph = ((doc ?? '').trim().split(/\n\s*\n/)[0] ?? '').replace(/\s+/g, ' ').replace(/`+|\*\*|__/g, '');
	return (paragraph.match(/^.*?\.(\s|$)/)?.[0] ?? paragraph).replace(/[.:\s]+$/, '');
}
/** The line under a driver's title, or null when it only says the title again ("Attocube ANC300 piezo motion controller"). */
function subtitle(title: string, doc: string | null): string | null {
	const text = firstSentence(doc);
	const words = (t: string) => t.toLowerCase().match(/[a-z0-9]{4,}/g) ?? [];
	const own = words(text), named = new Set(words(title).map((w) => w.replace(/s$/, '')));
	return own.length === 0 || own.filter((w) => named.has(w.replace(/s$/, ''))).length >= 0.75 * own.length ? null : text;
}

/** Choosing a driver in two steps: the kind of instrument (a tile each), then the driver; a search looks through all of them at once. */
function DriverPicker({ groups, onChoose }: { groups: DriverGroup[]; onChoose: (value: string) => void }) {
	const [category, setCategory] = useState<string | null>(null);
	const [query, setQuery] = useState('');
	const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
	const found = words.length === 0 ? [] : groups.flatMap((g) => g.items.map((d) => ({ ...d, group: g })))
		.filter((d) => words.every((w) => `${fullName(d)} ${d.value} ${d.doc ?? ''} ${d.group.label}`.toLowerCase().includes(w)));
	const open = groups.find((g) => g.key === category);
	const grid = words.length === 0 && !open;
	// The grid's height is kept for the list of a kind and the search results (which scroll in it), so the dialog does not jump between the steps.
	const gridRef = useRef<HTMLDivElement>(null);
	const [height, setHeight] = useState<number | null>(null);
	useLayoutEffect(() => {
		if (grid && gridRef.current && groups.length > 0) setHeight(gridRef.current.getBoundingClientRect().height);
	}, [grid, groups.length]);
	// The keyboard follows the steps: into the list of a kind, and back onto its tile.
	const listRef = useRef<HTMLDivElement>(null);
	const left = useRef<string | null>(null);
	const byKeys = useRef(false); // a click with the keyboard (Enter, Space) has detail 0: only then does the focus follow
	useEffect(() => {
		if (!byKeys.current) return;
		if (open) listRef.current?.querySelector<HTMLElement>('[data-testid="device-back"]')?.focus();
		else if (grid && left.current) gridRef.current?.querySelector<HTMLElement>(`[data-testid="device-category-${left.current}"]`)?.focus();
	}, [open, grid]);
	const back = (e: { detail: number }) => { byKeys.current = e.detail === 0; left.current = category; setCategory(null); };
	const row = (d: DriverChoice, group?: DriverGroup) => {
		const sub = subtitle(d.title, d.doc);
		return (
			<li key={d.value}>
				<button type="button" data-testid={`device-option-${d.value}`} className="group flex w-full items-center gap-3 px-3 py-2.5 text-left outline-none hover:bg-hover focus-visible:bg-hover focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent/50" onClick={() => onChoose(d.value)}>
					<span className="flex min-w-0 flex-1 flex-col gap-0.5">
						<span className="text-sm text-ink"><DriverName d={d} /></span>
						{sub && <span className="line-clamp-2 text-xs text-muted">{sub}</span>}
					</span>
					{group && <span className="flex shrink-0 items-center gap-1 text-xs text-faint"><Icon name={CATEGORY_ICONS[group.key] ?? 'more'} size={14} />{group.label}</span>}
					<Icon name="chevron-right" size={14} className="shrink-0 text-faint transition-transform group-hover:translate-x-0.5 group-hover:text-muted" />
				</button>
			</li>
		);
	};
	const list = (items: ReactNode) => <ul className="min-h-0 divide-y divide-line overflow-y-auto rounded-lg border border-line bg-field">{items}</ul>;
	return (
		<div className="flex flex-col gap-2" data-testid="device-picker">
			<div className="relative">
				<Icon name="search" className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-faint" />
				<Input data-testid="device-search" className="w-full !pl-8 !pr-8" placeholder="Search drivers (maker, model, kind)" value={query} onChange={(e) => setQuery(e.target.value)}
					onKeyDown={(e) => {
						if (e.key === 'Enter') { e.preventDefault(); if (found[0]) onChoose(found[0].value); }
						if (e.key === 'Escape' && query) { e.preventDefault(); e.stopPropagation(); setQuery(''); } // clears the search, does not close the dialog
					}} />
				{query && <IconButton icon="close" label="Clear the search" small className="absolute right-1 top-1/2 -translate-y-1/2" onClick={() => setQuery('')} />}
			</div>
			<div ref={listRef} className={grid ? undefined : 'flex flex-col gap-2'} style={grid || !height ? undefined : { height }}>
			{words.length > 0 ? (
				found.length > 0 ? list(found.map((d) => row(d, d.group)))
					: <p className="px-1 py-2 text-sm text-muted" data-testid="device-search-empty">No driver matches “{query.trim()}”.</p>
			) : open ? (
				<>
					{/* the whole row goes back, not only the arrow: a small arrow alone was hard to hit */}
					<button type="button" data-testid="device-back" title="Back to all kinds" aria-label={`${open.label}: back to all kinds`} onClick={back}
						className="group -mx-1 flex shrink-0 items-center gap-2 rounded-md px-1 py-1 text-left outline-none transition-colors hover:bg-hover focus-visible:ring-2 focus-visible:ring-accent/30">
						<Icon name="chevron-left" size={16} className="shrink-0 text-muted transition-transform group-hover:-translate-x-0.5 group-hover:text-ink" />
						<Icon name={CATEGORY_ICONS[open.key] ?? 'more'} className="text-muted" />
						<span className="flex-1 text-sm font-medium text-ink">{open.label}</span>
						<span className="text-xs text-faint tabular-nums">{open.items.length === 1 ? '1 driver' : `${open.items.length} drivers`}</span>
					</button>
					{list(open.items.map((d) => row(d)))}
				</>
			) : (
				<div ref={gridRef} className="grid grid-cols-2 gap-2" data-testid="device-categories">
					{groups.map((g) => (
						<button key={g.key} type="button" data-testid={`device-category-${g.key}`} className="flex min-h-14 items-center gap-3 rounded-lg border border-line bg-field px-3 py-2 text-left outline-none transition-colors hover:border-accent/60 hover:bg-hover focus-visible:border-accent focus-visible:ring-2 focus-visible:ring-accent/30" onClick={(e) => { byKeys.current = e.detail === 0; setCategory(g.key); }}>
							<span className="flex size-9 shrink-0 items-center justify-center rounded-md bg-raised text-muted"><Icon name={CATEGORY_ICONS[g.key] ?? 'more'} size={20} /></span>
							<span className="min-w-0 flex-1 text-sm leading-tight text-ink">{g.label}</span>
							<span className="shrink-0 rounded-full bg-raised px-1.5 text-[11px] text-muted tabular-nums">{g.items.length}</span>
						</button>
					))}
				</div>
			)}
			</div>
		</div>
	);
}

export function copyId(of: string, taken: readonly string[]): string {
	const base = of.replace(/_\d+$/, '');
	for (let n = 2; ; n++) if (!taken.includes(`${base}_${n}`)) return `${base}_${n}`;
}

/** After "Add device": waits until the new device runs and says how many channels it has, then asks for their labels (with what each one
 * reads, so that a person can tell the sockets apart). A device with one channel needs none; one that does not start is labelled later. */
function NamingStep({ id, entry, fallback, actions, close }: { id: string; entry: Record<string, unknown>; fallback: Labels; actions: string[]; close: () => void }) {
	const info = useDeviceInfo(id);
	const [labels, setLabels] = useState<Labels>({});
	const [error, setError] = useState<string | null>(null);
	const [saving, setSaving] = useState(false);
	const lists = channelLists(info?.state);
	const count = lists.reduce((n, l) => n + l.channels.length, 0);
	const failed = info?.status === 'error' && count === 0;
	useEffect(() => {
		if (info?.status === 'ready' && info.state && count < 2) close(); // nothing to tell apart
	}, [info?.status, count]); // eslint-disable-line react-hooks/exhaustive-deps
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
	return (
		<form className="flex min-h-0 flex-col" data-testid="channel-naming" onSubmit={(e) => { e.preventDefault(); void save(); }}>
			<DialogBody>
				<p className="text-sm text-ink">{id} was added.</p>
				{count >= 2 ? (
					<ChannelLabels device={id} state={info!.state} units={info?.schema?.units} actions={actions} labels={labels} fallback={fallback} onChange={setLabels} />
				) : failed ? (
					<p className="text-sm text-muted">It did not start{info?.error ? `: ${info.error}` : ''}. Label its channels later with Change… on the Devices page.</p>
				) : (
					<p className="text-sm text-muted" data-testid="channel-naming-waiting">Starting {id}… Once it runs it says how many channels it has, and you can label them here.</p>
				)}
				{error && <ErrorText testId="dialog-error">{error}</ErrorText>}
			</DialogBody>
			<DialogFooter>
				<Button type="button" variant="ghost" data-testid="channel-naming-skip" onClick={close}>{count >= 2 ? 'Skip' : 'Close'}</Button>
				{count >= 2 && <Button variant="primary" data-testid="channel-naming-save" disabled={saving}>Save labels</Button>}
			</DialogFooter>
		</form>
	);
}

/** Adds (deviceId null), changes (deviceId) or duplicates a device (copyOf: a new device filled in from that one's entry in devices.json; it is
 * added only when saved, so that a port can be changed first). */
export function DeviceDialog({ deviceId, copyOf, takenIds = [], onClose, onNewPython }: { deviceId: string | null; copyOf?: string; takenIds?: readonly string[]; onClose: () => void; onNewPython?: () => void }) {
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
	const [naming, setNaming] = useState<{ id: string; entry: Record<string, unknown> } | null>(null);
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
				setSchema(described);
				setValues(initialValues(described, saved.current));
				setLabels(labelsFrom(saved.current?.channel_names));
				setInverted(invertedFrom(saved.current?.inverted_channels));
				setDescribing(false);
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
	}, [kind, chosen, editing]);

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
			if (!editing && labelParam !== undefined && !copyOf) setNaming({ id, entry });
			else close();
		} catch (e) {
			setError((e as Error).message);
		} finally {
			setSaving(false);
		}
	}

	// Python files and C# drivers are one kind for the person adding a device: they choose from one list, and which one it is follows from the choice
	const KINDS = [
		{ value: 'device', label: 'Device', title: 'A Python file of the workspace, or a driver of the server or of a plugin', testId: 'kind-device' },
		{ value: 'package', label: 'Package', title: 'A device that a Python package offers (entry point laborchestra.devices)', testId: 'kind-package' },
		{ value: 'remote', label: 'Remote', title: 'The device runs in a worker on another machine, which connects with a token', testId: 'kind-remote' },
	] as const;
	/** The drivers that come with LabOrchestra (Python files and C#, one list) grouped by what the instrument is: a person looks for "PicoScope", not for a language. */
	const instrumentGroups = (() => {
		const groups = new Map<string, DriverChoice[]>();
		const add = (category: string | null | undefined, value: string, title: string | null | undefined, maker: string | null | undefined, name: string, doc: string | null) => {
			const key = (category ?? 'other').trim().toLowerCase().replace(/[\s-]+/g, '_');
			// within a kind: drivers for any make first (no maker: SCPI, GenICam), then by maker, the simulated ones (for trying out) last
			const place = name.startsWith('simulated_') ? 2 : maker ? 1 : 0;
			groups.set(key, [...(groups.get(key) ?? []), { value, title: title ?? name, maker, doc, place }]);
		};
		for (const s of shipped) add(s.category, `driver:${s.name}`, s.title, s.maker, s.name, s.doc);
		for (const d of drivers) add(d.category, `driver:${d.driver}`, d.title, d.maker, d.driver, d.doc);
		const rank = (key: string) => { const i = CATEGORY_ORDER.indexOf(key); return key === 'example' ? 1001 : key === 'other' ? 1000 : i < 0 ? 500 : i; };
		const own = (file === '' || files.some((f) => f.file === file) ? files : [...files, { file, devices: [] }])
			.map((f) => ({ value: `file:${f.file}`, title: f.file, doc: f.devices.length > 0 ? `Used by ${f.devices.join(', ')}.` : null }));
		const sorted: DriverGroup[] = [...groups.entries()].sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b))
			.map(([key, items]) => ({ key, label: categoryLabel(key), items: items.sort((x, y) => (x.place ?? 1) - (y.place ?? 1) || fullName(x).localeCompare(fullName(y))) }));
		return own.length > 0 ? [{ key: 'workspace', label: 'Your Python files', items: own }, ...sorted] : sorted;
	})();
	const shownKind = kind === 'file' || kind === 'driver' ? 'device' : kind;
	/** The choice in the one list: `file:devices/x.py` or `driver:name`. */
	const choice = kind === 'file' ? (file ? `file:${file}` : '') : kind === 'driver' ? (driver ? `driver:${driver}` : '') : '';
	const picked = instrumentGroups.flatMap((g) => g.items.map((d) => ({ ...d, key: g.key }))).find((d) => d.value === choice);
	const [picking, setPicking] = useState(false);
	function choose(value: string) {
		setPicking(false);
		const [which, ...rest] = value.split(':');
		const name = rest.join(':');
		if (which === 'driver') { setKind('driver'); setDriver(name); setFile(''); }
		else { setKind('file'); setFile(name); setDriver(''); }
		setSchema(null);
	}
	// a Python device: where its Python comes from is the file's business; the person may override it here
	const isPython = kind === 'file' || kind === 'package' || shippedPython;
	return (
		<Dialog title={editing ? `Change ${deviceId}` : copyOf ? `Duplicate ${copyOf}` : 'Add a device'} testId="device-dialog" onClose={onClose}>
			{(close) => naming ? (
				<NamingStep id={naming.id} entry={naming.entry} fallback={labelsFrom(schema?.config.find((p) => p.name === 'channel_names')?.default)} actions={schema?.actions?.map((a) => a.name) ?? []} close={close} />
			) : (
				<form className="flex min-h-0 flex-col" onSubmit={(e) => { e.preventDefault(); void save(close); }}>
					<DialogBody>
						{!editing && <Segmented label="Kind of device" value={shownKind} options={[...KINDS]} onChange={(k) => { setKind(k === 'device' ? (driver && !file ? 'driver' : 'file') : k); setSchema(null); }} />}
						{!editing && (
							<FormRow label="Id" htmlFor="device-id" error={idProblem}>
								<Input id="device-id" data-testid="field-id" value={id} placeholder="e.g. vacuum_pressure" onChange={(e) => { setId(e.target.value); setIdProblem(null); }} />
							</FormRow>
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
										{!editing && <Button type="button" data-testid="device-change" onClick={() => setPicking(true)}>Change…</Button>}
									</div>
								) : (
									<DriverPicker groups={instrumentGroups} onChoose={choose} />
								)}
								{editing && deviceId && shippedPython && (
									<p className="mt-1 text-xs text-muted">This driver comes with LabOrchestra and is updated with it. <button type="button" data-testid="customize-driver" className="text-accent hover:underline" onClick={() => void api.customizeShippedDriver(deviceId).then(onClose, (e: Error) => setError(e.message))}>Make my own copy to change it…</button></p>
								)}
								{!editing && choice && picking && (
									<button type="button" data-testid="device-keep" className="mt-1 self-start text-xs text-accent hover:underline" onClick={() => setPicking(false)}>
										Keep {picked ? fullName(picked) : choice.replace(/^(file|driver):/, '')}
									</button>
								)}
								{!editing && (!choice || picking) && (
									<p className="mt-1 text-xs text-muted">
										Your instrument is not listed? A driver for it is a Python file.{' '}
										{onNewPython && <button type="button" data-testid="new-python-driver" className="text-accent hover:underline" onClick={onNewPython}>Write a new Python driver…</button>}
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
						{schema && !picking && (
							<fieldset className="flex flex-col gap-3 rounded-lg border border-line p-4">
								<legend className="px-1.5 text-xs text-muted">Options</legend>
								{schema.doc && <p className="text-sm text-muted">{schema.doc}</p>}
								{schema.config.length === 0 && <p className="text-sm text-faint">This device has no options.</p>}
								<div className="grid gap-x-4 gap-y-3 sm:grid-cols-2">
									{schema.config.filter((p) => p.name !== 'channel_names' && p.name !== 'inverted_channels').map((p) => (
										<OptionField key={p.name} param={p} source={choiceSource} secrets={secrets} depends={p.choices_depend_on?.length ? Object.fromEntries(p.choices_depend_on.map((n) => [n, values[n]?.text ?? ''])) : undefined} value={values[p.name] ?? { text: '', checked: false, touched: false, secret: null }} onChange={(v) => setValues({ ...values, [p.name]: v })} />
									))}
								</div>
								{Object.keys(kept).length > 0 && <p className="text-xs text-warn">Not offered by this file, kept as they are: {Object.keys(kept).join(', ')}</p>}
								{schema.config.some((p) => p.name === 'channel_names') && from === null && (
									<p className="text-xs text-muted" data-testid="channel-labels-later">Its channels are labelled once it runs, when it says how many it has: this dialog asks after Add device.</p>
								)}
							</fieldset>
						)}
						{schema && !picking && from !== null && schema.config.some((p) => p.name === 'channel_names') && (
							<ChannelLabels device={id} state={live?.state ?? null} units={live?.schema?.units ?? schema.units} actions={schema.actions?.map((a) => a.name) ?? []}
								labels={labels} fallback={labelsFrom(schema.config.find((p) => p.name === 'channel_names')?.default)} onChange={setLabels}
								before={editing && live?.state ? Object.fromEntries(channelLists(live.state).map((l) => [l.path, l.channels.map((c) => String(c.name ?? ''))])) : undefined}
								inverted={schema.config.some((p) => p.name === 'inverted_channels') ? inverted : undefined} onInvert={setInverted} />
						)}
						<FormRow label="Description (optional)" htmlFor="device-description" hint="A note for this lab: what the device is for or what is connected to it. AI assistants read it too.">
							<Input id="device-description" value={description} onChange={(e) => setDescription(e.target.value)} />
						</FormRow>
						{isPython && (schema || editing) && !picking && (
							<details data-testid="advanced" className="group rounded-lg border border-line">
								<summary className="flex cursor-pointer list-none items-center gap-1.5 px-3 py-2 text-sm text-muted hover:text-ink">
									<Icon name="chevron-right" size={14} className="transition-transform group-open:rotate-90" />
									Advanced
								</summary>
								<div className="flex flex-col gap-3 border-t border-line px-3 py-3">
									<FormRow label="Python (optional)" htmlFor="device-python" hint={kind === 'package' ? 'Empty: any Python the package runs on.' : 'Empty: the file decides (requires-python in its “# /// script” header), else Python 3.11 or newer. Use this for another version, or the path of a particular interpreter (a 32-bit one for a 32-bit vendor library).'}>
										<Input id="device-python" list="pythons" value={python} placeholder='a version such as "3.12", or a path to an interpreter' onChange={(e) => setPython(e.target.value)} />
										<datalist id="pythons">
											{pythons.map((p) => <option key={p.path} value={p.path}>{`${p.implementation ?? 'Python'} ${p.version}`}</option>)}
										</datalist>
									</FormRow>
								</div>
							</details>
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
