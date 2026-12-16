// Choosing a driver: the kinds of instrument as tiles, then the drivers of a kind; a search looks through all. Used by the device dialog
// (client) and by the docs' page of the drivers that come with LabOrchestra (docs/src/components/drivers/), so both show the same list.
import { type ReactNode, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { Step } from './steps';
import { Icon, IconButton, type IconName, Input } from './ui';

/** The short words a driver names as its `category`, in the order of the list, with the name shown. Another word gets a group of its own (its words capitalized). */
export const CATEGORIES: [string, string][] = [
	['oscilloscope', 'Oscilloscopes and digitizers'], ['source', 'Signal sources'], ['optics', 'Lasers and optics'], ['imaging', 'Cameras and spectrometers'],
	['motion', 'Positioners and motion'], ['vacuum', 'Vacuum'], ['environment', 'Temperature and environment'], ['electrical', 'Electrical measurement'],
	['power', 'Power supplies'], ['io', 'Digital I/O and infrastructure'], ['other', 'Other'], ['example', 'Examples'],
];
const CATEGORY_ORDER = CATEGORIES.map(([key]) => key);
/** The picture of each kind of instrument in the first step of choosing a driver. */
export const CATEGORY_ICONS: Record<string, IconName> = {
	workspace: 'code', oscilloscope: 'scope', source: 'wave', optics: 'lens', imaging: 'camera', motion: 'move', vacuum: 'gauge', environment: 'thermometer',
	electrical: 'meter', power: 'bolt', io: 'chip', other: 'more', example: 'flask',
};
export const categoryLabel = (key: string) => CATEGORIES.find(([k]) => k === key)?.[1] ?? key.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());

export type DriverChoice = { value: string; title: string; maker?: string | null; doc: string | null; place?: number };
/** The maker in bold: the start of the title when it names the maker ("Thorlabs Elliptec stages"), else put before it ("Pico Technology PicoScope …"). */
export function DriverName({ d }: { d: DriverChoice }) {
	if (!d.maker) return <>{d.title}</>;
	const starts = d.title.toLowerCase().startsWith(d.maker.toLowerCase());
	return <><span className="font-semibold">{d.maker}</span>{starts ? d.title.slice(d.maker.length) : ` ${d.title}`}</>;
}
export const fullName = (d: DriverChoice) => (d.maker && !d.title.toLowerCase().startsWith(d.maker.toLowerCase()) ? `${d.maker} ${d.title}` : d.title);
export type DriverGroup = { key: string; label: string; items: DriverChoice[] };
/** The first sentence of a driver's description, without the marks of Markdown: enough to tell two drivers of one kind apart. */
function firstSentence(doc: string | null): string {
	const paragraph = ((doc ?? '').trim().split(/\n\s*\n/)[0] ?? '').replace(/\s+/g, ' ').replace(/`+|\*\*|__/g, '');
	return (paragraph.match(/^.*?\.(\s|$)/)?.[0] ?? paragraph).replace(/[.:\s]+$/, '');
}
/** The line under a driver's title, or null when it only says the title again ("Attocube ANC300 piezo motion controller"). */
export function subtitle(title: string, doc: string | null): string | null {
	const text = firstSentence(doc);
	const words = (t: string) => t.toLowerCase().match(/[a-z0-9]{4,}/g) ?? [];
	const own = words(text), named = new Set(words(title).map((w) => w.replace(/s$/, '')));
	return own.length === 0 || own.filter((w) => named.has(w.replace(/s$/, ''))).length >= 0.75 * own.length ? null : text;
}

/** Choosing a driver in two steps: the kind of instrument (a tile each), then the driver; a search looks through all of them at once. */
export function DriverPicker({ groups, onChoose, step = (update) => update() }: { groups: DriverGroup[]; onChoose: (value: string) => void; /** how to go from the tiles to a kind's list and back (a dialog: as a view transition in which the tile glides to the list's header line); without: at once */ step?: Step }) {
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
	const tile = (key: string | null) => gridRef.current?.querySelector<HTMLElement>(`[data-testid="device-category-${key}"]`) ?? null;
	const header = () => listRef.current?.querySelector<HTMLElement>('[data-testid="device-back"]') ?? null;
	const back = (e: { detail: number }) => {
		byKeys.current = e.detail === 0;
		left.current = category;
		step(() => setCategory(null), { name: 'chosen-kind', from: header(), to: () => tile(left.current) });
	};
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
						<button key={g.key} type="button" data-testid={`device-category-${g.key}`} className="flex min-h-14 items-center gap-3 rounded-lg border border-line bg-field px-3 py-2 text-left outline-none transition-colors hover:border-accent/60 hover:bg-hover focus-visible:border-accent focus-visible:ring-2 focus-visible:ring-accent/30" onClick={(e) => { byKeys.current = e.detail === 0; step(() => setCategory(g.key), { name: 'chosen-kind', from: e.currentTarget, to: header }); }}>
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
/** A driver as the server lists it (a Python driver that ships, or a C# driver of a plugin). */
export type DriverEntry = { name: string; title?: string | null; maker?: string | null; category?: string | null; doc: string | null };

/** The drivers grouped by what the instrument is (a person looks for "PicoScope", not for a language), the kinds in the order of CATEGORIES.
 * Within a kind: drivers for any make first (no maker: SCPI, GenICam), then by maker, the simulated ones (for trying out) last. */
export function groupDrivers(entries: DriverEntry[]): DriverGroup[] {
	const groups = new Map<string, DriverChoice[]>();
	for (const e of entries) {
		const key = (e.category ?? 'other').trim().toLowerCase().replace(/[\s-]+/g, '_');
		const place = e.name.startsWith('simulated_') ? 2 : e.maker ? 1 : 0;
		groups.set(key, [...(groups.get(key) ?? []), { value: `driver:${e.name}`, title: e.title ?? e.name, maker: e.maker, doc: e.doc, place }]);
	}
	const rank = (key: string) => { const i = CATEGORY_ORDER.indexOf(key); return key === 'example' ? 1001 : key === 'other' ? 1000 : i < 0 ? 500 : i; };
	return [...groups.entries()].sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b))
		.map(([key, items]) => ({ key, label: categoryLabel(key), items: items.sort((x, y) => (x.place ?? 1) - (y.place ?? 1) || fullName(x).localeCompare(fullName(y))) }));
}
