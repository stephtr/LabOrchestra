import { createContext, ReactNode, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Group, Panel, Separator, useGroupRef } from 'react-resizable-panels';
import {
	addMain,
	allWidgets,
	addToArea,
	areas,
	findWidget,
	fixArea,
	defaultView,
	emptyView,
	equal,
	mains,
	newId,
	Node,
	parseView,
	placeAtEdge,
	placeInMain,
	placeInArea,
	placeInDock,
	reorderIds,
	removeWidget,
	setProps,
	Side,
	setSizes,
	swapMains,
	View,
	widget,
	WidgetInstance,
} from './layout';
import { CustomForm } from './generic';
import { Header } from './Header';
import { Button, Dialog, DialogBody, DialogFooter, FormRow, Icon, IconButton, Input, Reveal, Select } from './ui';
import { api } from './api';
import { NewWidgetDialog } from './NewWidgetDialog';
import { WidgetSettingsDialog } from './WidgetSettingsDialog';
import { DockContext, OwnPropsContext } from './dock';
import { navigate, navigateSliding, usePath, href } from './router';
import { useProcedures } from './presets';
import { DeviceInfo, deleteView, getStore, isService, saveView, useDeviceInfo, useStoreFields, useStoreSelect } from './store';
import { DeviceCard } from './DeviceCard';
import { RecordingControls } from './compact';
import { OscilloscopeWidget } from './OscilloscopeWidget';
import { COMPACT_HEIGHT, isUp, runtimeWidgetsReady, useWidgetDefs, widgetDef, WidgetDef } from './widgets';

const AUTO_ID = 'dashboard';

/** Editing ends by itself after this long without any activity in the page (so that a forgotten edit mode does not stay open on a lab screen).
 *  A client can change it: localStorage "laborchestra.editIdleMs" (the e2e test does). */
const EDIT_IDLE_MS = 3 * 60 * 1000;
function editIdleMs(): number {
	try {
		const set = Number(localStorage.getItem('laborchestra.editIdleMs'));
		return set > 0 ? set : EDIT_IDLE_MS;
	} catch {
		return EDIT_IDLE_MS;
	}
}
const NO_DEVICE: DeviceInfo = { status: 'ready', error: null, schema: null, state: null, revision: 0 };

type DropTarget = { pane: string; side: Side | 'swap' } | { area: string; index: number } | { dock: string; index: number } | { edge: Side } | null;
/** The id of the stand-in for a widget that is being set up in the picker: drawn where it will be, never saved. */
const SETUP_ID = 'widget-being-set-up';
type Chosen = { type: string; device: string; /** Where it was dropped (without: at the end). */ place?: Place };
type Place = (view: View, w: WidgetInstance) => View;
type Ctx = {
	editing: boolean;
	/** The widget being dragged: one of the view, or a new one from the picker (without a device: it is asked for after the drop). */
	dragging: WidgetInstance | null;
	setDragging: (w: WidgetInstance | null) => void;
	drop: DropTarget;
	setDrop: (drop: DropTarget) => void;
	apply: (change: (view: View) => View) => void;
	/** Puts the dragged widget into the view; `place` says where. */
	dropped: (place: Place) => void;
	view: View;
	/** Opens the settings dialog of a widget instance. */
	configure: (instance: WidgetInstance) => void;
};
const DashboardContext = createContext<Ctx>(null as never);

/** Where a widget will be while it is being set up in the picker. (Not scrolled into view: that moves containers that hide their overflow, and
 *  with them the whole page. The picker says where it goes.) */
function SetupPlaceholder({ title }: { title: string }) {
	return (
		<div data-testid="setup-placeholder" className="flex h-full min-h-10 items-center justify-center rounded-lg border border-dashed border-accent bg-accent/5 p-2 text-center text-xs text-accent">
			{title}: set it up in the panel on the right
		</div>
	);
}

/** Shows a widget; a missing device or an unknown kind gives a placeholder instead of an error. */
function WidgetView({ instance }: { instance: WidgetInstance }) {
	useWidgetDefs(); // a widget of the workspace may be built or changed
	const def = widgetDef(instance.type);
	const info = useDeviceInfo(instance.device); // only this device: a widget renders again when its own device changes
	if (instance.id === SETUP_ID) return <SetupPlaceholder title={def?.title ?? instance.type} />;
	if (def?.needsDevice === false) return <def.component id={instance.id} device="" info={NO_DEVICE} props={instance.props ?? {}} />;
	let problem: string | null = null;
	if (!def) problem = /^(ws|pkg):/.test(instance.type) && !runtimeWidgetsReady() ? 'Loading the widgets…' : `Unknown widget "${instance.type}".`;
	else if (!instance.device) problem = 'This widget needs a device.';
	else if (!info) problem = `Device "${instance.device}" does not exist (any more).`;
	else if (!def.accepts(info)) problem = `"${instance.device}" cannot be shown by the ${def.title} widget.`;
	if (problem || !def || !info || !instance.device)
		return (
			<div data-testid={`placeholder-${instance.id}`} className="flex h-full items-center justify-center rounded-lg border border-dashed border-line p-2 text-center text-xs text-muted">
				{problem}
			</div>
		);
	const Component = def.component;
	// the device takes no actions (offline, starting, reconnecting, in error, stopped): its last values are shown dimmed and cannot be used, with
	// the status and the reason (the wrapper is always there, so that the widget is not rebuilt when this changes)
	const offline = !isUp(info.status) && !def.showsOffline;
	return (
		<div className="relative h-full w-full" data-testid={offline ? `offline-${instance.id}` : undefined}>
			<div className={`h-full w-full ${offline ? 'pointer-events-none opacity-40' : ''}`} aria-hidden={offline || undefined}>
				<Component id={instance.id} device={instance.device} info={info} props={instance.props ?? {}} />
			</div>
			{offline && (
				<div className="absolute inset-0 flex items-center justify-center p-1 text-center" title={info.error ? `${info.status}: ${info.error}` : info.status}>
					<span className={`rounded bg-panel/90 px-2 py-0.5 text-xs font-medium shadow-sm ${info.status === 'error' ? 'text-bad' : 'text-warn'}`}>{info.status}</span>
				</div>
			)}
		</div>
	);
}

/** Where a widget dropped on item `i` lands: before it on its first half, after it on its second (`vertical`: halves are top and bottom). */
function halfIndex(e: React.DragEvent, i: number, vertical: boolean): number {
	const box = e.currentTarget.getBoundingClientRect();
	return (vertical ? e.clientY > box.top + box.height / 2 : e.clientX > box.left + box.width / 2) ? i + 1 : i;
}

/** Whether a widget has anything to set (a widget without settings has no settings button). */
const hasSettings = (w: WidgetInstance) => (widgetDef(w.type)?.props?.length ?? 0) > 0 || !!widgetDef(w.type)?.settings;

/** A compact widget (S or M) rather than one that fills a pane: beside a pane or at an edge it gets an area of its own. */
const isCompact = (w: WidgetInstance) => (widgetDef(w.type)?.size ?? 'main') !== 'main';

/** The picture that follows the pointer while a large widget is dragged: its name on a small card (the layer that is dragged is not drawn itself).
 *  The browser takes the picture at once; the card is removed again right after. */
function dragCard(text: string): Element {
	const card = document.createElement('div');
	card.textContent = text;
	card.style.cssText = 'position:fixed;left:-1000px;top:-1000px;padding:8px 14px;border-radius:10px;white-space:nowrap;font:600 13px system-ui,sans-serif;background:var(--color-panel);color:var(--color-ink);border:1px solid var(--color-line);box-shadow:0 6px 18px rgb(0 0 0 / 0.25)';
	document.body.appendChild(card);
	setTimeout(() => card.remove(), 0);
	return card;
}

function dragProps(w: () => WidgetInstance, ctx: Ctx, image?: (from: HTMLElement) => Element | null) {
	return ctx.editing && w().id !== SETUP_ID
		? {
				draggable: true,
				onDragStart: (e: React.DragEvent<HTMLElement>) => {
					const dragged = w();
					e.dataTransfer.setData('application/x-laborchestra-widget', dragged.id);
					e.dataTransfer.effectAllowed = 'copyMove';
					const picture = image?.(e.currentTarget);
					if (picture) e.dataTransfer.setDragImage(picture, 20, 20);
					// not in this very call: a browser that sees the page change while it starts the drag may end it again at once
					setTimeout(() => ctx.setDragging(dragged), 0);
				},
				onDragEnd: () => {
					ctx.setDragging(null);
					ctx.setDrop(null);
				},
			}
		: {};
}

function sideAt(e: React.DragEvent, element: HTMLElement, canSwap: boolean): Side | 'swap' {
	const box = element.getBoundingClientRect();
	const x = (e.clientX - box.left) / box.width;
	const y = (e.clientY - box.top) / box.height;
	const edge = 0.25;
	const toEdge = Math.min(x, 1 - x, y, 1 - y);
	if (canSwap && toEdge > edge) return 'swap';
	if (toEdge === x) return 'left';
	if (toEdge === 1 - x) return 'right';
	return toEdge === y ? 'top' : 'bottom';
}

