import { ButtonHTMLAttributes, forwardRef, RefObject, InputHTMLAttributes, ReactNode, SelectHTMLAttributes, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { formatSI, groupDigits, groupedCaret, parseSI, plainNumber, siField, stepDigit, THIN } from './format';

/** The building blocks of the interface: one look for buttons, fields, badges and dialogs. */

type Variant = 'primary' | 'default' | 'ghost' | 'danger';
const VARIANT: Record<Variant, string> = {
	primary: 'bg-brand text-white hover:bg-[#136a50] dark:bg-[#14694f] dark:hover:bg-[#1a8363]',
	default: 'bg-raised text-ink hover:bg-hover',
	ghost: 'text-muted hover:bg-raised hover:text-ink',
	danger: 'text-muted hover:bg-bad/10 hover:text-bad',
};
const BASE = 'inline-flex flex-none items-center justify-center gap-1.5 whitespace-nowrap rounded-md text-sm transition-colors disabled:pointer-events-none disabled:opacity-40';

export type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; icon?: IconName };

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button({ variant = 'default', icon, className = '', children, ...rest }, ref) {
	return (
		<button ref={ref} className={`${BASE} h-8 px-3 ${VARIANT[variant]} ${className}`} {...rest}>
			{icon && <Icon name={icon} />}
			{children}
		</button>
	);
});

export type MenuItem = { key: string; label: ReactNode; icon?: IconName; hint?: string; onSelect: () => void; testId?: string; disabled?: boolean; separatorBefore?: boolean; danger?: boolean;
	/** A row of its own instead of a button (a setting in the menu); the menu stays open when it is used. */
	custom?: ReactNode };

/** The open/close state of a menu under a button: where it goes (below the button, or above when there is no room), and when it closes
 *  (a click elsewhere or Escape; it follows its button when the page moves). Arrow keys move through the items. */
