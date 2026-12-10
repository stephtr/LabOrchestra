import { useEffect, useId, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { createPortal } from 'react-dom';
import { api, TagSuggestion } from './api';
import { Button, IconButton, Input } from './ui';

/** Tags typed for the next recordings, as text (parsed when they are sent: "42.5" stays as typed while it is being typed). Shared by every record
 * bar of the page and kept in this browser, so a series of measurements is tagged once. */
const KEY = 'laborchestra.recordingTags';
let draft: Record<string, string> = (() => {
	try {
		const saved = JSON.parse(localStorage.getItem(KEY) ?? '{}');
		return saved && typeof saved === 'object' && !Array.isArray(saved) ? Object.fromEntries(Object.entries(saved).map(([k, v]) => [k, String(v)])) : {};
	} catch {
		return {};
	}
})();
const listeners = new Set<() => void>();

export function useDraftTags(): [Record<string, string>, (tags: Record<string, string>) => void] {
	const tags = useSyncExternalStore((l) => { listeners.add(l); return () => listeners.delete(l); }, () => draft);
	return [tags, (next) => {
		draft = next;
		localStorage.setItem(KEY, JSON.stringify(next));
		listeners.forEach((l) => l());
	}];
}

/** A typed value: a number when it reads as one, true/false, else the text. */
const NUMBER = /^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$/;

/** A number, true/false or text. "833 kHz" stays text here: the server stores it as the number 833 with the unit kHz (`tag_units`). */
export function parseTagValue(text: string): string | number | boolean {
	const t = text.trim();
	if (NUMBER.test(t)) return Number(t);
	if (t === 'true' || t === 'false') return t === 'true';
	return t;
}

/** The tags of a recording for showing, with their units ("833 kHz"). */
export function withUnits(tags: Record<string, unknown> | undefined, units: Record<string, string> | undefined): Record<string, unknown> {
	return Object.fromEntries(Object.entries(tags ?? {}).map(([k, v]) => [k, units?.[k] != null && typeof v === 'number' ? `${v} ${units[k]}` : v]));
}

/** The tags to send with a recording, or null when there are none. */
export function tagsToSend(tags: Record<string, string>): Record<string, string | number | boolean> | null {
	const entries = Object.entries(tags).filter(([k]) => k.trim());
	return entries.length ? Object.fromEntries(entries.map(([k, v]) => [k.trim(), parseTagValue(v)])) : null;
}

const show = (tags: Record<string, unknown>) => Object.entries(tags).map(([k, v]) => `#${k}=${typeof v === 'string' ? v : JSON.stringify(v)}`).join('  ');

/** The # of the record bar: lit while tags are set; opens a panel to set them, with the keys and (for text tags) the values that recordings had
 * before. While recording it shows the recording's own tags. */
export function TagsButton({ className, testId, running }: { className: string; testId: string; running: Record<string, unknown> | null }) {
	const [tags, setTags] = useDraftTags();
	const [open, setOpen] = useState(false);
	const box = useRef<HTMLSpanElement>(null);
	const shown = running ?? tags;
	const lit = Object.keys(shown).length > 0;
	const title = running ? (lit ? `Tags of this recording: ${show(running)}` : 'This recording has no tags') : lit ? `Tags of the next recordings: ${show(tags)}` : 'Tags of the next recordings';
	return (
		<>
			<span ref={box} className="inline-flex shrink-0">
			<IconButton
				icon="hash"
				label={title}
				title={title}
				data-testid={testId}
				data-lit={lit || undefined}
				aria-pressed={lit}
				className={`${className} ${lit ? '!bg-accent/15 !text-accent' : ''}`}
				onClick={() => setOpen((o) => !o)}
			/>
			</span>
			{open && <TagsPanel anchor={box} tags={tags} setTags={setTags} running={running} onClose={() => setOpen(false)} />}
		</>
	);
}

function TagsPanel({ anchor, tags, setTags, running, onClose }: { anchor: React.RefObject<HTMLSpanElement | null>; tags: Record<string, string>; setTags: (t: Record<string, string>) => void; running: Record<string, unknown> | null; onClose: () => void }) {
	const panel = useRef<HTMLDivElement>(null);
	const [place, setPlace] = useState<{ top?: number; bottom?: number; left: number; room: number } | null>(null);
	const [suggestions, setSuggestions] = useState<TagSuggestion[]>([]);
	const [key, setKey] = useState('');
	const [value, setValue] = useState('');
	const keyInput = useRef<HTMLInputElement>(null);
	const ids = useId();
	useEffect(() => void api.getTagSuggestions().then(setSuggestions, () => undefined), []);
	useLayoutEffect(() => {
		const r = anchor.current?.getBoundingClientRect();
		if (!r) return;
		// below the #, unless there is more room above it (a recording widget at the bottom of the page): then it grows upwards
		const left = Math.max(8, Math.min(r.left, window.innerWidth - 392));
		const below = window.innerHeight - r.bottom - 14, above = r.top - 14;
		setPlace(below >= 320 || below >= above ? { top: r.bottom + 6, left, room: below } : { bottom: window.innerHeight - r.top + 6, left, room: above });
	}, [anchor]);
	useEffect(() => {
		const away = (e: Event) => { if (e.target instanceof Node && !panel.current?.contains(e.target) && !anchor.current?.contains(e.target)) onClose(); };
		const escape = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
		document.addEventListener('pointerdown', away, true);
		document.addEventListener('keydown', escape);
		return () => { document.removeEventListener('pointerdown', away, true); document.removeEventListener('keydown', escape); };
	}, [anchor, onClose]);
	useEffect(() => { if (!running) keyInput.current?.focus(); }, [running]);
	const known = suggestions.find((s) => s.key === key.trim());
	const add = () => {
		const k = key.trim();
		if (!k) return;
		// a bare number for a key that had a unit gets that unit (it shows in the row, so it can be changed)
		setTags({ ...tags, [k]: known?.unit && NUMBER.test(value.trim()) ? `${value.trim()} ${known.unit}` : value });
		setKey('');
		setValue('');
		keyInput.current?.focus();
	};
	if (!place) return null;
	return createPortal(
		<div ref={panel} data-testid="tags-panel" style={{ position: 'fixed', top: place.top, bottom: place.bottom, left: place.left, maxHeight: place.room }} className="z-50 flex w-96 overflow-y-auto flex-col gap-2 rounded-lg border border-line bg-panel p-3 shadow-lg">
			<p className="text-xs text-muted">{running ? 'Tags of this recording' : 'Tags of the next recordings. They stay until you remove them.'}</p>
			{running ? (
				Object.keys(running).length === 0 ? <p className="text-sm text-faint">None</p> : (
					<dl className="flex flex-col gap-1 text-sm">
						{Object.entries(running).map(([k, v]) => <div key={k} className="flex gap-2"><dt className="font-mono text-muted">{k}</dt><dd className="tabular-nums">{typeof v === 'string' ? v : JSON.stringify(v)}</dd></div>)}
					</dl>
				)
			) : (
				<>
					{Object.entries(tags).map(([k, v]) => {
						const s = suggestions.find((x) => x.key === k);
						return (
							<div key={k} data-testid={`tag-row-${k}`} className="flex items-center gap-1.5">
								<span className="w-36 truncate font-mono text-sm text-muted" title={k}>{k}</span>
								<Input data-testid={`tag-value-${k}`} aria-label={`Value of ${k}`} className="!h-8 min-w-0 flex-1" value={v} list={s && !s.numeric ? `${ids}-v-${k}` : undefined} onChange={(e) => setTags({ ...tags, [k]: e.target.value })} />
								{s && !s.numeric && <datalist id={`${ids}-v-${k}`}>{s.values.map((x) => <option key={x} value={x} />)}</datalist>}
								<IconButton icon="close" small label={`Remove ${k}`} data-testid={`tag-remove-${k}`} onClick={() => { const { [k]: _gone, ...rest } = tags; setTags(rest); }} />
							</div>
						);
					})}
					<form className="flex items-center gap-1.5" onSubmit={(e) => { e.preventDefault(); add(); }}>
						<Input ref={keyInput} data-testid="tag-key-input" aria-label="Tag" placeholder="tag" className="!h-8 w-36 font-mono" value={key} list={`${ids}-keys`} onChange={(e) => setKey(e.target.value)} />
						<datalist id={`${ids}-keys`}>{suggestions.filter((s) => !(s.key in tags)).map((s) => <option key={s.key} value={s.key} />)}</datalist>
						<Input data-testid="tag-value-input" aria-label="Value" placeholder={known?.numeric ? (known.unit ? `number in ${known.unit}` : 'number') : 'value'} className="!h-8 min-w-0 flex-1" value={value} list={known && !known.numeric ? `${ids}-new` : undefined} onChange={(e) => setValue(e.target.value)} />
						{known && !known.numeric && <datalist id={`${ids}-new`}>{known.values.map((x) => <option key={x} value={x} />)}</datalist>}
						<Button type="submit" data-testid="tag-add" disabled={!key.trim()} className="!h-8">Add</Button>
					</form>
					{Object.keys(tags).length > 0 && <button type="button" data-testid="tags-clear" className="self-start text-xs text-muted hover:text-ink" onClick={() => setTags({})}>Remove all</button>}
				</>
			)}
		</div>,
		document.body,
	);
}