function Pane({ instance }: { instance: WidgetInstance }) {
	const ctx = useContext(DashboardContext);
	const isMain = mains(ctx.view.root).some((m) => m.widget.id === ctx.dragging?.id); // two panes can be swapped
	return (
		<div data-testid={`pane-${instance.id}`} className={`group/pane relative flex h-full flex-col ${ctx.dragging?.id === instance.id ? 'opacity-50' : ''}`}>
			<div className="min-h-0 flex-1 overflow-auto">
				<WidgetView instance={instance} />
			</div>
			{!ctx.editing && instance.id !== SETUP_ID && hasSettings(instance) && (
				// outside edit mode a large widget with settings shows its button while the pointer is over it; one without has none
				<span className="absolute right-1 top-1 z-30 flex rounded-md bg-panel/90 opacity-0 shadow-sm transition-opacity has-[:focus-visible]:opacity-100 group-hover/pane:opacity-100">
					<IconButton small icon="settings" label="Widget settings" data-testid={`settings-${instance.id}`} onClick={() => ctx.configure(instance)} />
				</span>
			)}
			{ctx.editing && instance.id !== SETUP_ID && (
				<>
					{/* While editing the widget is not used, it is moved: a transparent layer over it makes the whole widget the handle (what is in it, such
					    as the dock of small widgets, lies above this layer). Its name is the tooltip. */}
					<div
						{...dragProps(() => instance, ctx, () => dragCard(`${widgetDef(instance.type)?.title ?? instance.type}${instance.device ? ` · ${instance.device}` : ''}`))}
						// dropped on itself: a place where it may be dropped (else the browser takes its time to "return" the drag, and everything waits for it)
						onDragOver={(e) => {
							if (ctx.dragging?.id !== instance.id) return;
							e.preventDefault();
							if (ctx.drop) ctx.setDrop(null);
						}}
						onDrop={(e) => {
							if (ctx.dragging?.id !== instance.id) return;
							e.preventDefault();
							ctx.setDragging(null);
							ctx.setDrop(null);
						}}
						data-testid={`handle-${instance.id}`}
						title={`${widgetDef(instance.type)?.title ?? instance.type}${instance.device ? ` · ${instance.device}` : ''}: drag to move`}
						className="absolute inset-0 z-10 cursor-grab select-none active:cursor-grabbing"
					/>
					<span className="absolute right-1 top-1 z-30 flex rounded-md bg-panel/90 opacity-0 shadow-sm transition-opacity focus-within:opacity-100 group-hover/pane:opacity-100">
						{hasSettings(instance) && <IconButton small icon="settings" label="Widget settings" data-testid={`settings-${instance.id}`} onClick={() => ctx.configure(instance)} />}
						<IconButton small icon="close" variant="danger" label="Remove widget" onClick={() => ctx.apply((v) => removeWidget(v, instance.id))} />
					</span>
				</>
			)}
			{ctx.editing && ctx.dragging && ctx.dragging.id !== instance.id && instance.id !== SETUP_ID && (
				<div
					className="absolute inset-0 z-20"
					data-dropzone
					data-testid={`drop-${instance.id}`}
					onDragOver={(e) => {
						e.preventDefault();
						const side = sideAt(e, e.currentTarget, isMain);
						if (!(ctx.drop && 'pane' in ctx.drop && ctx.drop.pane === instance.id && ctx.drop.side === side)) ctx.setDrop({ pane: instance.id, side });
					}}
					onDrop={(e) => {
						e.preventDefault();
						const side = sideAt(e, e.currentTarget, isMain);
						ctx.dropped((v, w) => (side === 'swap' ? swapMains(v, w.id, instance.id) : placeInMain(v, w, { id: instance.id, side }, isCompact(w))));
					}}
				>
				</div>
			)}
		</div>
	);
}

const RAIL: Record<Side, string> = {
	left: 'left-0 top-0 h-full w-5',
	right: 'right-0 top-0 h-full w-5',
	top: 'left-0 top-0 h-5 w-full',
	bottom: 'bottom-0 left-0 h-5 w-full',
};

/** While a widget is dragged, the four edges of the whole layout (a thin strip, above areas and panes) take drops: the widget then goes along that entire side (next to everything),
 *  not just next to the pane under the pointer. */
function EdgeRails() {
	const ctx = useContext(DashboardContext);
	const over = ctx.drop && 'edge' in ctx.drop ? ctx.drop.edge : null;
	return (
		<>
			{(['left', 'right', 'top', 'bottom'] as const).map((side) => (
				<div
					key={side}
					data-dropzone
					data-testid={`edge-${side}`}
					title={`Along the whole ${side} side`}
					className={`absolute z-50 ${RAIL[side]} ${over === side ? 'bg-accent/40' : 'bg-accent/10'}`}
					onDragOver={(e) => {
						e.preventDefault();
						if (over !== side) ctx.setDrop({ edge: side });
					}}
					onDrop={(e) => {
						e.preventDefault();
						ctx.dropped((v, w) => placeAtEdge(v, w, side, isCompact(w)));
					}}
				/>
			))}
		</>
	);
}

type Shape = { x: number; y: number; w: number; h: number; look: 'box' | 'line' };

/** Where the widget that is dragged would go, as a rectangle in the coordinates of `container`: a part of a pane, the side of the whole layout, or
 *  a line between two small widgets. Read from the page, so that it is wherever the layout has put things. */
function locate(container: HTMLElement, drop: NonNullable<DropTarget>): Shape | null {
	const origin = container.getBoundingClientRect();
	const rect = (e: Element) => {
		const r = e.getBoundingClientRect();
		return { x: r.left - origin.left, y: r.top - origin.top, w: r.width, h: r.height };
	};
	const part = (r: { x: number; y: number; w: number; h: number }, side: Side | 'swap') =>
		({
			left: { ...r, w: r.w / 2 }, right: { ...r, x: r.x + r.w / 2, w: r.w / 2 },
			top: { ...r, h: r.h / 2 }, bottom: { ...r, y: r.y + r.h / 2, h: r.h / 2 }, swap: r,
		})[side];
	const LINE = 3;
	/** Whether a mark lies within the part of its container that can be seen. */
	const seen = (outer: { x: number; y: number; w: number; h: number }, mark: { x: number; y: number; w: number; h: number }) =>
		mark.x >= outer.x - LINE && mark.x + mark.w <= outer.x + outer.w + LINE && mark.y >= outer.y - LINE && mark.y + mark.h <= outer.y + outer.h + LINE;
	if ('pane' in drop) {
		const zone = container.querySelector(`[data-testid="drop-${CSS.escape(drop.pane)}"]`);
		return zone ? { ...part(rect(zone), drop.side), look: 'box' } : null;
	}
	if ('edge' in drop) return { ...part({ x: 0, y: 0, w: origin.width, h: origin.height }, drop.edge), look: 'box' };
	if ('area' in drop) {
		const area = container.querySelector(`[data-area="${CSS.escape(drop.area)}"]`);
		if (!area) return null;
		const items = [...area.querySelectorAll('[data-area-item]')];
		if (items.length === 0) return { ...rect(area), look: 'box' };
		const at = rect(items[Math.min(drop.index, items.length - 1)]!); // the end: after the last one
		const line: Shape = { x: (drop.index < items.length ? at.x : at.x + at.w) - LINE / 2 - 1, y: at.y, w: LINE, h: at.h, look: 'line' };
		return seen(rect(area), line) ? line : { ...rect(area), look: 'box' }; // out of sight (a strip scrolls): the whole strip
	}
	const dock = container.querySelector(`[data-testid="dock-${CSS.escape(drop.dock)}"]`);
	if (!dock) return null;
	const items = [...dock.children].filter((c) => (c as HTMLElement).dataset.testid?.startsWith('dock-item-'));
	if (items.length === 0) return { ...rect(dock), look: 'box' };
	const at = rect(items[Math.min(drop.index, items.length - 1)]!);
	const line: Shape = { x: at.x, y: (drop.index < items.length ? at.y : at.y + at.h) - LINE / 2 - 1, w: at.w, h: LINE, look: 'line' };
	return seen(rect(dock), line) ? line : { ...rect(dock), look: 'box' };
}

/** The green mark of the place where a dragged widget would land. There is one, and it moves from place to place (a pane's half, a line between two
 *  tiles, a side of the whole view) instead of one mark going out and another coming in. */
function DropIndicator({ root }: { root: React.RefObject<HTMLElement | null> }) {
	const ctx = useContext(DashboardContext);
	const [shape, setShape] = useState<Shape | null>(null);
	const [visible, setVisible] = useState(false);
	const [jump, setJump] = useState(false); // after it has been away for a while it appears where it is, it does not fly in from where it was last
	const was = useRef(false);
	const away = useRef(0); // since when it is not shown (a fast pointer leaves every zone for a moment: that is not "away")
	useLayoutEffect(() => {
		const found = root.current && ctx.drop ? locate(root.current, ctx.drop) : null;
		if (found && !was.current && performance.now() - away.current > 250) {
			setJump(true);
			requestAnimationFrame(() => requestAnimationFrame(() => setJump(false)));
		}
		if (!found && was.current) away.current = performance.now();
		was.current = !!found;
		if (found) setShape(found);
		setVisible(!!found);
	}, [ctx.drop, ctx.view, root]);
	if (!shape || !ctx.dragging) return null; // gone with the drag, not after a fade
	return (
		<div
			aria-hidden="true"
			data-testid="drop-indicator"
			data-look={shape.look}
			data-visible={visible}
			className={`pointer-events-none absolute z-[60] motion-reduce:transition-none ${jump ? '' : 'transition-[left,top,width,height,opacity,background-color,box-shadow] duration-150 ease-out'} ${visible ? 'opacity-100' : 'opacity-0'} ${shape.look === 'box' ? 'rounded-lg bg-accent/20 ring-2 ring-inset ring-accent' : 'rounded bg-accent'}`}
			style={{ left: shape.x, top: shape.y, width: shape.w, height: shape.h }}
		/>
	);
}

/** A movable boundary between two panels; `disabled`: nothing to move (an area beside it whose size is fixed by its widgets), so just a line. */
function Gutter({ direction, disabled }: { direction: 'row' | 'column'; disabled?: boolean }) {
	if (disabled) return <Separator disabled className={`flex-none bg-line ${direction === 'row' ? 'w-px' : 'h-px'}`} />;
	return (
		<Separator className={`group relative flex-none bg-line transition-colors hover:bg-accent data-[separator=active]:bg-accent ${direction === 'row' ? 'w-1 cursor-col-resize' : 'h-1 cursor-row-resize'}`}>
			<span className={`absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 rounded-full bg-faint group-hover:bg-white ${direction === 'row' ? 'h-8 w-0.5' : 'h-0.5 w-8'}`} />
		</Separator>
	);
}