function useMenu() {
	const [open, setOpen] = useState(false);
	const [place, setPlace] = useState<{ right: number; top?: number; bottom?: number } | null>(null);
	const box = useRef<HTMLSpanElement>(null);
	const list = useRef<HTMLDivElement>(null);
	const reposition = () => {
		if (!box.current) return;
		const r = box.current.getBoundingClientRect();
		if (r.bottom < 0 || r.top > window.innerHeight) return setOpen(false); // the button has left the window
		const room = window.innerHeight - r.bottom;
		setPlace({ right: window.innerWidth - r.right, ...(room < 260 && r.top > room ? { bottom: window.innerHeight - r.top + 4 } : { top: r.bottom + 4 }) });
	};
	useLayoutEffect(() => {
		if (!open || !box.current) return setPlace(null);
		reposition();
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [open]);
	useEffect(() => {
		if (!open) return;
		const away = (e: Event) => { if (!(e.target instanceof Node) || (!list.current?.contains(e.target) && !box.current?.contains(e.target))) setOpen(false); };
		const key = (e: KeyboardEvent) => {
			if (e.key === 'Escape') {
				setOpen(false);
				box.current?.querySelector<HTMLElement>('[data-split-arrow]')?.focus();
			}
			if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
				const items = [...(list.current?.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled)') ?? [])];
				if (!items.length) return;
				e.preventDefault();
				const at = items.indexOf(document.activeElement as HTMLElement);
				items[(at + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length]!.focus();
			}
		};
		// the menu follows its button when the page moves (and when the browser scrolls it into view to be clicked)
		const follow = (e: Event) => { if (!(e.target instanceof Node && list.current?.contains(e.target))) reposition(); };
		document.addEventListener('pointerdown', away, true);
		document.addEventListener('keydown', key);
		window.addEventListener('resize', follow);
		window.addEventListener('scroll', follow, true);
		return () => {
			document.removeEventListener('pointerdown', away, true);
			document.removeEventListener('keydown', key);
			window.removeEventListener('resize', follow);
			window.removeEventListener('scroll', follow, true);
		};
	}, [open]);
	return { open, setOpen, place, box, list };
}

/** The list of a menu: a child of the page's body, so that no strip, pane or table clips it. */
function MenuList({ menu, state, testId }: { menu: MenuItem[]; state: ReturnType<typeof useMenu>; testId?: string }) {
	const { open, setOpen, place, list } = state;
	if (!open || !place) return null;
	return createPortal(
		<div ref={list} role="menu" data-testid={testId} style={{ position: 'fixed', right: place.right, top: place.top, bottom: place.bottom }} className="lo-ui z-50 max-h-[70vh] min-w-48 overflow-auto rounded-lg border border-line bg-panel p-1 shadow-lg">
			{menu.map((item) => (
				<div key={item.key}>
					{item.separatorBefore && <div className="my-1 border-t border-line" />}
					{item.custom ? <div className="px-2.5 py-1.5">{item.custom}</div> : <button
						type="button"
						role="menuitem"
						data-testid={item.testId}
						disabled={item.disabled}
						className={`flex w-full items-center gap-2.5 whitespace-nowrap rounded-md px-2.5 py-1.5 text-left text-sm hover:bg-raised focus:bg-raised focus:outline-none disabled:opacity-40 ${item.danger ? 'text-bad' : 'text-ink'}`}
						onClick={() => { setOpen(false); item.onSelect(); }}
					>
						{item.icon && <Icon name={item.icon} size={16} className={item.danger ? '' : 'text-muted'} />}
						<span className="flex-1">{item.label}</span>
						{item.hint && <span className="text-xs text-faint">{item.hint}</span>}
					</button>}
				</div>
			))}
		</div>,
		document.body,
	);
}

/** An icon button that opens a menu (for the actions that are rarely needed, so that a row does not carry a button for each). */
export function MenuButton({ icon = 'more', label, menu, testId, menuTestId }: { icon?: IconName; label: string; menu: MenuItem[]; testId?: string; menuTestId?: string }) {
	const state = useMenu();
	return (
		<span ref={state.box} className="inline-flex">
			<IconButton type="button" icon={icon} label={label} data-testid={testId} aria-haspopup="menu" aria-expanded={state.open} onClick={() => state.setOpen(!state.open)} />
			<MenuList menu={menu} state={state} testId={menuTestId} />
		</span>
	);
}

/** A button with an arrow beside it that opens a menu (the main action is one click, the others are one choice away). The menu is a child of the
 *  page's body, so that no strip or pane clips it, and it closes on a click elsewhere, on Escape and when the page moves. */
export function SplitButton({ children, icon, variant = 'default', onClick, disabled, title, testId, menu, menuLabel, menuTestId, className = '', size = 'sm', joinedLeft = false, iconOnly = false, badge, current }: {
	children?: ReactNode;
	/** Only the icon on the main button (a narrow one); its `title` is its name. */
	iconOnly?: boolean;
	/** Drawn over the corner of the arrow (a status dot). */
	badge?: ReactNode;
	/** The page this button leads to is the one shown. */
	current?: boolean;
	/** Height: 28 (sm), 32 (md, like the header's buttons) or 36 px (lg, a bar of its own). */
	size?: 'sm' | 'md' | 'lg';
	/** Square left corners: another button sits directly before it. */
	joinedLeft?: boolean;
	icon?: IconName;
	variant?: Variant;
	onClick: () => void;
	disabled?: boolean;
	title?: string;
	testId?: string;
	menu: MenuItem[];
	menuLabel: string;
	menuTestId?: string;
	className?: string;
}) {
	const menuState = useMenu();
	const { open, setOpen, box } = menuState;
	return (
		<span ref={box} className={`inline-flex ${className}`}>
			<Button variant={variant} icon={icon} data-testid={testId} disabled={disabled} title={title} aria-label={iconOnly ? title : undefined} aria-current={current ? 'page' : undefined} className={`${{ sm: '!h-7', md: '!h-8', lg: '!h-9' }[size]} ${iconOnly ? '!px-2' : '!px-3'} !rounded-r-none ${joinedLeft ? '!rounded-l-none' : ''} ${current ? '!bg-raised !text-ink' : ''}`} onClick={onClick}>{children}</Button>
			<button
				type="button"
				data-split-arrow
				data-testid={menuTestId}
				aria-label={menuLabel}
				title={menuLabel}
				aria-haspopup="menu"
				aria-expanded={open}
				className={`${BASE} relative ${{ sm: 'h-7 w-6', md: 'h-8 w-7', lg: 'h-9 w-8' }[size]} !rounded-l-none ${variant === 'ghost' ? '' : 'border-l border-black/15 dark:border-white/15'} ${VARIANT[variant]} ${current ? '!bg-raised !text-ink' : ''}`}
				onClick={() => setOpen(!open)}
			>
				<Icon name="chevron-down" size={14} />
				{badge}
			</button>
			<MenuList menu={menu} state={menuState} testId={menuTestId ? `${menuTestId}-list` : undefined} />
		</span>
	);
}

/** A button that is only an icon: `label` is its name (tooltip and for screen readers). */
export function IconButton({ icon, label, variant = 'ghost', small = false, className = '', ...rest }: Omit<ButtonProps, 'children'> & { icon: IconName; label: string; small?: boolean }) {
	return (
		<button aria-label={label} title={label} className={`${BASE} ${small ? 'size-6' : 'size-8'} ${VARIANT[variant]} ${className}`} {...rest}>
			<Icon name={icon} size={small ? 14 : 16} />
		</button>
	);
}

const FIELD = 'h-8 min-w-0 rounded-md border border-line bg-field px-2.5 text-sm text-ink placeholder:text-faint disabled:opacity-50';

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(function Input({ className = '', ...rest }, ref) {
	return <input ref={ref} className={`${FIELD} ${className}`} {...rest} />;
});

/** A select with our own arrow, so that it has the same height and look everywhere. */
export function Select({ className = '', children, ...rest }: SelectHTMLAttributes<HTMLSelectElement>) {
	return (
		<span className={`relative inline-flex min-w-0 ${className}`}>
			<select className={`${FIELD} w-full appearance-none bg-none pr-7`} {...rest}>
				{children}
			</select>
			<Icon name="chevron-down" size={14} className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 text-muted" />
		</span>
	);
}

/** A few choices of which one is active. An option may carry an `addon` (e.g. an arrow to its settings), joined to it and part of its highlight. */
export function Segmented<T extends string>({ value, options, onChange, label, disabled, testId, tall = false }: { value: T; options: { value: T; label: string; title?: string; testId?: string; addon?: ReactNode }[]; onChange: (value: T) => void; label: string; disabled?: boolean; testId?: string; /** 40 px instead of 32 (next to tall buttons) */ tall?: boolean }) {
	return (
		<span role="group" aria-label={label} data-testid={testId} className="inline-flex flex-none self-start rounded-md bg-raised p-0.5">
			{options.map((o) => {
				const active = value === o.value;
				const look = active ? 'bg-panel text-ink shadow-sm dark:bg-hover' : 'text-muted hover:text-ink';
				const button = (
					<button key={o.value} type="button" data-testid={o.testId} title={o.title} aria-pressed={active} disabled={disabled} onClick={() => onChange(o.value)}
						className={`${tall ? 'h-9 px-3' : 'h-7 px-2.5'} rounded text-sm transition-colors disabled:opacity-40 ${o.addon ? '' : look}`}>
						{o.label}
					</button>
				);
				return o.addon ? <span key={o.value} className={`inline-flex items-center rounded transition-colors ${look}`}>{button}{o.addon}</span> : button;
			})}
		</span>
	);
}

/** A label above a field, with an optional hint and error below. */
export function FormRow({ label, htmlFor, hint, error, children, testId, mono }: { label: ReactNode; htmlFor?: string; hint?: ReactNode; error?: ReactNode; children: ReactNode; testId?: string; mono?: boolean }) {
	return (
		<div className="flex min-w-0 flex-col gap-1" data-testid={testId}>
			<label className={`text-muted ${mono ? 'font-mono text-xs' : 'text-sm'}`} htmlFor={htmlFor}>{label}</label>
			{children}
			{hint && <span className="text-xs text-faint">{hint}</span>}
			{error && <span role="alert" className="text-xs text-bad">{error}</span>}
		</div>
	);
}

/** A switch (a track with a thumb) for a setting that is on or off; `id` lets a label elsewhere name it. */
export function Switch({ checked, onChange, id, label, disabled, testId }: { checked: boolean; onChange: (checked: boolean) => void; id?: string; label?: string; disabled?: boolean; testId?: string }) {
	return (
		<button id={id} type="button" role="switch" aria-checked={checked} aria-label={label} data-testid={testId} disabled={disabled} onClick={() => onChange(!checked)}
			className={`relative h-5 w-9 flex-none rounded-full transition-colors disabled:opacity-40 ${checked ? 'bg-accent' : 'bg-faint/40'}`}>
			<span className={`absolute left-0.5 top-0.5 size-4 rounded-full bg-white shadow-sm transition-transform ${checked ? 'translate-x-4' : ''}`} />
		</button>
	);
}

/** A checkbox (16 px): the box, or the box with its label. Places with their own layout around it (a hint under the label) put it in their own label. */
export function Checkbox({ checked, onChange, label, disabled, testId, id, className = '' }: { checked: boolean; onChange: (checked: boolean) => void; label?: ReactNode; disabled?: boolean; testId?: string; id?: string; className?: string }) {
	const box = <input id={id} type="checkbox" data-testid={testId} className={`size-4 flex-none ${className}`} checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />;
	if (label === undefined) return box;
	return <label className={`inline-flex items-center gap-2 text-sm ${disabled ? 'opacity-40' : 'cursor-pointer'}`}>{box}{label}</label>;
}

/** A slider (track in the colour of lines, filled with the accent up to the thumb), over a range (`min`, `max`, `step`) or over a list of `values` (steps, a
 * tick for each: the oscilloscope's range, the camera's frames). `onCommit` is called when it is let go (the browser's `change`: pointer up, a key), not at
 * every step: an action per step would flood the device, and a step may restart the hardware. It may return a promise: the value set stays shown until it
 * settles (the new state has arrived by then), so the old one does not flash back. `onChange` follows the thumb; while it moves, a new `value` does not move
 * it. `marks` get a longer tick and a caption (`markFormat`, else `format`) below; `showLabel` puts the label and the value (through `format`) above. */
export function Slider({ value, min = 0, max = 1, step = 'any', values, onCommit, onChange, label, format, showLabel, marks, markFormat = format, disabled, small, testId, title, className = 'w-full' }: {
	value: number; min?: number; max?: number; step?: number | 'any';
	/** the steps to choose from instead of a range; a value that is none of them shows as the nearest */
	values?: number[];
	onCommit: (value: number) => unknown; onChange?: (value: number) => void;
	/** for screen readers, and above the track with `showLabel` */ label: string;
	/** the value as text: above the track with `showLabel`, for screen readers, the captions of `marks` */ format?: (value: number) => string;
	showLabel?: boolean;
	/** values that get a longer tick and a caption under the track */ marks?: number[]; markFormat?: (value: number) => string;
	disabled?: boolean; /** a thinner track and thumb */ small?: boolean; testId?: string; title?: string; className?: string;
}) {
	// the track runs over the indices of `values`, or over the range itself
	const toValue = (pos: number) => (values ? values[Math.round(pos)]! : pos);
	const toPos = (v: number) => (values ? values.reduce((best, x, i) => (Math.abs(x - v) < Math.abs(values[best]! - v) ? i : best), 0) : v);
	const lo = values ? 0 : min;
	const hi = values ? values.length - 1 : max;
	const [moving, setMoving] = useState<number | null>(null);
	const input = useRef<HTMLInputElement>(null);
	const latest = useRef({ moving, commit: onCommit, value });
	latest.current = { moving, commit: onCommit, value };
	const release = useRef<() => void>(() => undefined);
	release.current = () => {
		if (moving === null) return;
		if (moving === value) return setMoving(null);
		void Promise.resolve(onCommit(moving)).finally(() => setMoving(null));
	};
	useEffect(() => {
		// the browser's change event (not React's onChange, which is every step): when the thumb is let go, or a key has moved it
		const el = input.current;
		const onRelease = () => release.current();
		el?.addEventListener('change', onRelease);
		// taken away (a panel closes) while it was moved: the value is sent, not lost
		return () => { el?.removeEventListener('change', onRelease); const l = latest.current; if (l.moving !== null && l.moving !== l.value) void l.commit(l.moving); };
	}, []);
	const shown = moving ?? value;
	const pos = toPos(shown);
	const at = (p: number) => (hi > lo ? Math.min(100, Math.max(0, ((p - lo) / (hi - lo)) * 100)) : 0);
	const track = (
		<input
			ref={input} type="range" aria-label={label} aria-valuetext={format?.(toValue(pos))} data-testid={testId} title={title} min={lo} max={hi} step={values ? 1 : step} value={pos} disabled={disabled}
			className={`lo-range ${small ? 'lo-range-small' : ''} ${values || marks || showLabel ? 'w-full' : className} disabled:cursor-default disabled:opacity-40`}
			style={{ '--fill': `${at(pos)}%` } as React.CSSProperties}
			onChange={(e) => { const next = toValue(Number(e.target.value)); setMoving(next); onChange?.(next); }}
		/>
	);
	if (!values && !marks && !showLabel) return track;
	// ticks and captions inset by half the thumb, so that they sit under its centre
	const inset = small ? 'mx-[7px]' : 'mx-[9px]';
	return (
		<label className={`flex flex-col gap-1 text-sm ${className}`}>
			{showLabel && (
				<span className="flex items-baseline justify-between gap-2">
					<span>{label}</span>
					<span className="tabular-nums text-ink" data-testid={testId && `${testId}-value`}>{format ? format(toValue(pos)) : toValue(pos)}</span>
				</span>
			)}
			{track}
			{(values || marks) && (
				<span className={`relative ${inset} h-1.5`} aria-hidden>
					{(values ?? marks ?? []).map((v, i) => (
						<span key={i} className={`absolute top-0 w-px -translate-x-1/2 ${!values || marks?.includes(v) ? 'h-1.5 bg-muted' : 'h-1 bg-line'}`} style={{ left: `${at(values ? i : v)}%` }} />
					))}
				</span>
			)}
			{marks && marks.length > 0 && (
				<span className={`relative ${inset} h-4 text-xs text-faint`} aria-hidden>
					{marks.filter((m) => !values || values.includes(m)).map((m) => (
						<span key={m} className="absolute top-0 -translate-x-1/2 whitespace-nowrap tabular-nums" style={{ left: `${at(values ? values.indexOf(m) : m)}%` }}>
							{markFormat ? markFormat(m) : m}
						</span>
					))}
				</span>
			)}
		</label>
	);
}

export type Tone = 'good' | 'warn' | 'bad' | 'busy' | 'muted' | 'off';
const TONE_TEXT: Record<Tone, string> = { good: 'text-good', warn: 'text-warn', bad: 'text-bad', busy: 'text-busy', muted: 'text-muted', off: 'text-faint' };

/** A state as a dot and a word in its colour: good (running, ok), warn, bad (error), accent (busy), muted, off. `small`: the size of the device status. */
export function StatusDot({ tone, label, pulse, small, testId, title, hidden }: { tone: Tone; label?: ReactNode; pulse?: boolean; small?: boolean; testId?: string; title?: string; hidden?: boolean }) {
	return (
		<span hidden={hidden} title={title} data-tone={tone} className={`inline-flex items-center ${small ? 'gap-1.5 text-xs' : 'gap-1.5 text-sm'} ${hidden ? 'hidden' : ''} ${TONE_TEXT[tone]}`}>
			<span className={`${small ? 'size-1.5' : 'size-2'} flex-none rounded-full bg-current ${pulse ? 'animate-pulse' : ''}`} />
			{label !== undefined && <span data-testid={testId}>{label}</span>}
		</span>
	);
}

const STATUS_TONE: Record<string, Tone> = { running: 'busy', paused: 'warn', aborting: 'warn', finished: 'good', failed: 'bad', aborted: 'warn', crashed: 'bad', ready: 'good', waiting: 'muted', preparing: 'busy', starting: 'warn', reconnecting: 'warn', offline: 'warn', degraded: 'warn', error: 'bad', stopped: 'off' };

/** The status of a device or a run: a dot and the word. */
export function StatusBadge({ status, testId, title, hidden }: { status: string; testId?: string; title?: string; hidden?: boolean }) {
	return <StatusDot small tone={STATUS_TONE[status] ?? 'off'} label={status} testId={testId} title={title} hidden={hidden} />;
}

const SUPERSCRIPTS = '⁰¹²³⁴⁵⁶⁷⁸⁹';
/** A reading as `formatReading` writes it ("1.73 × 10⁻⁸"), with each power of ten's exponent set as real superscript: the font's superscript
 *  digits are too small to read. */
export function Reading({ text }: { text: string }) {
	return (
		<>
			{text.split(/(10[⁻⁰¹²³⁴⁵⁶⁷⁸⁹]+)/).map((part, i) =>
				i % 2 ? (
					<span key={i}>
						10<sup className="ml-px align-[0.32em] text-[0.72em] leading-none">{[...part.slice(2)].map((c) => (c === '⁻' ? '\u2212' : String(SUPERSCRIPTS.indexOf(c)))).join('')}</sup>
					</span>
				) : (
					part
				),
			)}
		</>
	);
}

export function ErrorText({ children, testId }: { children: ReactNode; testId?: string }) {
	// in a dialog it is often below what was just clicked (the end of a long form): brought into sight when it appears or changes; not in
	// the page itself (a widget's error must not scroll the dashboard)
	const ref = useRef<HTMLParagraphElement>(null);
	const shown = useRef<string | null>(null);
	useEffect(() => {
		const text = ref.current?.textContent ?? '';
		if (text === shown.current) return; // only a new message, not every render
		shown.current = text;
		if (ref.current?.closest('dialog')) ref.current.scrollIntoView({ block: 'nearest' });
	});
	return <p ref={ref} role="alert" data-testid={testId} className="whitespace-pre-wrap break-words rounded-md bg-bad/10 px-3 py-2 text-sm text-bad">{children}</p>;
}

/** A modal dialog with a title and a close button; `onClose` is called however it is closed. */
export function Dialog({ title, testId, onClose, children, width = 'max-w-xl', top = false }: { title: ReactNode; testId: string; onClose: () => void; children: (close: () => void) => ReactNode; width?: string; /** near the top of the window instead of centred: a dialog whose content changes in steps then grows downwards and its title stays where it is */ top?: boolean }) {
	const ref = useRef<HTMLDialogElement>(null);
	useEffect(() => {
		const dialog = ref.current;
		dialog?.showModal();
		// The browser puts the focus on the first thing that can be used, which is the button that closes the dialog; a person starts at the first
		// field (and what is in it is selected, so that typing replaces it). A dialog without fields keeps the browser's choice.
		const first = dialog?.querySelector<HTMLElement>('[data-autofocus], input:not([type=hidden]):not([type=radio]):not([type=checkbox]):not([type=button]):not([disabled]), textarea:not([disabled]), select:not([disabled])');
		first?.focus();
		if (first instanceof HTMLInputElement && first.value && ['text', 'search', 'url', 'email', 'number', ''].includes(first.type)) first.select();
	}, []);
	const close = () => ref.current?.close();
	return (
		<dialog ref={ref} data-testid={testId} onClose={onClose} className={`${top ? 'mx-auto mb-auto mt-[7vh] max-h-[86vh]' : 'm-auto max-h-[90vh]'} w-[calc(100%-2rem)] ${width} overflow-hidden rounded-xl border border-line bg-panel p-0 shadow-2xl backdrop:bg-black/50 open:flex open:flex-col`}>
			<header className="flex flex-none items-center gap-2 border-b border-line py-2 pl-5 pr-2">
				<h2 className="min-w-0 flex-1 truncate text-base font-semibold">{title}</h2>
				<IconButton icon="close" label="Close dialog" type="button" onClick={close} />
			</header>
			{children(close)}
		</dialog>
	);
}

export const DialogBody = ({ children }: { children: ReactNode }) => <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-5 py-4">{children}</div>;
export const DialogFooter = ({ children }: { children: ReactNode }) => <footer className="flex flex-none items-center justify-end gap-2 border-t border-line px-5 py-3">{children}</footer>;

// --- icons: 16x16 outlines, drawn with the colour of the text ------------------------------------------------------------
const ICONS = {
	close: 'M4 4l8 8M12 4l-8 8',
	plus: 'M8 3v10M3 8h10',
	minus: 'M3 8h10',
	check: 'M3 8.5l3.5 3.5L13 5',
	'chevron-down': 'M4 6l4 4 4-4',
	'chevron-right': 'M6 4l4 4-4 4',
	'chevron-left': 'M10 4l-4 4 4 4',
	'chevron-up': 'M4 10l4-4 4 4',
	lock: 'M4.5 7.5h7v6h-7zM6 7.5V5.5a2 2 0 0 1 4 0v2',
	unlock: 'M4.5 7.5h7v6h-7zM6 7.5V5.5a2 2 0 0 1 3.9-.6',
	stop: 'M5 5h6v6H5z',
	gamepad: 'M5 5.5h6a3 3 0 0 1 3 3v.5a2.5 2.5 0 0 1-4.5 1.5L9 10H7l-.5.5A2.5 2.5 0 0 1 2 9v-.5a3 3 0 0 1 3-3zM5 7v2.5M3.75 8.25h2.5M10.5 8h.01M12 9h.01',
	settings: 'M2 4.5h6M12 4.5h2M2 11.5h2M8 11.5h6M10 2.8a1.7 1.7 0 1 0 0 3.4 1.7 1.7 0 0 0 0-3.4zM6 9.8a1.7 1.7 0 1 0 0 3.4 1.7 1.7 0 0 0 0-3.4z',
	edit: 'M3 13l.6-3L10.5 3l2.5 2.5L6 12.4 3 13z',
	copy: 'M6 6h7v7H6zM10 6V3H3v7h3',
	trash: 'M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.6 8.5h5.8l.6-8.5M7 7v3.5M9 7v3.5',
	grip: 'M6 4h.01M10 4h.01M6 8h.01M10 8h.01M6 12h.01M10 12h.01',
	restart: 'M13 8a5 5 0 1 1-1.5-3.5M13 2.5V5h-2.5',
	folder: 'M2 4.5h4l1.5 1.5H14V12.5H2z',
	code: 'M5.5 5L2.5 8l3 3M10.5 5l3 3-3 3',
	search: 'M7 2.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9zM10.5 10.5L14 14',
	camera: 'M2 5h3l1-1.5h4L11 5h3v8H2zM8 6.7a2.2 2.2 0 1 0 0 4.4 2.2 2.2 0 0 0 0-4.4z',
	logout: 'M6.5 3H3v10h3.5M7 8h7M11.5 5.5L14 8l-2.5 2.5',
	expand: 'M9.5 3H13v3.5M6.5 13H3V9.5M13 3L9 7M3 13l4-4',
	warning: 'M8 2.5L14.5 13.5h-13zM8 6.5v3.5M8 11.8h.01',
	timer: 'M8 14a5 5 0 1 0 0-10 5 5 0 0 0 0 10zM8 6.6V9l1.6 1.1M6.5 2h3',
	layers: 'M8 2.5l6 3-6 3-6-3zM2 8.5l6 3 6-3M2 11l6 3 6-3',
	more: 'M3.5 8h.01M8 8h.01M12.5 8h.01',
	pin: 'M5.5 2.5h5M6.5 2.5v4L4 9.5h8L9.5 6.5v-4M8 9.5V14',
	hash: 'M6.5 2.5L5 13.5M11 2.5L9.5 13.5M3 6h10.5M2.5 10h10.5',
	sidebar: 'M2.5 3.5h11v9h-11zM6.5 3.5v9',
	globe: 'M8 1.8a6.2 6.2 0 1 0 0 12.4 6.2 6.2 0 0 0 0-12.4zM1.8 8h12.4M8 1.8c-2 1.7-2.8 3.8-2.8 6.2S6 12.5 8 14.2c2-1.7 2.8-3.8 2.8-6.2S10 3.5 8 1.8z',
	// what asks for administrator rights (Windows' UAC shield: quartered)
	shield: 'M8 1.8l5 1.9v4.1c0 3.1-2.1 5.4-5 6.4-2.9-1-5-3.3-5-6.4V3.7zM8 1.8v12.4M3 7.8h10',
	// kinds of instruments (the device dialog)
	scope: 'M2 3.5h12v9H2zM3.5 9.5l2-3 2 4 2-5 2 4h1.5',
	wave: 'M1.5 8c1-4 2.25-4 3.25 0s2.25 4 3.25 0 2.25-4 3.25 0 2.25 4 3.25 0',
	lens: 'M1.5 8h3.5M11 8h3.5M8 2.5c1.6 1.6 1.6 9.4 0 11-1.6-1.6-1.6-9.4 0-11z',
	move: 'M8 2v12M2 8h12M6.5 3.5L8 2l1.5 1.5M6.5 12.5L8 14l1.5-1.5M3.5 6.5L2 8l1.5 1.5M12.5 6.5L14 8l-1.5 1.5',
	gauge: 'M2.5 11.5a5.5 5.5 0 1 1 11 0M8 11.5l2.5-3.5M2.5 13.5h11',
	thermometer: 'M7 2.5h2v7.2a2.5 2.5 0 1 1-2 0zM8 7v4.5',
	meter: 'M3.5 2.5h9v11h-9zM5.5 4.5h5v3h-5zM6 10.5h.01M10 10.5h.01M8 12h.01',
	bolt: 'M9 1.5L4 9h4l-1 5.5L12 7H8z',
	chip: 'M4.5 4.5h7v7h-7zM6.5 2v2.5M9.5 2v2.5M6.5 11.5V14M9.5 11.5V14M2 6.5h2.5M2 9.5h2.5M11.5 6.5H14M11.5 9.5H14',
	flask: 'M6.5 2.5h3M7 2.5v4L3.6 12.3a1.1 1.1 0 0 0 1 1.7h6.8a1.1 1.1 0 0 0 1-1.7L9 6.5v-4M5 10.5h6',
} as const;
const FILLED = { play: 'M4.5 3v10l8-5z', stop: 'M4 4h8v8H4z', record: 'M8 3.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9z' } as const;
export type IconName = keyof typeof ICONS | keyof typeof FILLED;

export function Icon({ name, size = 16, className = '' }: { name: IconName; size?: number; className?: string }) {
	const filled = name in FILLED;
	return (
		<svg aria-hidden="true" width={size} height={size} viewBox="0 0 16 16" className={`flex-none ${className}`} fill={filled ? 'currentColor' : 'none'} stroke={filled ? 'none' : 'currentColor'} strokeWidth={name === 'grip' || name === 'more' ? 2.2 : 1.4} strokeLinecap="round" strokeLinejoin="round">
			<path d={filled ? FILLED[name as keyof typeof FILLED] : ICONS[name as keyof typeof ICONS]} />
		</svg>
	);
}

/** How long things take to appear and go (also in the style sheet: `--lo-reveal`). A person who asked their system for less motion gets none. */
export const REVEAL_MS = 200;

/** Shows its content by growing it sideways from nothing, and takes it away by shrinking it again, then removes it. The content keeps its own width
 *  (nothing is squeezed while it moves): the width that is moved is measured, and given up (auto) when it has arrived, so that the content can go on
 *  changing size by itself. */
export function Reveal({ show, children, className = '' }: { show: boolean; children: ReactNode; className?: string }) {
	const [mounted, setMounted] = useState(show);
	const [width, setWidth] = useState<number | 'auto'>(show ? 'auto' : 0);
	const inner = useRef<HTMLDivElement>(null);
	const first = useRef(true);
	useEffect(() => {
		if (first.current) { first.current = false; return; }
		// whoever asked their system for less motion gets none: it is there, or gone, at once
		if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
			setMounted(show);
			setWidth(show ? 'auto' : 0);
			return;
		}
		const timers: number[] = [];
		const frames: number[] = [];
		const later = (fn: () => void, ms: number) => timers.push(window.setTimeout(fn, ms));
		// two frames: what it moves from has to be drawn once
		const soon = (fn: () => void) => frames.push(requestAnimationFrame(() => frames.push(requestAnimationFrame(fn))));
		const natural = () => inner.current?.offsetWidth ?? 0;
		if (show) {
			setMounted(true);
			setWidth((w) => (w === 'auto' ? 'auto' : 0));
			soon(() => {
				setWidth(natural());
				later(() => setWidth('auto'), REVEAL_MS + 30);
			});
		} else {
			setWidth(natural()); // from "auto" to a number: something to move from
			soon(() => {
				setWidth(0);
				later(() => setMounted(false), REVEAL_MS + 30);
			});
		}
		return () => { timers.forEach(clearTimeout); frames.forEach(cancelAnimationFrame); };
	}, [show]);
	if (!mounted) return null;
	return (
		<div
			data-reveal={width === 0 ? 'closed' : width === 'auto' ? 'settled' : 'moving'}
			style={{ width: width === 'auto' ? undefined : width }}
			className={`flex overflow-hidden transition-[width,opacity] duration-200 ease-out motion-reduce:transition-none ${width === 0 ? 'opacity-0' : 'opacity-100'} ${className}`}
		>
			<div ref={inner} className="flex w-max">{children}</div>
		</div>
	);
}

/** The small card every compact widget sits in: a label, the content in one row below. A problem outlines it and is its tooltip. */
export function Tile({ label, testId, children, problem }: { label: string; testId?: string; children: ReactNode; problem?: string | null }) {
	return (
		<div data-testid={testId} title={problem ?? undefined} className={`flex h-full flex-col justify-center gap-0.5 rounded-lg border bg-panel px-3 ${problem ? 'border-warn' : 'border-line'}`}>
			<div className="flex items-center gap-1 text-xs leading-4 text-muted">
				<span className="truncate">{label}</span>
				{problem && <Icon name="warning" size={12} className="text-warn" />}
			</div>
			<div className="flex min-h-7 items-center">{children}</div>
		</div>
	);
}

/**
 * A number the user can type: shows the device's value until the user starts editing, applies on Enter or when leaving the field. Arrow up and down change
 * the digit left of the caret (as an instrument's knob; `stepDigit`) and apply at once; the field keeps that text until it is left. Digits are shown in
 * groups of three with thin spaces (`groupDigits`), which the caret skips; a comma typed is a decimal point (`plainNumber`). With `unit` the field picks the SI
 * prefix from the value (`siField`: "1.500" and "MHz") and reads what is typed in it ("2.4") or with a prefix of its own ("2.4 GHz", "2400 k"); the prefix
 * stays while the text is edited, so the digits never change their meaning under the caret. With `offset` it shows and takes the value relative to it
 * (Δ before the field, the absolute value in its tooltip): what is typed is sent plus the offset.
 */
export function Field({ value: absolute, format, parse, onCommit: send, onClear, testId, id, placeholder, label, suffix, unit, offset = 0, className = 'w-24 rounded-md' }: {
	value: number | null | undefined;
	format?: (v: number) => string;
	parse?: (text: string) => number;
	onCommit: (v: number) => void;
	testId?: string;
	label: string;
	suffix?: string;
	/** a unit with an SI prefix chosen from the value; instead of `format`, `parse` and `suffix` */
	unit?: string;
	/** the field shows and takes the value minus this (a detuning from a reference frequency); `onCommit` gets the absolute value */
	offset?: number;
	/** the field was emptied and left (a setting back to its default); without it an empty field goes back to the value, it never sends 0 */
	onClear?: () => void;
	/** shown while there is no value (instead of "—") */
	placeholder?: string;
	id?: string;
	className?: string;
}) {
	// everything below works with the relative value; only what is sent and the tooltip are absolute
	const value = typeof absolute === 'number' ? absolute - offset : absolute;
	const onCommit = (v: number) => send(v + offset);
	const absoluteText = (v: number) => (unit !== undefined ? formatSI(v, unit, 10) : String(v));
	const [draft, setDraft] = useState<string | null>(null);
	const held = useRef<string | null>(null); // the prefix while the text is edited
	const prefix = draft !== null && held.current !== null ? held.current : unit !== undefined && typeof value === 'number' ? siField(value).prefix : '';
	const edit = (text: string) => {
		if (held.current === null) held.current = prefix;
		setDraft(text);
	};
	const show = format ?? (unit !== undefined ? (v: number) => siField(v).text : (v: number) => String(v));
	// a text without a letter is in the prefix shown
	const read = parse ?? (unit !== undefined ? (text: string) => parseSI(/[a-zµμ]/i.test(text) ? text : `${text} ${prefix}${unit}`, unit) : Number);
	const shown = draft ?? (typeof value === 'number' ? groupDigits(show(value)) : placeholder !== undefined ? '' : '—');
	// a unit typed into the field replaces the one shown after it
	const after = unit !== undefined ? (draft !== null && /[a-zµμ]/i.test(draft) ? undefined : `${prefix}${unit}`) : suffix;
	const input = useRef<HTMLInputElement>(null);
	const caret = useRef<number | null>(null); // where the caret goes after an arrow key changed the text
	const sent = useRef<number | null>(null); // what the arrow keys sent: not sent again when the field is left
	useLayoutEffect(() => {
		if (caret.current === null || !input.current) return;
		input.current.setSelectionRange(caret.current, caret.current);
		caret.current = null;
	});
	const cancelled = useRef(false); // Escape: the blur that follows sends nothing (its handler still sees the text)
	const commit = () => {
		if (cancelled.current) {
			cancelled.current = false;
			sent.current = null;
			return;
		}
		if (draft === null) return;
		const text = plainNumber(draft).text;
		setDraft(null);
		held.current = null;
		if (text.trim() === '') {
			sent.current = null;
			onClear?.();
			return;
		}
		const parsed = read(text);
		if (Number.isFinite(parsed) && parsed !== value && parsed !== sent.current) onCommit(parsed);
		sent.current = null;
	};
	const stepAt = (el: HTMLInputElement, direction: 1 | -1) => {
		// with a selection (all of it, after the field was entered) the end counts: the last digit
		const at = el.selectionStart !== el.selectionEnd ? el.selectionEnd : el.selectionStart;
		const plain = plainNumber(el.value, at ?? el.value.length);
		const next = stepDigit(plain.text, plain.caret, direction);
		const parsed = next ? read(next.text) : NaN;
		if (!next || !Number.isFinite(parsed)) return;
		const grouped = groupDigits(next.text);
		caret.current = groupedCaret(grouped, next.caret);
		edit(grouped);
		sent.current = parsed;
		onCommit(parsed);
	};
	// the caret passes a thin space together with the digit beyond it, so a group's gap is never a place of its own (Shift: the selection grows the same way)
	const moveOverGaps = (e: React.KeyboardEvent<HTMLInputElement>) => {
		const el = e.currentTarget;
		const v = el.value;
		const back = el.selectionDirection === 'backward';
		const end = (back ? el.selectionStart : el.selectionEnd) ?? 0;
		const other = (back ? el.selectionEnd : el.selectionStart) ?? 0;
		if (!e.shiftKey && end !== other) return; // the browser collapses a selection to its edge
		const left = e.key === 'ArrowLeft';
		let at = end;
		if (left ? at === 0 : at === v.length) return;
		at += left ? -1 : 1;
		if ((left ? v[at] : v[at - 1]) === THIN) at += left ? -1 : 1;
		e.preventDefault();
		at = Math.max(0, Math.min(v.length, at));
		if (!e.shiftKey) el.setSelectionRange(at, at);
		else el.setSelectionRange(Math.min(at, other), Math.max(at, other), at < other ? 'backward' : 'forward');
	};
	// Backspace or Delete next to a gap removes the digit beyond it (the gap alone would come back with the next grouping)
	const deleteOverGaps = (e: React.KeyboardEvent<HTMLInputElement>) => {
		const el = e.currentTarget;
		if (el.selectionStart !== el.selectionEnd || el.selectionStart === null) return;
		const at = el.selectionStart;
		if (e.key === 'Backspace' && el.value[at - 1] === THIN) el.setSelectionRange(at - 1, at - 1);
		if (e.key === 'Delete' && el.value[at] === THIN) el.setSelectionRange(at + 1, at + 1);
	};
	return (
		// the tooltip on the whole field (also over Δ and the unit); Δ, the number and the unit on one baseline (the number is a size larger)
		<span className={`inline-flex h-7 items-center border border-line bg-field px-2 focus-within:border-accent ${className}`}
			title={offset !== 0 ? `Relative to ${absoluteText(offset)}${typeof absolute === 'number' ? `: ${absoluteText(absolute)}` : ''}` : undefined}>
			<span className="flex min-w-0 flex-1 items-baseline">
				{offset !== 0 && <span className="flex-none pr-1 text-xs text-faint" aria-hidden="true">Δ</span>}
				<input
					id={id}
					placeholder={placeholder}
					data-testid={testId}
					aria-label={offset !== 0 ? `${label}, relative to ${absoluteText(offset)}` : label}
					className="h-auto w-full min-w-0 rounded-none border-0 bg-transparent p-0 text-right text-sm tabular-nums outline-none"
					ref={input}
					value={shown}
					onChange={(e) => {
						edit(e.target.value);
						sent.current = null;
					}}
					onFocus={(e) => e.target.select()}
					onBlur={commit}
					onKeyDown={(e) => {
						// in a form (a settings dialog) Enter applies the value and lets the form submit, which it would not once the field has lost the focus
					if (e.key === 'Enter') {
						if (e.currentTarget.form) commit();
						else e.currentTarget.blur();
					}
						const plainKey = !e.altKey && !e.ctrlKey && !e.metaKey;
						if ((e.key === 'ArrowUp' || e.key === 'ArrowDown') && plainKey) {
							e.preventDefault();
							stepAt(e.currentTarget, e.key === 'ArrowUp' ? 1 : -1);
						}
						if ((e.key === 'ArrowLeft' || e.key === 'ArrowRight') && plainKey) moveOverGaps(e);
						if (e.key === 'Backspace' || e.key === 'Delete') deleteOverGaps(e);
						if (e.key === 'Escape') {
							setDraft(null);
							held.current = null;
							cancelled.current = true;
							e.currentTarget.blur();
						}
					}}
				/>
				{after && <span className="flex-none pl-1 text-xs text-faint">{after}</span>}
			</span>
		</span>
	);
}

/** Closes a floating panel on a click elsewhere (not on the button that opened it, which toggles it itself) and on Escape. */
export function useCloseOnOutside(panel: RefObject<HTMLElement | null>, opener: string, onClose: () => void) {
	const close = useRef(onClose);
	close.current = onClose;
	useEffect(() => {
		const away = (e: PointerEvent) => { if (e.target instanceof Element && !panel.current?.contains(e.target) && !e.target.closest(opener)) close.current(); };
		const key = (e: KeyboardEvent) => { if (e.key === 'Escape') close.current(); };
		document.addEventListener('pointerdown', away, true);
		document.addEventListener('keydown', key);
		return () => { document.removeEventListener('pointerdown', away, true); document.removeEventListener('keydown', key); };
	}, [panel, opener]);
}

