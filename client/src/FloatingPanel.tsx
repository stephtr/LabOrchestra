import { type ReactNode, type RefObject, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { IconButton } from './ui';

/** The panel that is clicked last is in front. */
let front = 50;

type Place = { left: number; top: number };
type Size = { width: number; height: number };
const MIN: Size = { width: 260, height: 160 };

/** A panel that floats over the page, next to what opened it (`anchor`, a rectangle, or `anchorEl`), and that can be moved by its title. It is a child of the page's body, not of
 *  the widget that opened it: there it is not in the way of the strip, the panes and their drag handlers (a widget of the strip can be dragged while editing,
 *  and a panel with fields in a draggable box does not get the mouse), and not clipped or moved by what the page puts around its content.
 *
 *  `position` and `size` (when `resizable`) are where it was left the last time; `onMoved` and `onResized` tell the owner so that it can keep them. The panel that is
 *  clicked last is in front of the others. */
export function FloatingPanel({ anchor, anchorEl, testId, label, width = 416, position, onMoved, resizable = false, size, defaultSize, onResized, fitContent = false, children }: {
	anchor?: DOMRect;
	anchorEl?: RefObject<HTMLElement | null>;
	testId: string;
	label: string;
	/** px, when not `resizable` */
	width?: number;
	position?: Place | null;
	onMoved?: (place: Place) => void;
	/** Its four corners can be dragged to change the size (not while `fitContent`); the lower right one shows a grip. */
	resizable?: boolean;
	size?: Size | null;
	defaultSize?: Size;
	onResized?: (size: Size) => void;
	/** The height is that of the content (a folded panel). */
	fitContent?: boolean;
	children: (startMove: (e: React.PointerEvent) => void) => ReactNode;
}) {
	const box = useRef<HTMLDivElement>(null);
	const [at, setAt] = useState<Place | null>(null);
	const [z, setZ] = useState(() => ++front);
	// the size dragged to here (the owner keeps it through onResized), else the one it was left at
	const [own, setOwn] = useState<Size | null>(null);
	const wanted = resizable ? (own ?? size ?? defaultSize ?? null) : null;
	const keep = (left: number, top: number) => {
		const el = box.current!;
		return { left: Math.min(Math.max(8, left), Math.max(8, innerWidth - el.offsetWidth - 8)), top: Math.min(Math.max(8, top), Math.max(8, innerHeight - el.offsetHeight - 8)) };
	};
	// where it was left, else first above what opened it (below it if there is no room above), level with it
	useLayoutEffect(() => {
		const el = box.current!;
		if (position) return setAt(keep(position.left, position.top));
		const rect = anchor ?? anchorEl?.current?.getBoundingClientRect();
		if (!rect) return setAt(keep(innerWidth / 2 - el.offsetWidth / 2, innerHeight / 3));
		setAt(keep(rect.left, rect.top - el.offsetHeight - 8 >= 8 ? rect.top - el.offsetHeight - 8 : rect.bottom + 8));
	}, []); // eslint-disable-line react-hooks/exhaustive-deps
	useEffect(() => {
		const again = () => setAt((a) => (a ? keep(a.left, a.top) : a));
		window.addEventListener('resize', again);
		return () => window.removeEventListener('resize', again);
	}, []); // eslint-disable-line react-hooks/exhaustive-deps
	const startMove = (e: React.PointerEvent) => {
		if (e.button !== 0 || (e.target as HTMLElement).closest('button, input, select, a')) return;
		const from = { x: e.clientX, y: e.clientY, ...(at ?? { left: 0, top: 0 }) };
		e.currentTarget.setPointerCapture(e.pointerId);
		let last = at;
		const move = (m: PointerEvent) => setAt((last = keep(from.left + m.clientX - from.x, from.top + m.clientY - from.y)));
		const end = () => {
			window.removeEventListener('pointermove', move);
			window.removeEventListener('pointerup', end);
			window.removeEventListener('pointercancel', end);
			if (last) onMoved?.(last);
		};
		window.addEventListener('pointermove', move);
		window.addEventListener('pointerup', end);
		window.addEventListener('pointercancel', end);
	};
	// a corner: the opposite one stays where it is, so a top or left corner also moves the panel
	const startResize = (e: React.PointerEvent, cx: -1 | 1, cy: -1 | 1) => {
		if (e.button !== 0 || !at) return;
		e.preventDefault();
		e.stopPropagation();
		const el = box.current!;
		const from = { x: e.clientX, y: e.clientY, left: at.left, top: at.top, width: el.offsetWidth, height: el.offsetHeight };
		const right = from.left + from.width, bottom = from.top + from.height;
		e.currentTarget.setPointerCapture(e.pointerId);
		let last = { place: at, size: { width: from.width, height: from.height } };
		const move = (m: PointerEvent) => {
			const dx = m.clientX - from.x, dy = m.clientY - from.y;
			const left = cx < 0 ? Math.min(Math.max(8, from.left + dx), right - MIN.width) : from.left;
			const top = cy < 0 ? Math.min(Math.max(8, from.top + dy), bottom - MIN.height) : from.top;
			const width = cx < 0 ? right - left : Math.min(Math.max(MIN.width, from.width + dx), innerWidth - 8 - left);
			const height = cy < 0 ? bottom - top : Math.min(Math.max(MIN.height, from.height + dy), innerHeight - 8 - top);
			last = { place: { left, top }, size: { width: Math.round(width), height: Math.round(height) } };
			setAt(last.place);
			setOwn(last.size);
		};
		const end = () => {
			window.removeEventListener('pointermove', move);
			window.removeEventListener('pointerup', end);
			window.removeEventListener('pointercancel', end);
			onResized?.(last.size);
			if (cx < 0 || cy < 0) onMoved?.(last.place);
		};
		window.addEventListener('pointermove', move);
		window.addEventListener('pointerup', end);
		window.addEventListener('pointercancel', end);
	};
	const corners = resizable && !fitContent;
	return createPortal(
		<div
			ref={box}
			data-testid={testId}
			role="dialog"
			aria-label={label}
			onPointerDownCapture={() => setZ(++front)}
			style={{
				...(at ? { left: at.left, top: at.top } : { left: 0, top: 0, visibility: 'hidden' as const }),
				zIndex: z,
				...(wanted && !fitContent ? { width: wanted.width, height: wanted.height } : wanted ? { width: wanted.width } : resizable ? {} : { width }),
				...(corners ? { minWidth: MIN.width, minHeight: MIN.height } : {}),
				...(resizable ? { maxWidth: 'calc(100vw - 1rem)', maxHeight: 'calc(100vh - 1rem)' } : {}),
			}}
			className={`lo-ui fixed flex max-w-[calc(100vw-1rem)] flex-col rounded-xl border border-line bg-panel shadow-[0_12px_40px_-4px_rgb(0_0_0/0.35),0_2px_8px_rgb(0_0_0/0.25)]`}
		>
			{/* the content is clipped to the rounded corners here, not by the panel, so the corner handles may reach past its edge */}
			<div className={`flex min-h-0 flex-1 flex-col rounded-[inherit] ${resizable ? 'overflow-hidden' : ''}`}>{children(startMove)}</div>
			{corners && (
				<>
					<div aria-hidden="true" onPointerDown={(e) => startResize(e, -1, -1)} className="absolute -left-1 -top-1 z-10 size-4 cursor-nwse-resize touch-none" />
					<div aria-hidden="true" onPointerDown={(e) => startResize(e, 1, -1)} className="absolute -right-1 -top-1 z-10 size-4 cursor-nesw-resize touch-none" />
					<div aria-hidden="true" onPointerDown={(e) => startResize(e, -1, 1)} className="absolute -bottom-1 -left-1 z-10 size-4 cursor-nesw-resize touch-none" />
					<div aria-hidden="true" data-testid={`${testId}-resize`} onPointerDown={(e) => startResize(e, 1, 1)}
						className="absolute -bottom-1 -right-1 z-10 flex size-5 cursor-nwse-resize touch-none items-end justify-end p-[7px] text-faint hover:text-muted">
						<svg width="8" height="8" viewBox="0 0 8 8" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round"><path d="M7 1L1 7M7 4.5L4.5 7" /></svg>
					</div>
				</>
			)}
		</div>,
		document.body,
	);
}

/** What a flyout keeps in this browser (not in the view: screens differ): where it was left, how big it is, whether it is folded or pinned, and whether it was open. */
export type FlyoutSaved = Partial<Place & Size> & { collapsed?: boolean; pinned?: boolean; open?: boolean };

export function useFlyoutSaved(key: string): [FlyoutSaved, (patch: FlyoutSaved) => void] {
	const storage = `laborchestra.flyout.${key}`;
	const [saved, setSaved] = useState<FlyoutSaved>(() => {
		try { return JSON.parse(localStorage.getItem(storage) ?? '{}') as FlyoutSaved; } catch { return {}; }
	});
	const patch = (next: FlyoutSaved) =>
		setSaved((s) => {
			const merged = { ...s, ...next };
			try { localStorage.setItem(storage, JSON.stringify(merged)); } catch { /* storage full or off: it is only a convenience */ }
			return merged;
		});
	return [saved, patch];
}

/** What `useFlyout` gives: whether the window is open, how to open and close it, and the ref of the element that opens it. Pass it to `Flyout`. */
export type FlyoutHandle = {
	open: boolean;
	toggle: () => void;
	show: (open: boolean) => void;
	/** Put it on the element that opens the window (`ref={flyout.opener}`): the window appears next to it, and a click on it is not a click outside. */
	opener: (el: HTMLElement | null) => void;
	/** @internal */
	_: { key: string; saved: FlyoutSaved; patch: (patch: FlyoutSaved) => void; openerEl: RefObject<HTMLElement | null> };
};

/**
 * A window of a widget (`key`: the widget instance's id). Kept per browser (not in the view: screens differ): where it was left, its size, whether it is folded or pinned;
 * a pinned window that was open comes back with the page. Where it was put is forgotten when it is closed: opened again it appears next to what opened it.
 */
export function useFlyout(key: string): FlyoutHandle {
	const [saved, patch] = useFlyoutSaved(key);
	const [open, setOpen] = useState(saved.pinned === true && saved.open === true);
	const openerEl = useRef<HTMLElement | null>(null);
	const show = (next: boolean) => {
		setOpen(next);
		patch(next ? { open: true } : { open: false, left: undefined, top: undefined });
	};
	return { open, show, toggle: () => show(!open), opener: (el) => { openerEl.current = el; }, _: { key, saved, patch, openerEl } };
}

/**
 * A window for a widget's content: movable by its title, folded to the title bar, resized by its corner (unless `resizable` is false), and pinned. Not pinned, it is a
 * pop-up: a click outside it or Escape closes it. Pinned, it stays until it is closed with its own button. Render it only while `flyout.open`, so that what is in it
 * (a stream) costs nothing while it is closed. It is a child of the page's body, not of the widget: not clipped by the dashboard and not in the way of its dragging.
 */
export function Flyout({ flyout, title, icon, extra, testId, resizable = true, foldable = true, width = 416, defaultSize = { width: 480, height: 380 }, children }: {
	flyout: FlyoutHandle;
	title: string;
	/** shown before the title */
	icon?: ReactNode;
	/** shown after the title in the title bar (a status) */
	extra?: ReactNode;
	/** false: the window has the height of its content and the width `width`, and no resize grip */
	resizable?: boolean;
	/** false: no fold button (a small panel of settings, where folding gains nothing) */
	foldable?: boolean;
	/** px, for a window that is not resizable */
	width?: number;
	/** px, the first size of a resizable window */
	defaultSize?: Size;
	testId?: string;
	children: ReactNode;
}) {
	const { saved, patch, openerEl, key } = flyout._;
	const id = testId ?? `flyout-${key}`;
	const onClose = () => flyout.show(false);
	const panel = useRef<HTMLDivElement | null>(null);
	const pinned = saved.pinned === true;
	const collapsed = foldable && saved.collapsed === true;
	const close = useRef(onClose);
	close.current = onClose;
	useEffect(() => {
		if (pinned) return;
		const outside = (e: PointerEvent) => {
			const target = e.target as Node;
			// the resize grip belongs to the outer element of the panel, so the whole panel counts as inside
			if (panel.current?.contains(target) || (target as Element).closest?.(`[data-testid="${id}"]`) || openerEl.current?.contains(target)) return;
			close.current();
		};
		const escape = (e: KeyboardEvent) => e.key === 'Escape' && close.current();
		document.addEventListener('pointerdown', outside, true);
		window.addEventListener('keydown', escape);
		return () => {
			document.removeEventListener('pointerdown', outside, true);
			window.removeEventListener('keydown', escape);
		};
	}, [pinned, openerEl, id]);
	const position = saved.left !== undefined && saved.top !== undefined ? { left: saved.left, top: saved.top } : null;
	const size = saved.width !== undefined && saved.height !== undefined ? { width: saved.width, height: saved.height } : null;
	return (
		<FloatingPanel
			anchorEl={openerEl}
			testId={id}
			label={title}
			position={position}
			onMoved={(place) => patch(place)}
			resizable={resizable}
			width={resizable ? undefined : width}
			size={size}
			defaultSize={defaultSize}
			onResized={(next) => patch(next)}
			fitContent={collapsed}
		>
			{(startMove) => (
				<div ref={panel} className="flex min-h-0 flex-1 flex-col">
					<div
						onPointerDown={startMove}
						onDoubleClick={(e) => foldable && !(e.target as HTMLElement).closest('button') && patch({ collapsed: !collapsed })}
						title={foldable ? 'Drag to move, double click to fold' : 'Drag to move'}
						className="flex flex-none cursor-move touch-none select-none items-center gap-2 border-b border-line py-2 pl-4 pr-2"
					>
						{icon && <span className="flex flex-none text-muted">{icon}</span>}
						<h2 className="truncate font-semibold">{title}</h2>
						<span className="min-w-0 flex-1 truncate text-sm">{extra}</span>
						{foldable && <IconButton small icon={collapsed ? 'chevron-right' : 'chevron-down'} label={collapsed ? 'Unfold' : 'Fold to the title'} data-testid={`${id}-fold`} onClick={() => patch({ collapsed: !collapsed })} />}
						<IconButton small icon="pin" label={pinned ? 'Unpin (closes when you click elsewhere)' : 'Pin (stays open)'} aria-pressed={pinned} variant={pinned ? 'default' : 'ghost'} data-testid={`${id}-pin`} onClick={() => patch({ pinned: !pinned })} />
						<IconButton small icon="close" label="Close" data-testid={`${id}-close`} onClick={onClose} />
					</div>
					{!collapsed && <div className="relative min-h-0 flex-1">{children}</div>}
				</div>
			)}
		</FloatingPanel>
	);
}