function layoutOf(node: Extract<Node, { kind: 'split' }>): Record<string, number> {
	return Object.fromEntries(node.children.map((c, i) => [c.id, node.sizes[i] ?? 100 / node.children.length]));
}

/** What an area needs, measured from its widgets (pixels): its content height at the current width, one row (the tallest widget), the widest
 *  single widget, and all widgets in one row. A split keeps the area between these, so it is never cut below a widget nor larger than its content. */
type Extent = { height: number; minHeight: number; minWidth: number; maxWidth: number };
const AREA_PAD = 12; // p-1.5 on both sides
const AREA_GAP = 6; // gap-1.5

/** How a widget with a width sits in an area: laid out from its smallest width (0.85 of it) and grown to fill its row, so rows are always full
 *  (a lone widget in the last row takes the whole row rather than leaving a gap). */
function stretch(width: number) {
	const least = Math.ceil(width * 0.85);
	return { flex: `1 1 ${least}px`, minWidth: least };
}

function SplitView({ node }: { node: Extract<Node, { kind: 'split' }> }) {
	const ctx = useContext(DashboardContext);
	const group = useGroupRef();
	const wrapper = useRef<HTMLDivElement>(null);
	const reported = useRef<string>('');
	/** The layout that was set to fit the areas to their content (not by the user), to tell the two apart when the group reports a change. */
	const expected = useRef<Record<string, number> | null>(null);
	const [extent, setExtent] = useState<Record<string, Extent>>({});
	const [height, setHeight] = useState(0);
	/** Whether a person is moving a gutter (pointer or keys). The group also reports layouts it settles on by itself (limits that changed while
	 *  a widget was dragged over an area); those must not be stored as sizes, or the next fitting starts from them and the panes jump. */
	const byUser = useRef(false);
	useEffect(() => {
		let timer: ReturnType<typeof setTimeout> | undefined;
		const release = () => {
			clearTimeout(timer);
			timer = setTimeout(() => (byUser.current = false), 400);
		};
		window.addEventListener('pointerup', release, true);
		window.addEventListener('keyup', release, true);
		return () => {
			clearTimeout(timer);
			window.removeEventListener('pointerup', release, true);
			window.removeEventListener('keyup', release, true);
		};
	}, []);
	const gutterTouched = (e: React.SyntheticEvent) => {
		if ((e.target as HTMLElement).closest?.('[role="separator"]')) byUser.current = true;
	};
	// areas of a column fit their content (until the user drags their size): their share is what their content needs
	const fitIds = node.dir === 'column' ? node.children.filter((c) => c.kind === 'area' && !c.fixed).map((c) => c.id) : [];
	const fitKey = fitIds.map((id) => `${id}:${extent[id]?.height ?? '?'}`).join();
	useEffect(() => {
		const element = wrapper.current;
		if (!element || fitIds.length === 0) return;
		const observer = new ResizeObserver(() => setHeight(element.clientHeight));
		observer.observe(element);
		setHeight(element.clientHeight);
		return () => observer.disconnect();
	}, [fitIds.length > 0]); // eslint-disable-line react-hooks/exhaustive-deps
	useEffect(() => {
		if (fitIds.length === 0) {
			expected.current = null;
			return;
		}
		if (height <= 0 || fitIds.some((id) => extent[id] === undefined)) return;
		const share: Record<string, number> = {};
		for (const id of fitIds) share[id] = Math.min(60, Math.max(1, ((extent[id]!.height + 1) / height) * 100));
		const left = 100 - Object.values(share).reduce((a, b) => a + b, 0);
		const others = node.children.filter((c) => !fitIds.includes(c.id));
		const weight = others.reduce((sum, c) => sum + (node.sizes[node.children.indexOf(c)] ?? 1), 0) || 1;
		for (const c of others) share[c.id] = (left * (node.sizes[node.children.indexOf(c)] ?? 1)) / weight;
		expected.current = share;
		// one frame later: the panels get their new limits (an area that grew may now be larger) in the render that follows this one, and a layout
		// set before that is cut to the old limits (the area stayed one row high with its new widget in a second, hidden row)
		const frame = requestAnimationFrame(() => {
			try {
				group.current?.setLayout(share);
			} catch {
				/* not mounted yet */
			}
		});
		return () => cancelAnimationFrame(frame);
	}, [fitKey, height, node.children.map((c) => c.id).join()]); // eslint-disable-line react-hooks/exhaustive-deps
	// a resize by another client (or a file edit) reaches this one without remounting the widgets
	const wanted = JSON.stringify(node.sizes.map((s) => Math.round(s * 10)));
	useEffect(() => {
		if (reported.current === wanted || fitIds.length > 0) return;
		try {
			group.current?.setLayout(layoutOf(node));
		} catch {
			/* not mounted yet */
		}
	}, [wanted]); // eslint-disable-line react-hooks/exhaustive-deps
	return (
		<div ref={wrapper} className="h-full" onPointerDownCapture={gutterTouched} onKeyDownCapture={gutterTouched}>
			<Group
				key={node.children.map((c) => c.id).join()}
				id={node.id}
				groupRef={group}
				orientation={node.dir === 'row' ? 'horizontal' : 'vertical'}
				defaultLayout={layoutOf(node)}
				onLayoutChanged={(layout) => {
					if (!byUser.current) return;
					const sizes = node.children.map((c) => layout[c.id] ?? 0);
					const target = expected.current;
					if (target && node.children.every((c) => Math.abs((layout[c.id] ?? 0) - (target[c.id] ?? 0)) < 0.6)) return; // our own fitting, not the user
					reported.current = JSON.stringify(sizes.map((s) => Math.round(s * 10)));
					// the user dragged: an area that was fitted keeps the size it has now
					const moved = target ? fitIds.filter((id) => Math.abs((layout[id] ?? 0) - (target[id] ?? 0)) >= 0.6) : [];
					if (moved.length > 0 || sizes.some((s, i) => Math.abs(s - (node.sizes[i] ?? 0)) > 0.05))
						ctx.apply((v) => setSizes(moved.reduce((view, id) => fixArea(view, id), v), node.id, sizes));
				}}
			>
				{node.children.flatMap((child, i) => [
					...(i > 0 ? [<Gutter key={`g${child.id}`} direction={node.dir} disabled={locked(node.children[i - 1]!, node.dir, extent) || locked(child, node.dir, extent)} />] : []),
					<Panel key={child.id} id={child.id} {...panelLimits(child, node.dir, extent[child.id])}>
						<NodeView node={child} onMeasure={(id, e) => setExtent((all) => (JSON.stringify(all[id]) === JSON.stringify(e) ? all : { ...all, [id]: e }))} />
					</Panel>,
				])}
			</Group>
		</div>
	);
}

/** Limits of a panel in pixels (numbers) or percent (strings): a pane at least 8 %; an area between one row and its content (in a column),
 *  or between its widest widget and all widgets side by side (in a row). */
function panelLimits(child: Node, dir: 'row' | 'column', e: Extent | undefined): { minSize: number | string; maxSize?: number } {
	if (child.kind !== 'area') return { minSize: '8' };
	if (!e) return { minSize: '4' };
	return dir === 'column' ? { minSize: e.minHeight, maxSize: Math.max(e.minHeight, e.height) } : { minSize: e.minWidth, maxSize: Math.max(e.minWidth, e.maxWidth) };
}

/** An area whose limits leave (almost) no room: its size is what its widgets need, there is nothing to drag. */
function locked(child: Node, dir: 'row' | 'column', extent: Record<string, Extent>): boolean {
	const e = extent[child.id];
	if (child.kind !== 'area' || !e) return false;
	return dir === 'column' ? e.height - e.minHeight < 4 : e.maxWidth - e.minWidth < 4;
}

/** The small widgets inside a pane (the lower left of an oscilloscope): only widgets of size S are accepted. Stacked, as wide as the column. */
function Dock({ paneWidgetId }: { paneWidgetId: string }) {
	const ctx = useContext(DashboardContext);
	const pane = mains(ctx.view.root).find((m) => m.widget.id === paneWidgetId);
	const widgets = pane?.dock ?? [];
	const fits = !!ctx.dragging && widgetDef(ctx.dragging.type)?.size === 'S';
	const dropAt = ctx.drop && 'dock' in ctx.drop && ctx.drop.dock === paneWidgetId ? ctx.drop.index : null;
	if (!pane || (widgets.length === 0 && !ctx.editing)) return null;
	// `item`: the index of the widget under the pointer, whose half decides (so the end of the list can be reached when the widgets fill the dock); without: the end
	const accept = (item?: number) => ({
		onDragOver: (e: React.DragEvent) => {
			if (!fits) return;
			e.preventDefault();
			e.stopPropagation();
			const index = item === undefined ? widgets.length : halfIndex(e, item, true);
			if (dropAt !== index) ctx.setDrop({ dock: paneWidgetId, index });
		},
		onDrop: (e: React.DragEvent) => {
			if (!fits) return;
			e.preventDefault();
			e.stopPropagation();
			const index = item === undefined ? widgets.length : halfIndex(e, item, true);
			ctx.dropped((v, w) => placeInDock(v, w, paneWidgetId, index));
		},
	});
	return (
		<div
			data-testid={`dock-${paneWidgetId}`}
			data-dropzone
			className={`relative z-40 mt-auto flex min-h-12 flex-none flex-col gap-1 rounded-lg ${ctx.editing ? 'border border-dashed border-line' : ''}`}
			{...(ctx.editing ? accept() : {})}
		>
			{widgets.length === 0 && <span className="m-auto px-1 text-center text-xs text-faint">Small widgets can go here.</span>}
			{widgets.map((w, i) => (
				<div
					key={w.id}
					data-testid={`dock-item-${w.id}`}
					data-dropzone
					style={{ height: COMPACT_HEIGHT.S }}
					className={`group relative w-full flex-none ${ctx.editing ? 'cursor-grab active:cursor-grabbing' : ''}`}
					{...dragProps(() => w, ctx)}
					{...(ctx.editing ? accept(i) : {})}
				>
					<WidgetView instance={w} />
					{ctx.editing && w.id !== SETUP_ID && (
						<span className="absolute right-px top-px flex rounded-tr-lg bg-panel opacity-0 transition-opacity focus-within:opacity-100 group-hover:opacity-100">
							{hasSettings(w) && <IconButton small icon="settings" label="Widget settings" data-testid={`settings-${w.id}`} onClick={() => ctx.configure(w)} />}
							<IconButton small icon="close" variant="danger" label="Remove widget" onClick={() => ctx.apply((v) => removeWidget(v, w.id))} />
						</span>
					)}
				</div>
			))}
		</div>
	);
}
const renderDock = (instanceId: string) => <Dock paneWidgetId={instanceId} />;

function NodeView({ node, onMeasure }: { node: Node; onMeasure?: (id: string, e: Extent) => void }) {
	return node.kind === 'main' ? <Pane instance={node.widget} /> : node.kind === 'area' ? <AreaView node={node} onMeasure={onMeasure} /> : <SplitView node={node} />;
}

/** Compact widgets that wrap like text: each keeps its height (S or M); those with a width (a trace) grow a little to fill their row. */
function AreaView({ node, onMeasure }: { node: Extract<Node, { kind: 'area' }>; onMeasure?: (id: string, e: Extent) => void }) {
	const ctx = useContext(DashboardContext);
	const inner = useRef<HTMLDivElement>(null);
	const widgetKey = node.widgets.map((w) => w.id).join();
	useEffect(() => {
		const element = inner.current;
		if (!element || !onMeasure) return;
		const measure = () => {
			const items = [...element.children].filter((c): c is HTMLElement => c instanceof HTMLElement && c.dataset.areaItem !== undefined);
			// a widget with a width may shrink to 0.85 of it and is laid out from its width; the others are as wide as their content
			const least = (el: HTMLElement) => (el.dataset.width ? Math.ceil(Number(el.dataset.width) * 0.85) : el.offsetWidth);
			const basis = (el: HTMLElement) => (el.dataset.width ? Number(el.dataset.width) : el.offsetWidth);
			onMeasure(node.id, {
				height: element.offsetHeight + 1, // + the border line
				minHeight: Math.max(0, ...items.map((el) => el.offsetHeight)) + AREA_PAD + 1,
				minWidth: Math.max(0, ...items.map(least)) + AREA_PAD,
				maxWidth: items.reduce((sum, el) => sum + basis(el), 0) + AREA_GAP * Math.max(0, items.length - 1) + AREA_PAD,
			});
		};
		const observer = new ResizeObserver(measure);
		observer.observe(element);
		for (const child of element.children) observer.observe(child); // a tile whose text gets longer
		measure();
		return () => observer.disconnect();
	}, [node.id, widgetKey]); // eslint-disable-line react-hooks/exhaustive-deps
	const fits = !ctx.dragging || isCompact(ctx.dragging);
	const dropAt = ctx.drop && 'area' in ctx.drop && ctx.drop.area === node.id ? ctx.drop.index : null;
	const widgets = node.widgets;
	// `item`: the index of the widget under the pointer, whose half decides (so the end can be reached when the widgets fill the row); without: the end
	const acceptDrop = (item?: number) => ({
		onDragOver: (e: React.DragEvent) => {
			if (!ctx.dragging || !fits) return;
			e.preventDefault();
			e.stopPropagation();
			const index = item === undefined ? widgets.length : halfIndex(e, item, false);
			if (dropAt !== index) ctx.setDrop({ area: node.id, index });
		},
		onDrop: (e: React.DragEvent) => {
			if (!ctx.dragging || !fits) return;
			e.preventDefault();
			e.stopPropagation();
			const index = item === undefined ? widgets.length : halfIndex(e, item, false);
			ctx.dropped((v, w) => placeInArea(v, w, node.id, index));
		},
	});
	return (
		<div
			data-testid="area"
			data-area={node.id}
			data-dropzone
			className={`relative z-40 h-full overflow-y-auto border-t border-line ${ctx.editing ? 'bg-raised' : ''}`}
			{...(ctx.editing ? acceptDrop() : {})}
		>
			{ctx.editing && ctx.dragging && !fits && (
				// a pane dragged over an area goes beside it (the area itself holds compact widgets only)
				<div
					className="absolute inset-0 z-20"
					data-dropzone
					data-testid={`drop-${node.id}`}
					onDragOver={(e) => {
						e.preventDefault();
						const side = sideAt(e, e.currentTarget, false) as Side;
						if (!(ctx.drop && 'pane' in ctx.drop && ctx.drop.pane === node.id && ctx.drop.side === side)) ctx.setDrop({ pane: node.id, side });
					}}
					onDrop={(e) => {
						e.preventDefault();
						const side = sideAt(e, e.currentTarget, false) as Side;
						ctx.dropped((v, w) => placeInMain(v, w, { id: node.id, side }));
					}}
				>
				</div>
			)}
			<div ref={inner} className="flex min-h-16 flex-wrap items-start gap-1.5 p-1.5">
				{widgets.map((w, i) => {
					const def = widgetDef(w.type);
					const height = COMPACT_HEIGHT[def?.size === 'M' ? 'M' : 'S'];
					const width = def?.width;
					return (
						<div
							key={w.id}
							data-testid={`area-${w.id}`}
							data-area-item=""
							data-width={width}
							data-dropzone
							style={{ height, ...(width ? stretch(width) : {}) }}
							className={`group relative min-w-28 ${width ? '' : 'flex-none'} ${ctx.editing ? 'cursor-grab active:cursor-grabbing' : ''}`}
							{...dragProps(() => w, ctx)}
							{...(ctx.editing ? acceptDrop(i) : {})}
						>
							<WidgetView instance={w} />
							{ctx.editing && w.id !== SETUP_ID && (
								<span className="absolute right-px top-px flex rounded-tr-lg bg-panel opacity-0 transition-opacity focus-within:opacity-100 group-hover:opacity-100">
									{hasSettings(w) && <IconButton small icon="settings" label="Widget settings" data-testid={`settings-${w.id}`} onClick={() => ctx.configure(w)} />}
									<IconButton small icon="close" variant="danger" label="Remove widget" onClick={() => ctx.apply((v) => removeWidget(v, w.id))} />
								</span>
							)}
						</div>
					);
				})}
			</div>
		</div>
	);
}

/** A widget as it would look, with the live values of its device. Not to be used, only to be looked at. */
function Preview({ type, device, props }: { type: string; device: string; props?: Record<string, unknown> }) {
	const def = widgetDef(type);
	const live = useDeviceInfo(device || undefined);
	const info = device ? live : NO_DEVICE;
	if (!def || !info) return null;
	if (def.size === 'main') return <Thumbnail type={type} large />;
	const Component = def.component;
	return (
		<div inert className="pointer-events-none w-fit min-w-28 max-w-full overflow-hidden" style={{ height: COMPACT_HEIGHT[def.size], ...(def.width ? { width: def.width } : {}) }}>
			<Component id="preview" device={device} info={info} props={props ?? {}} />
		</div>
	);
}

/** A live preview that adds the widget when it is clicked, or where it is dragged. The target lies over the preview: a widget has buttons and fields of its own.
 *  The caption is inside the same tray as the preview, so that it is clear what belongs to what. */
function PreviewButton({ def, device, props, caption = '', testId, make, onClick }: { def: WidgetDef; device: string; props?: Record<string, unknown>; caption?: string; testId: string; make: () => WidgetInstance; onClick: () => void }) {
	return (
		<div className="group relative flex w-fit max-w-full flex-col gap-1.5 rounded-lg bg-ground p-2">
			<div className="w-fit max-w-full rounded-lg ring-accent group-hover:ring-2"><Preview type={def.type} device={device} props={props} /></div>
			<span aria-hidden="true" className="truncate text-xs text-muted group-hover:text-ink">{def.title}{caption}</span>
			<AddTarget testId={testId} label={`${def.title} ${device}${caption}`} make={make} onClick={onClick} className="absolute inset-0 rounded-lg active:cursor-grabbing" image={(from) => from.parentElement!.firstElementChild} />
		</div>
	);
}

/** A widget that fits any device, as a tile: a picture, the name, what it is for. Asks for the device when it is clicked or dropped. */
function GenericTile({ def, testId, make, onClick }: { def: WidgetDef; testId: string; make: () => WidgetInstance; onClick: () => void }) {
	return (
		<AddTarget testId={testId} label={def.title} make={make} onClick={onClick} className="flex min-w-0 flex-col gap-1.5 rounded-lg border border-line p-2 text-left hover:bg-raised active:cursor-grabbing">
			<span className="flex items-center gap-2"><Thumbnail type={def.type} /><span className="min-w-0 truncate text-sm font-medium">{def.title}</span></span>
			{def.description && <span className="line-clamp-2 text-xs text-muted">{def.description}</span>}
		</AddTarget>
	);
}

/** A group of the picker that opens and closes: its name, what it is, and how many entries it has. */
function PickerGroup({ id, title, hint, count, open, onToggle, children }: { id: string; title: string; hint?: string; count: number; open: boolean; onToggle: () => void; children: ReactNode }) {
	return (
		<section className="flex flex-col">
			<button type="button" data-testid={`group-${id}`} aria-expanded={open} onClick={onToggle} className="-mx-2 flex items-center gap-1.5 rounded-md px-2 py-1.5 text-left hover:bg-raised">
				<Icon name={open ? 'chevron-down' : 'chevron-right'} size={14} className="flex-none text-muted" />
				<span className="text-sm font-medium">{title}</span>
				{hint && <span className="min-w-0 truncate text-xs text-faint">{hint}</span>}
				<span className="ml-auto flex-none rounded-full bg-raised px-1.5 text-xs tabular-nums text-muted">{count}</span>
			</button>
			{open && <div className="flex flex-col gap-2 pb-2 pt-1">{children}</div>}
		</section>
	);
}

const PICTURE: Record<string, ReactNode> = {
	oscilloscope: <path d="M3 25h8l2-19 2 19h9l2-12 2 12h17M3 4v24h42" />,
	// a camera: the body with the lens, the viewfinder on top and a small window beside it
	camera: (
		<>
			<path d="M12 9h4.5l2.5-3.5h10l2.5 3.5H36a2.5 2.5 0 0 1 2.5 2.5v13A2.5 2.5 0 0 1 36 27H12a2.5 2.5 0 0 1-2.5-2.5v-13A2.5 2.5 0 0 1 12 9z" />
			<circle cx="24" cy="17.5" r="5.5" />
			<circle cx="24" cy="17.5" r="2.3" />
			<path d="M33 12.5h2" strokeWidth="1.8" />
		</>
	),
	// a window with a title bar over a small camera
	camera_window: (
		<>
			<path d="M5 4.5h30a2 2 0 0 1 2 2V21a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6.5a2 2 0 0 1 2-2zM3 9.5h34M31 7h3" />
			<path d="M24 17.5h12l1.5-2h4l1.5 2h2v8h-21z" />
			<circle cx="34.5" cy="21.5" r="2" />
		</>
	),
	device_card: <path d="M4 6h14M36 6h8M4 13h10M20 13h16M4 19h8M20 19h20M4 26h10M34 23h10v5H34z" />,
	summary: <path d="M4 10h12M36 10h8M4 20h9M19 20h9M34 20h9" />,
	value: <path d="M4 9h14M4 21h22M31 21h6" strokeWidth="1.5" />,
	number: <path d="M4 8h12M4 15h40v11H4zM32 20.5h7" />,
	button: <path d="M8 10h32v13H8zM17 16.5h14" />,
	trace: <path d="M4 24l8-6 6 3 8-10 6 4 12-9M4 28h40" />,
	// a pad of arrows around a stop square, and a vertical pair beside it
	jog_pad: <path d="M14 4l-3 4h6zM14 28l-3-4h6zM4 16l4-3v6zM24 16l-4 3v-6zM12 14h4v4h-4zM36 4l-3 4h6zM36 28l-3-4h6zM34 14h4v4h-4z" />,
};

/** A little picture of a widget that cannot be shown as it is (too large, or not set up yet). */
function Thumbnail({ type, large }: { type: string; large?: boolean }) {
	return (
		<span className={`flex flex-none items-center justify-center rounded-md border border-line bg-field text-muted ${large ? 'h-20 w-full' : 'h-9 w-13'}`}>
			<svg aria-hidden="true" viewBox="0 0 48 32" className={large ? 'h-12' : 'h-7'} fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round">
				{PICTURE[type] ?? <path d="M6 6h36v20H6zM12 13h14M12 19h22" />}
			</svg>
		</span>
	);
}

/** What can be clicked to add a widget, and dragged to where it should be. (Not a <button>: Firefox does not drag buttons.) */
function AddTarget({ testId, label, className, make, onClick, image, children }: { testId: string; label: string; className: string; make: () => WidgetInstance; onClick: () => void; image?: (from: HTMLElement) => Element | null; children?: ReactNode }) {
	const ctx = useContext(DashboardContext);
	return (
		<div
			role="button"
			tabIndex={0}
			data-testid={testId}
			aria-label={label}
			title={`${label}: click, or drag it into the view`}
			className={className}
			onClick={onClick}
			onKeyDown={(e) => {
				if (e.key !== 'Enter' && e.key !== ' ') return;
				e.preventDefault();
				onClick();
			}}
			{...dragProps(make, ctx, image)}
		>
			{children}
		</div>
	);
}

/** A row of the picker for a widget that is not shown live: picture, name, what it is for. */
function PickerRow({ def, testId, make, onClick }: { def: WidgetDef; testId: string; make: () => WidgetInstance; onClick: () => void }) {
	return (
		<AddTarget testId={testId} label={def.title} make={make} onClick={onClick} className="-mx-2 flex items-center gap-3 rounded-lg p-2 text-left hover:bg-raised active:cursor-grabbing">
			<Thumbnail type={def.type} />
			<span className="min-w-0">
				<span className="block text-sm">{def.title}</span>
				{def.description && <span className="block text-xs text-muted">{def.description}</span>}
			</span>
		</AddTarget>
	);
}

/** The panel next to the view with everything that can be placed. What the profiles of a device offer is shown live, by device; what fits any
 *  device is listed once and asks for the device. */
function Picker({ chosen, setChosen, onPick, onClose, onNewWidget }: { /** A widget for any device that is being set up. */ chosen: Chosen | null; setChosen: (c: Chosen | null) => void; onPick: (instance: WidgetInstance) => void; onClose: () => void; onNewWidget: () => void }) {
	const devices = useStoreSelect((s) => s.devices); // (open only while editing: it may follow every change)
	const defs = useWidgetDefs();
	const [search, setSearch] = useState('');
	const ids = Object.keys(devices).sort().filter((id) => !isService(devices[id])); // instruments first: the services are in the selector of the "any device" widgets
	const everything = [...ids, ...Object.keys(devices).sort().filter((id) => isService(devices[id]))];
	const matches = (...texts: (string | undefined)[]) => texts.some((t) => t?.toLowerCase().includes(search.trim().toLowerCase()));
	const specific = (id: string) =>
		defs
			.filter((d) => d.needsDevice !== false && !d.generic && d.accepts(devices[id]!) && matches(id, d.title, d.description))
			.flatMap((d) => (d.variants?.(devices[id]!) ?? [{ label: '' }]).map((v, _, all) => ({ d, v, many: all.length > 1 })));
	const generic = defs.filter((d) => d.generic && matches(d.title, d.description));
	const server = defs.filter((d) => d.needsDevice === false && d.type !== 'procedure' && matches(d.title, d.description));
	// one entry per procedure (its presets are in the arrow menu of the widget)
	const procedureDef = defs.find((d) => d.type === 'procedure')!;
	const procedureList = (useProcedures() ?? []).filter((p) => matches(p.title, p.name, p.doc ?? '', 'procedure'));
	const def = chosen ? defs.find((d) => d.type === chosen.type) : undefined;
	const [opened, setOpened] = useState<Record<string, boolean>>({ server: true });
	const isOpen = (group: string) => search.trim() !== '' || (opened[group] ?? false); // a search shows what it found
	const toggle = (group: string) => setOpened((o) => ({ ...o, [group]: !isOpen(group) }));

	let body: ReactNode;
	if (chosen && def) {
		const done = (w: WidgetInstance) => {
			onPick(w);
			setChosen(null);
		};
		const preview = (props?: Record<string, unknown>) => (
			<div className="flex flex-col gap-1" data-testid="picker-preview">
				<span className="text-sm text-muted">Preview</span>
				<div className="rounded-lg bg-ground p-3">
					<div className="relative w-fit min-w-28 max-w-full">
						<Preview type={def.type} device={chosen.device} props={props} />
						<AddTarget testId="drag-preview" label={def.title} make={() => widget(def.type, chosen.device, props)} onClick={() => done(widget(def.type, chosen.device, props))} className="absolute inset-0 cursor-grab rounded-lg active:cursor-grabbing" image={(from) => from.parentElement!.firstElementChild} />
					</div>
				</div>
			</div>
		);
		const info = devices[chosen.device];
		const lead = (
			<>
				{def.description && <p className="text-sm text-muted">{def.description}.</p>}
				<p className="text-sm text-accent">{chosen.place ? 'It will be placed where you dropped it.' : 'It will be added at the end of the view (the bottom strip for small widgets).'}</p>
				<FormRow label="Device" htmlFor="pick-device">
					<Select id="pick-device" data-testid="pick-device" value={chosen.device} onChange={(e) => setChosen({ ...chosen, device: e.target.value })}>
						{everything.map((id) => <option key={id} value={id}>{isService(devices[id]) ? `${id} (service)` : id}</option>)}
					</Select>
				</FormRow>
			</>
		);
		body = info && def.configure ? (
			<CustomForm key={chosen.device} type={def.type as 'value' | 'number' | 'button' | 'trace'} device={chosen.device} info={info} lead={lead} preview={preview} onCreate={done} onCancel={() => setChosen(null)} />
		) : (
			<div className="flex min-h-0 flex-col">
				<div className="flex min-h-0 flex-col gap-3 overflow-y-auto p-4">
					{lead}
					{preview()}
				</div>
				<div className="flex flex-none justify-end gap-2 border-t border-line px-4 py-3">
					<Button variant="ghost" onClick={() => setChosen(null)}>Back</Button>
					<Button variant="primary" data-testid="pick-add" disabled={!info} onClick={() => done(widget(def.type, chosen.device))}>Add</Button>
				</div>
			</div>
		);
	} else {
		body = (
			<>
				<div className="relative flex-none px-4 pt-3">
					<Icon name="search" size={14} className="absolute left-6.5 top-5.5 text-faint" />
					<Input type="search" aria-label="Search widgets" placeholder="Search" className="w-full !pl-8" value={search} onChange={(e) => setSearch(e.target.value)} />
				</div>
				<div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-4">
					{ids.length === 0 && <p className="text-sm text-muted">There are no devices to show yet.</p>}
					{ids.length > 0 && generic.length > 0 && (
						<section className="flex flex-col gap-2" data-testid="generic-widgets">
							<h3 className="text-sm font-medium">For any device <span className="text-xs font-normal text-faint">you choose the device next</span></h3>
							<div className="grid grid-cols-2 gap-2">
								{generic.map((d) => <GenericTile key={d.type} def={d} testId={`add-${d.type}`} make={() => widget(d.type)} onClick={() => setChosen({ type: d.type, device: ids[0] ?? Object.keys(devices).sort()[0]! })} />)}
							</div>
						</section>
					)}
					{ids.map((id) => {
						const entries = specific(id);
						if (entries.length === 0) return null;
						return (
							<PickerGroup key={id} id={id} title={id} hint={devices[id]!.schema?.class} count={entries.length} open={isOpen(id)} onToggle={() => toggle(id)}>
								{entries.filter(({ d }) => d.size === 'main').map(({ d, v }) => <PickerRow key={d.type} def={d} testId={`add-${d.type}-${id}`} make={() => widget(d.type, id, v.props)} onClick={() => onPick(widget(d.type, id, v.props))} />)}
								<div className="flex flex-wrap gap-2">
									{entries.filter(({ d }) => d.size !== 'main').map(({ d, v, many }) => (
										<PreviewButton key={`${d.type}${v.label}`} def={d} device={id} props={v.props} caption={many ? ` · ${v.label}` : ''} testId={`add-${d.type}-${id}${v.props && 'channel' in v.props ? `-${v.props.channel}` : ''}`} make={() => widget(d.type, id, v.props)} onClick={() => onPick(widget(d.type, id, v.props))} />
									))}
								</div>
							</PickerGroup>
						);
					})}
					{server.length > 0 && (
						<PickerGroup id="server" title="Whole server" count={server.length} open={isOpen('server')} onToggle={() => toggle('server')}>
							<div className="flex flex-wrap gap-2">
								{server.map((d) => <PreviewButton key={d.type} def={d} device="" testId={`add-${d.type}`} make={() => widget(d.type)} onClick={() => onPick(widget(d.type))} />)}
							</div>
						</PickerGroup>
					)}
					{procedureList.length > 0 && (
						<PickerGroup id="procedures" title="Procedures" hint="run with one click, with saved presets" count={procedureList.length} open={isOpen('procedures')} onToggle={() => toggle('procedures')}>
							<div className="flex flex-wrap gap-2">
								{procedureList.map((p) => <PreviewButton key={p.name} def={procedureDef} device="" props={{ procedure: p.name }} testId={`add-procedure-${p.name}`} make={() => widget('procedure', undefined, { procedure: p.name })} onClick={() => onPick(widget('procedure', undefined, { procedure: p.name }))} />)}
							</div>
						</PickerGroup>
					)}
					{/* rarely needed: at the end of the list, not a bar that takes room from it */}
					<div>
						<Button data-testid="new-widget" variant="ghost" icon="plus" title="Write a widget of your own" onClick={onNewWidget}>New widget…</Button>
					</div>
				</div>
			</>
		);
	}
	return (
		<aside data-testid="picker" aria-label="Add widget" className="flex w-96 flex-none flex-col border-l border-line bg-panel">
			<div className="flex flex-none items-center gap-1 border-b border-line py-1.5 pl-2 pr-2">
				{chosen ? <IconButton icon="chevron-left" label="Back to the list" onClick={() => setChosen(null)} /> : <span className="w-2" />}
				<h2 className="flex-1 truncate text-sm font-semibold">{def && chosen ? def.title : 'Add widget'}</h2>
				<IconButton icon="close" label="Close panel" onClick={onClose} />
			</div>
			{body}
		</aside>
	);
}

/** Asks for the name of a view. */
function NameDialog({ title, initial, onSave, onClose }: { title: string; initial: string; onSave: (name: string) => void; onClose: () => void }) {
	const [name, setName] = useState(initial);
	return (
		<Dialog title={title} testId="name-dialog" width="max-w-sm" onClose={onClose}>
			{(close) => (
				<form
					onSubmit={(e) => {
						e.preventDefault();
						if (!name.trim()) return;
						onSave(name.trim());
						close();
					}}
				>
					<DialogBody>
						<FormRow label="Name" htmlFor="view-name">
							<Input id="view-name" data-testid="name-input" autoFocus value={name} onChange={(e) => setName(e.target.value)} />
						</FormRow>
					</DialogBody>
					<DialogFooter>
						<Button type="button" variant="ghost" onClick={close}>Cancel</Button>
						<Button variant="primary" data-testid="name-save" disabled={!name.trim()}>Save</Button>
					</DialogFooter>
				</form>
			)}
		</Dialog>
	);
}

function slug(title: string): string {
	return title.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').replace(/^(\d)/, 'v_$1');
}

/** Before the first view exists: every device as a card, as the dashboard always was. */
function AutoGrid() {
	const devices = useStoreSelect((s) => s.devices);
	return (
		<div className="mx-auto grid max-w-6xl items-start gap-3 p-3 md:grid-cols-2" data-testid="auto-grid">
			{Object.keys(devices).sort().filter((id) => !isService(devices[id])).map((id) =>
				devices[id]!.schema?.widget === 'oscilloscope' ? <div key={id} className="h-96 md:col-span-2"><OscilloscopeWidget id={id} info={devices[id]!} /></div> : <DeviceCard key={id} id={id} info={devices[id]!} />,
			)}
		</div>
	);
}

export function Dashboard() {
	const [demoError, setDemoError] = useState<string | null>(null);
	const { connection, info, views } = useStoreFields('connection', 'info', 'views');
	const deviceCount = useStoreSelect((s) => Object.keys(s.devices).length); // not the devices themselves: their state changes all the time
	const path = usePath();
	const [editing, setEditing] = useState(false);
	const [picking, setPicking] = useState(false);
	const [creatingWidget, setCreatingWidget] = useState(false);
	const [note, setNote] = useState<string | null>(null);
	const [naming, setNaming] = useState<'new' | 'rename' | null>(null);
	const [configuring, setConfiguring] = useState<WidgetInstance | null>(null);
	// the settings dialog's values, shown by the widget while the dialog is open (an offset is tuned while watching the widget); dropped when it closes
	const [preview, setPreview] = useState<{ id: string; props: Record<string, unknown> } | null>(null);
	const [dragging, setDragging] = useState<WidgetInstance | null>(null);
	const [chosen, setChosen] = useState<Chosen | null>(null);
	const layoutRoot = useRef<HTMLDivElement>(null);
	const [drop, setDrop] = useState<DropTarget>(null);
	const [drafts, setDrafts] = useState<Record<string, View>>({});
	const [error, setError] = useState<string | null>(null);
	const inFlight = useRef(0);

	const parsed = useMemo(() => {
		const list: { id: string; view: View }[] = [];
		const broken: Record<string, string> = {};
		for (const [id, text] of Object.entries(views)) {
			try {
				const raw = JSON.parse(text);
				// a file the server could not read (not valid JSON): it sends why, and refuses to overwrite it, so it is never offered as a view
				if (raw && typeof raw === 'object' && typeof raw.broken === 'string' && raw.root === undefined && raw.strip === undefined) {
					broken[id] = raw.broken;
					continue;
				}
				const view = parseView(raw);
				if (typeof view === 'string') broken[id] = view;
				else list.push({ id, view });
			} catch (e) {
				broken[id] = String(e);
			}
		}
		// a view without an `order` (a file written by hand) takes the place it has when sorted by title, so that new views go after it
		list.sort((a, b) => a.view.title.localeCompare(b.view.title));
		const place = new Map(list.map((v, i) => [v.id, v.view.order ?? i]));
		list.sort((a, b) => place.get(a.id)! - place.get(b.id)! || a.view.title.localeCompare(b.view.title));
		return { list, broken };
	}, [views]);

	const asked = path.startsWith('/views/') ? decodeURIComponent(path.slice('/views/'.length)) : null;
	const selected = parsed.list.find((v) => v.id === asked) ?? parsed.list[0] ?? null;
	const id = selected?.id ?? AUTO_ID;
	const view = drafts[id] ?? selected?.view ?? emptyView();
	const noViews = parsed.list.length === 0 && !drafts[id] && Object.keys(parsed.broken).length === 0;

	// views deleted in this page: nothing may save them again (a widget's late write with the id it had would bring the file back, and the name could not be used again)
	const deleted = useRef(new Set<string>());
	function persist(saveId: string, next: View, create = false): Promise<boolean> {
		if (create) deleted.current.delete(saveId);
		else if (deleted.current.has(saveId)) return Promise.resolve(false);
		setDrafts((d) => ({ ...d, [saveId]: next }));
		inFlight.current += 1;
		return saveView(saveId, next)
			.then(() => {
				setError(null);
				return true;
			})
			.catch((e: Error) => {
				setError(`The view was not saved: ${e.message}`);
				return false;
			})
			.finally(() => {
				inFlight.current -= 1;
				// the server's echo has arrived by now; if it did not, the draft is dropped and the stored view shows again
				setTimeout(() => {
					if (inFlight.current === 0) setDrafts({});
				}, 300);
			});
	}
	const apply = (change: (view: View) => View) => {
		const next = change(view);
		if (!equal(next, view)) persist(id, next);
	};

	function newView(title: string) {
		const newId = slug(title);
		if (!newId || views[newId]) {
			setError(newId ? `A view "${newId}" exists already.` : 'Use letters or digits in the name.');
			return;
		}
		persist(newId, { ...emptyView(title), order: parsed.list.length }, true);
		navigate(`/views/${newId}`);
		setEditing(true);
	}

	function duplicateView() {
		let copy = `${id}_copy`;
		for (let n = 2; views[copy]; n++) copy = `${id}_copy${n}`;
		persist(copy, { ...view, title: `${view.title} (copy)`, order: parsed.list.length }, true);
		navigate(`/views/${copy}`);
	}

	/** Moves the view one place to the left or right among the tabs (the order is the `order` number of each view file). */
	function moveView(by: -1 | 1, viewId = id) {
		const at = parsed.list.findIndex((v) => v.id === viewId);
		const other = parsed.list[at + by];
		if (at < 0 || !other) return;
		const order = parsed.list.map((v) => v.id);
		[order[at], order[at + by]] = [order[at + by]!, order[at]!];
		saveOrder(order);
	}
	function saveOrder(order: string[]) {
		order.forEach((viewId, index) => {
			const entry = parsed.list.find((v) => v.id === viewId)!;
			if ((entry.view.order ?? -1) !== index) persist(viewId, { ...(viewId === id ? view : entry.view), order: index });
		});
	}
	/** Dragging a tab: which tab it is over and on which half of it (the drop goes before or after that tab). */
	const [tabDrop, setTabDrop] = useState<{ id: string; after: boolean } | null>(null);
	const draggedTab = useRef<string | null>(null);

	function removeView() {
		if (!selected || !window.confirm(`Delete the view "${selected.view.title}"?`)) return;
		const gone = selected.id;
		deleted.current.add(gone);
		deleteView(gone).catch((e: Error) => {
			deleted.current.delete(gone); // it is still there
			setError(`The view was not deleted: ${e.message}`);
		});
		navigate('/');
	}

	function createFirstView() {
		persist(AUTO_ID, defaultView(getStore().devices), true);
		setEditing(true);
	}

	/** The end of the list: main widgets below everything, compact ones at the end of the last area (the first one makes an area along the bottom). */
	const atTheEnd: Place = (v, w) => ((widgetDef(w.type)?.size ?? 'main') === 'main' ? addMain(v, w) : addToArea(v, w));

	/** Where a dragged widget came from: the view that was shown when the drag began (the drag may be carried over to another tab). */
	const dragOrigin = useRef<string | null>(null);
	const altHeld = useRef(false);
	const tabTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
	const [tabOver, setTabOver] = useState<string | null>(null);
	useEffect(() => {
		if (dragging) dragOrigin.current ??= id;
		else {
			dragOrigin.current = null;
			altHeld.current = false;
		}
	}, [dragging, id]);

	/** After the dragged widget has been saved in another view: take it out of the one it came from (a widget from the picker is in none). */
	function removeFromOrigin(w: WidgetInstance, from: string | null, saved: Promise<boolean>) {
		if (!from) return;
		const source = drafts[from] ?? parsed.list.find((x) => x.id === from)?.view;
		if (!source || !findWidget(source, w.id)) return;
		// the target is saved first: if that fails the widget stays where it was, and is never lost
		void saved.then((ok) => ok && persist(from, removeWidget(source, w.id)));
	}
	/** The widget as it enters another view: a copy, or one whose id that view has already (views made by "Duplicate" share ids), is a new instance. */
	const entering = (w: WidgetInstance, target: View, copy: boolean): WidgetInstance => (copy || findWidget(target, w.id) ? { ...w, id: newId('w') } : w);
	const anyDevice = () => {
		const devices = getStore().devices;
		return Object.keys(devices).sort().find((d) => !isService(devices[d])) ?? Object.keys(devices).sort()[0] ?? '';
	};

	function dropped(place: Place) {
		const w = dragging;
		const from = dragOrigin.current;
		const copy = altHeld.current;
		setDragging(null);
		setDrop(null);
		if (!w) return;
		if (!w.device && widgetDef(w.type)?.generic) return setChosen({ type: w.type, device: anyDevice(), place }); // ask for the device first
		if (from && from !== id) {
			// carried to another tab with the pointer: a copy gets a new identity, a move leaves its view
			const next = place(view, entering(w, view, copy));
			if (!equal(next, view)) {
				const saved = persist(id, next);
				if (!copy) removeFromOrigin(w, from, saved);
			}
		} else apply((v) => place(v, w));
		setChosen(null);
	}

	/** Dropping on a tab: the widget goes to the end of that view (a move, or a copy with Alt). */
	function droppedOnTab(viewId: string) {
		const w = dragging;
		const from = dragOrigin.current;
		const copy = altHeld.current;
		setDragging(null);
		setDrop(null);
		setTabOver(null);
		if (tabTimer.current) clearTimeout(tabTimer.current);
		if (!w || viewId === from) return;
		if (!w.device && widgetDef(w.type)?.generic) {
			// a widget for any device needs its device first: ask on that tab
			navigateSliding(`/views/${viewId}`, 'forward');
			return setChosen({ type: w.type, device: anyDevice() });
		}
		const target = drafts[viewId] ?? parsed.list.find((x) => x.id === viewId)?.view;
		if (!target) return;
		const saved = persist(viewId, atTheEnd(target, entering(w, target, copy)));
		if (!copy) removeFromOrigin(w, from, saved);
		setNote(`${copy ? 'Copied' : 'Moved'} to "${target.title}".`);
	}
	/** Held over a tab for a moment, a widget opens that view, so that it can be put in a place. */
	function holdOverTab(viewId: string) {
		if (tabOver === viewId) return;
		setTabOver(viewId);
		if (tabTimer.current) clearTimeout(tabTimer.current);
		tabTimer.current = null;
		if (viewId === id) return;
		tabTimer.current = setTimeout(() => {
			const to = parsed.list.findIndex((x) => x.id === viewId);
			const from = parsed.list.findIndex((x) => x.id === id);
			setTabOver(null);
			navigateSliding(`/views/${viewId}`, to >= from ? 'forward' : 'back');
		}, 600);
	}
	function leaveTab(viewId: string) {
		setTabOver((t) => (t === viewId ? null : t));
		if (tabTimer.current) clearTimeout(tabTimer.current);
		tabTimer.current = null;
	}

	// editing ends by itself when nothing has happened for a few minutes
	useEffect(() => {
		if (!editing) return;
		const wait = editIdleMs();
		let timer: ReturnType<typeof setTimeout>;
		const restart = () => {
			clearTimeout(timer);
			timer = setTimeout(() => {
				setEditing(false);
				setPicking(false);
				setChosen(null);
				setNote(`Editing ended: no activity for ${wait >= 60_000 ? `${Math.round(wait / 60_000)} min` : `${Math.round(wait / 1000)} s`}.`);
			}, wait);
		};
		const events = ['pointerdown', 'pointermove', 'keydown', 'wheel', 'dragstart', 'touchstart'] as const;
		restart();
		for (const e of events) window.addEventListener(e, restart, { capture: true, passive: true });
		return () => {
			clearTimeout(timer);
			for (const e of events) window.removeEventListener(e, restart, { capture: true });
		};
	}, [editing]);
	useEffect(() => {
		if (!note) return;
		const timer = setTimeout(() => setNote(null), 10_000);
		return () => clearTimeout(timer);
	}, [note]);

	// the highlight of a drop zone goes away when the pointer leaves it (there is no event for "left every zone")
	useEffect(() => {
		if (!dragging) return;
		const leave = (e: DragEvent) => {
			altHeld.current = e.altKey;
			if (!(e.target instanceof Element) || !e.target.closest('[data-dropzone]')) setDrop(null);
		};
		// leaving a zone for something that is not inside it (browsers differ in whether they keep sending dragover elsewhere)
		const left = (e: DragEvent) => {
			const zone = e.target instanceof Element ? e.target.closest('[data-dropzone]') : null;
			if (zone && !(e.relatedTarget instanceof globalThis.Node && zone.contains(e.relatedTarget))) setDrop(null);
		};
		const finish = () => {
			setDragging(null);
			setDrop(null);
		};
		window.addEventListener('dragover', leave);
		window.addEventListener('dragleave', left);
		window.addEventListener('dragend', finish);
		window.addEventListener('drop', finish);
		return () => {
			window.removeEventListener('dragover', leave);
			window.removeEventListener('dragleave', left);
			window.removeEventListener('dragend', finish);
			window.removeEventListener('drop', finish);
		};
	}, [dragging]);

	// A widget that is being set up in the picker is drawn where it will be (a placeholder, never saved: `apply` works on the stored view). While
	// something is dragged it is left out, so that the places that can be dropped on are those of the stored view.
	const setUp = chosen && picking && !dragging ? (chosen.place ?? atTheEnd)(view, { id: SETUP_ID, type: chosen.type, device: chosen.device }) : null;
	const shown = preview ? setProps(setUp ?? view, preview.id, preview.props) : setUp ?? view;
	const dockApi = useMemo(() => ({ render: renderDock, count: (id: string) => mains(shown.root).find((m) => m.widget.id === id)?.dock?.length ?? 0 }), [shown]);
	const ctx: Ctx = { editing, dragging, setDragging, drop, setDrop, apply, dropped, view: shown, configure: setConfiguring };
	const empty = !shown.root;
	return (
		<DockContext.Provider value={dockApi}>
		<OwnPropsContext.Provider value={(instanceId, props) => apply((v) => setProps(v, instanceId, props))}>
		<DashboardContext.Provider value={ctx}>
			<Header
				// the recording bar is always at hand, except while the layout is edited, or when the view has a recording widget of its own
				recording={!editing && !allWidgets(shown).some((w) => w.type === 'recording') ? <RecordingControls inHeader /> : undefined}
				actions={
					<>
						{error && <span role="alert" className="text-xs text-bad">{error}</span>}
						{note && <span role="status" data-testid="edit-note" className="text-xs text-muted">{note}</span>}
						<Reveal show={editing}>
							<span className="flex items-center gap-2 pr-1">
								<Button data-testid="add-widget" icon="plus" aria-expanded={picking} onClick={() => setPicking(!picking)}>Add widget</Button>
							</span>
						</Reveal>
						<Button
							data-testid="edit-toggle"
							aria-pressed={editing}
							variant={editing ? 'primary' : 'ghost'}
							icon={editing ? 'check' : 'edit'}
							onClick={() => {
								if (noViews) return createFirstView();
								setNote(null);
								setEditing(!editing);
								setPicking(false);
								setChosen(null);
							}}
						>
							{noViews ? 'Edit layout' : editing ? 'Done' : 'Edit'}
						</Button>
					</>
				}
			>
				<nav className="flex flex-wrap items-center gap-0.5" aria-label="Views">
					{parsed.list.map((v) => {
						const active = v.id === id;
						return (
							<span
								key={v.id}
								className={`relative inline-flex h-8 items-center border-b-2 ${active ? 'border-accent text-ink' : 'border-transparent text-muted hover:text-ink'} ${dragging && tabOver === v.id && v.id !== dragOrigin.current ? 'rounded bg-accent/15 outline-2 -outline-offset-2 outline-accent' : ''} ${tabDrop?.id === v.id ? (tabDrop.after ? 'after:absolute after:inset-y-1 after:-right-0.5 after:w-0.5 after:rounded after:bg-accent' : 'before:absolute before:inset-y-1 before:-left-0.5 before:w-0.5 before:rounded before:bg-accent') : ''}`}
							>
								<a
									href={href(`/views/${v.id}`)}
									data-testid={`view-tab-${v.id}`}
									aria-current={active ? 'page' : undefined}
									title={editing ? (active ? 'Rename: the pencil or a double click. Move: drag it, or Alt+← and Alt+→.' : 'Drag to move it, or Alt+← and Alt+→.') : undefined}
									className="inline-flex h-full items-center px-2.5 text-sm"
									{...(editing
										? {
												draggable: true,
												onDragStart: (e: React.DragEvent) => {
													draggedTab.current = v.id;
													e.dataTransfer.setData('application/x-laborchestra-view', v.id);
													e.dataTransfer.effectAllowed = 'move';
												},
												// without this the browser does not offer the tab as a target for the moves that follow
												onDragEnter: (e: React.DragEvent<HTMLElement>) => {
													if (dragging && !draggedTab.current) e.preventDefault();
												},
												onDragOver: (e: React.DragEvent<HTMLElement>) => {
													if (dragging && !draggedTab.current) {
														// a widget: this tab takes it (and opens after a moment)
														e.preventDefault();
														e.dataTransfer.dropEffect = e.altKey ? 'copy' : 'move';
														holdOverTab(v.id);
														return;
													}
													if (!draggedTab.current || draggedTab.current === v.id) return;
													e.preventDefault();
													const box = e.currentTarget.getBoundingClientRect();
													const after = e.clientX > box.left + box.width / 2;
													if (tabDrop?.id !== v.id || tabDrop.after !== after) setTabDrop({ id: v.id, after });
												},
												onDragLeave: () => {
													setTabDrop((t) => (t?.id === v.id ? null : t));
													leaveTab(v.id);
												},
												onDrop: (e: React.DragEvent) => {
													e.preventDefault();
													if (dragging && !draggedTab.current) return droppedOnTab(v.id);
													const moved = draggedTab.current;
													if (moved && tabDrop) saveOrder(reorderIds(parsed.list.map((x) => x.id), moved, v.id, tabDrop.after));
													draggedTab.current = null;
													setTabDrop(null);
												},
												onDragEnd: () => {
													draggedTab.current = null;
													setTabDrop(null);
												},
												onDoubleClick: () => { if (active) setNaming('rename'); },
												// the keyboard's way to move a tab (dragging is for the mouse)
												onKeyDown: (e: React.KeyboardEvent) => {
													if (!e.altKey || (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight')) return;
													e.preventDefault();
													moveView(e.key === 'ArrowLeft' ? -1 : 1, v.id);
												},
											}
										: {})}
									onClick={(e) => {
										e.preventDefault();
										const to = parsed.list.findIndex((x) => x.id === v.id);
										const from = parsed.list.findIndex((x) => x.id === id);
										navigateSliding(`/views/${v.id}`, to >= from ? 'forward' : 'back');
									}}
								>
									{v.view.title}
								</a>
								<Reveal show={editing && active}>
									<span className="flex items-center pr-1" role="group" aria-label="This view">
										<IconButton small icon="edit" label="Rename view" data-testid="view-rename" onClick={() => setNaming('rename')} />
										<IconButton small icon="copy" label="Duplicate view" data-testid="view-duplicate" onClick={duplicateView} />
										<IconButton small icon="trash" variant="danger" label="Delete view" data-testid="view-delete" onClick={removeView} />
									</span>
								</Reveal>
							</span>
						);
					})}
					{Object.entries(parsed.broken).map(([bid, why]) => (
						<span key={bid} className="inline-flex items-center gap-1 rounded-md bg-bad/10 px-2 py-1 text-xs text-bad" title={why}>
							<Icon name="warning" size={12} /> {bid}.json is not valid
						</span>
					))}
					<Reveal show={editing}><IconButton icon="plus" label="New view" data-testid="new-view" onClick={() => setNaming('new')} /></Reveal>
				</nav>
			</Header>
			<div className="flex min-h-0 flex-1 flex-col">
				{naming && (
					<NameDialog
						title={naming === 'new' ? 'New view' : 'Rename view'}
						initial={naming === 'new' ? '' : view.title}
						onSave={(name) => (naming === 'new' ? newView(name) : apply((v) => ({ ...v, title: name })))}
						onClose={() => setNaming(null)}
					/>
				)}
				{configuring && widgetDef(configuring.type)?.settings && (() => {
					const Settings = widgetDef(configuring.type)!.settings!;
					return <Settings key={configuring.id} instance={configuring} onSave={(props) => apply((v) => setProps(v, configuring.id, props))} onClose={() => setConfiguring(null)} />;
				})()}
				{configuring && !widgetDef(configuring.type)?.settings && (
					<WidgetSettingsDialog
						key={configuring.id}
						instance={configuring}
						title={widgetDef(configuring.type)?.title ?? configuring.type}
						specs={widgetDef(configuring.type)?.props ?? []}
						onSave={(props) => apply((v) => setProps(v, configuring.id, props))}
						onPreview={(props) => setPreview({ id: configuring.id, props })}
						onClose={() => {
							setPreview(null);
							setConfiguring(null);
						}}
					/>
				)}
				{creatingWidget && <NewWidgetDialog onClose={() => setCreatingWidget(false)} />}
				<div className="flex min-h-0 flex-1">
					<div className="flex min-w-0 flex-1 flex-col" style={{ viewTransitionName: 'page-content' }}>
				<div
							{...(editing && dragging && !shown.root && !noViews
								? {
										'data-testid': 'drop-empty',
										onDragOver: (e: React.DragEvent) => e.preventDefault(),
										onDrop: (e: React.DragEvent) => {
											e.preventDefault();
											dropped((v, w) => placeInMain(v, w, undefined, isCompact(w)));
										},
									}
								: {})}
							className={`min-h-0 flex-1 ${editing && dragging && !shown.root && !noViews ? 'rounded-lg outline-2 -outline-offset-8 outline-dashed outline-accent' : ''} ${noViews ? 'overflow-auto' : 'overflow-hidden'}`}>
					{noViews && connection === 'connected' && deviceCount > 0 ? (
						<AutoGrid />
					) : shown.root ? (
						<div ref={layoutRoot} className="relative h-full">
							<NodeView node={shown.root} />
							{editing && dragging && <EdgeRails />}
							<DropIndicator root={layoutRoot} />
						</div>
					) : (
						connection === 'connected' && (
							<p className="mx-auto max-w-lg p-12 text-center text-muted" data-testid="no-devices">
								{deviceCount === 0 ? (
									<>
										No devices configured. The workspace is <code className="font-mono">{info?.workspace}</code>
										{info?.devices_file ? ', and its devices.json lists no devices.' : ', and it has no devices.json yet.'} Add one on the{' '}
										<a href={href('/devices')} className="underline" onClick={(e) => { e.preventDefault(); navigate('/devices'); }}>Devices</a>{' '}
										page, or start the server with <code className="font-mono">--workspace &lt;folder&gt;</code> to use another workspace.
										<span className="mt-6 block">
											<Button data-testid="load-demo" onClick={() => { setDemoError(null); void api.loadDemo().catch((e: Error) => setDemoError(e.message)); }}>Load the demo setup</Button>
											<span className="mt-1 block text-xs text-faint">Simulated instruments (two oscilloscopes, a stage, a generator, a pressure gauge, a turbo pump), a dashboard and a procedure, to look around. You can remove them again.</span>
											{demoError && <span className="mt-1 block text-xs text-bad">{demoError}</span>}
										</span>
									</>
								) : empty ? (
									editing ? 'This view is empty. Add a widget, or drag one here.' : 'This view is empty. Press Edit to add widgets.'
								) : null}
							</p>
						)
					)}
				</div>
					</div>
					<Reveal show={editing && picking} className="flex-none">
						<Picker
							chosen={chosen}
							setChosen={setChosen}
							onPick={(instance) => apply((v) => (chosen?.place ?? atTheEnd)(v, instance))}
							onClose={() => {
								setPicking(false);
								setChosen(null);
							}}
							onNewWidget={() => setCreatingWidget(true)}
						/>
					</Reveal>
				</div>
			</div>
		</DashboardContext.Provider>
		</OwnPropsContext.Provider>
		</DockContext.Provider>
	);
}
