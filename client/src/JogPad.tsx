import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useOwnProp } from './dock';
import { channelLabel, groupDigits } from './format';
import { callAction, getStore, useStoreSelect, type DeviceInfo } from './store';
import { Flyout, useFlyout } from './FloatingPanel';
import { Field, Icon, IconButton, Segmented, Select, type IconName } from './ui';
import { type Axis, type Channel, channelsOf, type Control, type Group, groupsOf, UNIT } from './jogGroups';
import { isUp, profileAt, type WidgetProps } from './widgets';

/**
 * Buttons that move stages, after SmarAct's: **groups** (one stage each, a name, a lock, a step size), each holding **controls** (a 2D pad, a
 * horizontal or a vertical one), each control moving one or two channels of any positioner (also of another device). A click steps by the
 * group's step; held, the stage moves while the button is held (the profile's `jog`, renewed every 0.1 s, so the stage stops by itself when
 * the page is gone; a driver without `jog` steps again and again). Groups stand side by side, or one per page when there is no room.
 * The selected group also follows the keyboard (arrows, Page up/down; Shift: ten steps) and a gamepad (sticks jog, the D-pad steps, the
 * shoulder buttons choose the group, B stops). Speed and mode are the channel's (the device's state), so every widget shows the same.
 */

const HOLD_MS = 300; // a press longer than this moves while held; shorter is one step
const RENEW_MS = 100; // the profile: a jog stops 0.25 s after its last call
const STEP: Record<string, number> = { deg: 1, um: 10, slot: 1, V: 1, percent: 1, steps: 100, none: 1 };
const MODE_LABEL: Record<string, string> = { closed_loop: 'Closed loop', voltage: 'Voltage', step: 'Steps' };

/** What a widget needs of one channel: its state, how to call its actions, what its driver offers. */
type Ref = { key: string; axis: Axis; info: DeviceInfo | undefined; c: Channel | undefined; part?: string; has: (action: string) => boolean; label: string; offline: boolean };

function refOf(axis: Axis, devices: Record<string, DeviceInfo | undefined>, own: string): Ref {
	const info = devices[axis.device];
	const part = info ? profileAt(info, 'positioner') : undefined;
	const names = new Set(info?.schema?.actions.map((a) => a.name) ?? []);
	const c = channelsOf(info)[axis.channel];
	const label = channelLabel(c) ?? `Channel ${axis.channel}`;
	return { key: `${axis.device}:${axis.channel}`, axis, info, c, part, has: (a) => names.has(part ? `${part}.${a}` : a), label: axis.device === own ? label : `${axis.device} · ${label}`, offline: !isUp(info?.status) };
}

const call = (r: Ref, action: string, ...args: unknown[]) => callAction(r.axis.device, r.part ? `${r.part}.${action}` : action, args, r.axis.channel);

/** The channel as it is now (a held button steps again and again: each step from the newest target). */
const latest = (r: Ref): Channel | undefined => channelsOf(getStore().devices[r.axis.device])[r.axis.channel];

function stepOnce(r: Ref, by: number) {
	if (r.has('move_by')) return call(r, 'move_by', by);
	const c = latest(r);
	return call(r, 'set_position', (c?.target_position ?? c?.actual_position ?? 0) + by);
}

/** Starts a press of a direction (+1, -1 on the screen) on a channel; returns what ends it. Short: one step at the end; held: jogs while held
 * (or steps again and again where the driver has no jog). `fail` gets what went wrong. */
function press(r: Ref, direction: 1 | -1, step: number, fail: (e: unknown) => void): () => void {
	const sign = direction * (r.c?.is_inverted ? -1 : 1);
	let held = false;
	let released = false;
	let renew: ReturnType<typeof setInterval> | undefined;
	const timer = setTimeout(() => {
		held = true;
		if (r.has('jog')) {
			const send = () => void call(r, 'jog', sign).catch(fail);
			send();
			renew = setInterval(send, RENEW_MS);
		} else {
			void (async () => {
				while (!released) await stepOnce(r, sign * step).catch((e) => { fail(e); released = true; });
			})();
		}
	}, HOLD_MS);
	return () => {
		if (released && !held) return;
		released = true;
		clearTimeout(timer);
		if (renew) clearInterval(renew);
		if (!held) void stepOnce(r, sign * step).catch(fail);
		else if (r.has('jog')) void call(r, 'jog', 0).catch(fail);
	};
}

/** The gamepad goes to the jog widget used last (one at a time). */
let gamepadOwner: object | null = null;
const deadzone = (v: number) => (Math.abs(v) < 0.2 ? 0 : Math.sign(v) * ((Math.abs(v) - 0.2) / 0.8) ** 3); // fine control near the middle

export function JogPadWidget({ id, device, info, props }: WidgetProps) {
	const groups = useMemo(() => groupsOf(props, device, info), [props, device, info]);
	const ids = useMemo(() => [...new Set([device, ...groups.flatMap((g) => g.controls.flatMap((c) => [c.x?.device, c.y?.device]))].filter((d): d is string => !!d))], [device, groups]);
	const devices = useStoreSelect((s) => Object.fromEntries(ids.map((d) => [d, s.devices[d]])) as Record<string, DeviceInfo | undefined>,
		(a, b) => ids.every((d) => a[d] === b[d]));
	const [steps, setSteps] = useOwnProp<Record<string, Record<string, number>>>(id, props, 'steps', {});
	const [locked, setLocked] = useOwnProp<string[]>(id, props, 'locked', []);
	const [selected, setSelected] = useState(groups[0]?.id ?? '');
	const [errors, setErrors] = useState<Record<string, string>>({});
	const [padActive, setPadActive] = useState(false);
	const me = useRef({});
	const root = useRef<HTMLDivElement>(null);
	const strip = useRef<HTMLDivElement>(null);
	const ends = useRef(new Map<string, { end: () => void; move: string }>()); // presses in progress, by pointer, key or gamepad button
	const [active, setActive] = useState<string[]>([]); // the moves held now (`<channel>:<direction>`): their buttons show pressed
	const group = groups.find((g) => g.id === selected) ?? groups[0];

	const stepOf = (g: Group, unit: string) => steps[g.id]?.[unit] ?? STEP[unit] ?? 1;
	const fail = (g: Group) => (e: unknown) => setErrors((all) => ({ ...all, [g.id]: e instanceof Error ? e.message : String(e) }));
	const start = (key: string, g: Group, r: Ref, direction: 1 | -1, times = 1) => {
		if (locked.includes(g.id) || !r.c || r.offline || ends.current.has(key)) return;
		setErrors((all) => ({ ...all, [g.id]: '' }));
		const move = `${r.key}:${direction}`;
		ends.current.set(key, { end: press(r, direction, stepOf(g, r.c.unit) * times, fail(g)), move });
		setActive((all) => [...all, move]);
	};
	const end = (key: string) => {
		const pressed = ends.current.get(key);
		if (!pressed) return;
		ends.current.delete(key);
		pressed.end();
		setActive((all) => { const i = all.indexOf(pressed.move); return i < 0 ? all : [...all.slice(0, i), ...all.slice(i + 1)]; });
	};
	const endAll = () => [...ends.current.keys()].forEach(end);
	useEffect(() => endAll, []); // eslint-disable-line react-hooks/exhaustive-deps
	useEffect(() => {
		const away = () => document.hidden && endAll();
		document.addEventListener('visibilitychange', away);
		return () => document.removeEventListener('visibilitychange', away);
	}, []); // eslint-disable-line react-hooks/exhaustive-deps

	const refs = (g: Group) => g.controls.flatMap((c) => [c.x, c.y]).filter((a): a is Axis => !!a).map((a) => refOf(a, devices, device));
	const stop = (g: Group) => {
		endAll();
		for (const r of refs(g)) if (r.has('stop')) void call(r, 'stop').catch(fail(g));
	};
	const select = (g: Group) => {
		setSelected(g.id);
		gamepadOwner = me.current;
	};

	// the keyboard drives the selected group while the widget has the focus (not while typing in a field)
	const keyMove = (key: string): [Ref, 1 | -1] | null => {
		if (!group) return null;
		const pads = group.controls.filter((c) => c.kind === 'pad');
		const horizontal = pads[0]?.x ?? group.controls.find((c) => c.kind === 'horizontal')?.x;
		const vertical = pads[0]?.y ?? group.controls.find((c) => c.kind === 'vertical')?.y;
		const third = pads[0] ? group.controls.find((c) => c.kind === 'vertical')?.y ?? pads[1]?.y : group.controls.filter((c) => c.kind === 'vertical')[1]?.y;
		const pick = (a: Axis | undefined, d: 1 | -1): [Ref, 1 | -1] | null => (a ? [refOf(a, devices, device), d] : null);
		return { ArrowRight: pick(horizontal, 1), ArrowLeft: pick(horizontal, -1), ArrowUp: pick(vertical, 1), ArrowDown: pick(vertical, -1), PageUp: pick(third, 1), PageDown: pick(third, -1) }[key] ?? null;
	};
	const onKeyDown = (e: React.KeyboardEvent) => {
		if ((e.target as HTMLElement).closest('input, select, textarea')) return;
		if (e.key === 'Escape' && group) return stop(group);
		const move = keyMove(e.key);
		if (!move || !group) return;
		e.preventDefault();
		if (!e.repeat) start(`key:${e.key}`, group, move[0], move[1], e.shiftKey ? 10 : 1);
	};
	const onKeyUp = (e: React.KeyboardEvent) => end(`key:${e.key}`);

	// a gamepad: the left stick jogs the pad, the right stick the vertical control, the D-pad steps (X held: ten), LB and RB choose the group, B stops
	const live = useRef({ groups, group, devices, locked, select, stop, start, end });
	live.current = { groups, group, devices, locked, select, stop, start, end };
	useEffect(() => {
		let frame = 0;
		let before: boolean[] = [];
		const sent = new Map<string, { speed: number; at: number; r: Ref }>();
		const loop = () => {
			frame = requestAnimationFrame(loop);
			const pad = navigator.getGamepads?.().find((p) => p?.connected);
			setPadActive(!!pad && gamepadOwner === me.current);
			if (!pad || gamepadOwner !== me.current || document.hidden) return;
			const { groups, group, devices, locked } = live.current;
			if (!group) return;
			const pressed = pad.buttons.map((b) => b.pressed);
			const edge = (i: number) => pressed[i] && !before[i];
			const index = groups.indexOf(group);
			if (edge(4) && index > 0) live.current.select(groups[index - 1]!);
			if (edge(5) && index < groups.length - 1) live.current.select(groups[index + 1]!);
			if (edge(1)) live.current.stop(group);
			const first = group.controls.find((c) => c.kind === 'pad');
			const vertical = group.controls.find((c) => c.kind === 'vertical');
			const x = first?.x ?? group.controls.find((c) => c.kind === 'horizontal')?.x;
			const y = first?.y ?? vertical?.y;
			const z = first ? vertical?.y : undefined;
			for (const [button, axis, d] of [[12, y, 1], [13, y, -1], [14, x, -1], [15, x, 1]] as const) {
				const key = `pad:${button}`;
				if (edge(button) && axis) live.current.start(key, group, refOf(axis, devices, device), d, pressed[2] ? 10 : 1);
				if (!pressed[button] && before[button]) live.current.end(key);
			}
			const now = performance.now();
			for (const [axis, value] of [[x, pad.axes[0] ?? 0], [y, -(pad.axes[1] ?? 0)], [z, -(pad.axes[3] ?? 0)]] as const) {
				if (!axis) continue;
				const r = refOf(axis, devices, device);
				if (!r.has('jog') || !r.c) continue;
				const speed = locked.includes(group.id) ? 0 : deadzone(value) * (r.c.is_inverted ? -1 : 1);
				const last = sent.get(r.key);
				if (speed === 0 && (!last || last.speed === 0)) continue;
				if (!last || Math.abs(last.speed - speed) > 0.05 || (speed !== 0 && now - last.at > RENEW_MS)) {
					sent.set(r.key, { speed, at: now, r });
					void call(r, 'jog', Math.max(-1, Math.min(1, speed))).catch(() => {});
				}
			}
			before = pressed;
		};
		const begin = () => { if (!frame) frame = requestAnimationFrame(loop); };
		window.addEventListener('gamepadconnected', begin);
		if (navigator.getGamepads?.().some((p) => p?.connected)) begin();
		return () => {
			cancelAnimationFrame(frame);
			window.removeEventListener('gamepadconnected', begin);
			for (const last of sent.values()) if (last.speed !== 0) void call(last.r, 'jog', 0).catch(() => {});
			if (gamepadOwner === me.current) gamepadOwner = null;
		};
	}, [device]);

	// side by side when the groups fit, else one page per group (exactly the width of the widget, so a page comes to rest whole) with their
	// names above; the cards keep their own width either way, so whether they fit does not depend on how they are shown
	const [paged, setPaged] = useState(false);
	const [room, setRoom] = useState<Room>({ w: Infinity, h: Infinity }); // the strip's size: the cards choose their layout from it
	useEffect(() => {
		const el = strip.current;
		if (!el) return;
		const check = () => {
			setRoom((r) => (r.w === el.clientWidth && r.h === el.clientHeight ? r : { w: el.clientWidth, h: el.clientHeight }));
			const cards = [...el.querySelectorAll<HTMLElement>('[data-card]')];
			const need = cards.reduce((sum, c) => sum + c.offsetWidth, 0) + GAP * Math.max(0, cards.length - 1) + 2 * GAP;
			setPaged(cards.length > 1 && need > el.clientWidth + 1);
		};
		const observer = new ResizeObserver(check);
		observer.observe(el);
		el.querySelectorAll('[data-card]').forEach((c) => observer.observe(c));
		check();
		return () => observer.disconnect();
	}, [groups]);
	const index = Math.max(0, groups.findIndex((g) => g.id === group?.id));
	const scrollTo = (i: number) => {
		const el = strip.current;
		if (el && Math.round(el.scrollLeft / el.clientWidth) !== i)
			el.scrollTo({ left: i * el.clientWidth, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
	};
	useEffect(() => { if (paged) scrollTo(index); }, [paged, index]); // eslint-disable-line react-hooks/exhaustive-deps
	// the page that scrolling came to rest on is the selected group (not every page passed on the way)
	const settle = useRef<ReturnType<typeof setTimeout>>(undefined);
	const scrolled = () => {
		clearTimeout(settle.current);
		settle.current = setTimeout(() => {
			const el = strip.current;
			const g = el && paged ? groups[Math.round(el.scrollLeft / el.clientWidth)] : undefined;
			if (g && g.id !== group?.id) select(g);
		}, 150);
	};

	return (
		<div ref={root} tabIndex={0} data-testid={`jog-pad-${device}`} className="flex h-full min-h-0 flex-col outline-none" onKeyDown={onKeyDown} onKeyUp={onKeyUp} onBlur={(e) => !e.currentTarget.contains(e.relatedTarget) && endAll()}>
			{paged && (
				<div className="flex flex-none items-center justify-center gap-1 px-10 pt-3" role="tablist" aria-label="Stages">
					<IconButton icon="chevron-left" label="Previous stage" small disabled={index === 0} onClick={() => select(groups[index - 1]!)} />
					<div className="flex min-w-0 gap-1 overflow-x-auto">
						{groups.map((g) => (
							<button key={g.id} type="button" role="tab" aria-selected={g.id === group?.id} data-testid={`jog-tab-${g.id}`} onClick={() => select(g)}
								className={`whitespace-nowrap rounded-full px-3 py-1 text-xs transition-colors ${g.id === group?.id ? 'bg-raised font-medium text-ink' : 'text-muted hover:bg-hover hover:text-ink'}`}>{g.name}</button>
						))}
					</div>
					<IconButton icon="chevron-right" label="Next stage" small disabled={index === groups.length - 1} onClick={() => select(groups[index + 1]!)} />
				</div>
			)}
			<div ref={strip} onScroll={scrolled} className={`flex min-h-0 flex-1 items-start overflow-y-auto ${paged ? 'snap-x snap-mandatory overflow-x-auto [scrollbar-width:none]' : 'gap-3 overflow-x-auto p-3'}`}>
				{groups.length === 0 && <p className="p-3 text-sm text-muted">No stage set up: choose the channels in the settings of this widget (⚙ while editing the layout).</p>}
				{groups.map((g) => (
					// a page out of sight takes no focus: Tab from the last field of a page leaves the widget instead of scrolling to a hidden page
					<div key={g.id} inert={paged && g.id !== group?.id} className={paged ? 'flex w-full flex-none snap-start snap-always justify-center p-3' : 'max-w-full flex-none'}>
						<GroupCard g={g} refs={refs(g)} room={room} device={device} devices={devices} selected={g.id === group?.id && groups.length > 1 && !paged} gamepad={padActive && g.id === group?.id}
							locked={locked.includes(g.id)} onLock={(on) => setLocked(on ? [...locked, g.id] : locked.filter((x) => x !== g.id))}
							stepOf={(u) => stepOf(g, u)} onStep={(u, v) => setSteps({ ...steps, [g.id]: { ...steps[g.id], [u]: v } })}
							active={active} error={errors[g.id]} fail={fail(g)} onSelect={() => select(g)} onStop={() => stop(g)}
							onPress={(key, r, d) => { select(g); start(key, g, r, d); }} onRelease={end} />
					</div>
				))}
			</div>
		</div>
	);
}

const GAP = 12; // px between the cards and around them (gap-3, p-3)
type Room = { w: number; h: number };
/** How a card shows its channels: a table; in a narrow widget each channel as a block, its name above its values; in a very narrow one
 * without the position (the target stays; the position is the name's tooltip). */
type Layout = 'table' | 'stacked' | 'tiny';
// fixed per unit, so that every widget shows a position alike (µm to the nanometre, degrees to the millidegree)
const DIGITS: Record<string, number> = { deg: 3, um: 3, V: 2, percent: 1, steps: 0, slot: 0 };
const show = (v: number | null | undefined, unit: string) => (typeof v === 'number' ? v.toFixed(Math.abs(v) >= 1e6 ? 0 : DIGITS[unit] ?? 3) : '—');
/** A number shown (not typed): as `show`, its digits grouped in threes as in the fields (which group by themselves). */
const readout = (v: number | null | undefined, unit: string) => groupDigits(show(v, unit));

/** One stage: its name and buttons, its controls, a table of its channels, and its step. */
function GroupCard({ g, refs, room, device, devices, selected, gamepad, locked, onLock, stepOf, onStep, active, error, fail, onSelect, onStop, onPress, onRelease }: {
	g: Group; refs: Ref[]; room: Room; device: string; devices: Record<string, DeviceInfo | undefined>; selected: boolean; gamepad: boolean;
	locked: boolean; onLock: (on: boolean) => void; stepOf: (unit: string) => number; onStep: (unit: string, value: number) => void;
	active: string[]; error?: string; fail: (e: unknown) => void; onSelect: () => void; onStop: () => void;
	onPress: (key: string, r: Ref, direction: 1 | -1) => void; onRelease: (key: string) => void;
}) {
	const [details, setDetails] = useState(false); // mode and speed of the channels
	const units = [...new Set(refs.map((r) => r.c?.unit).filter((u): u is string => !!u && u !== 'slot' && u !== 'none'))];
	// each channel once, with the direction it is moved in on the screen
	const rows = [...new Map(g.controls.flatMap((c) => [c.x && ([c.x, 'x'] as const), c.y && ([c.y, 'y'] as const)]).filter((a) => !!a)
		.map(([a, dir]) => [`${a.device}:${a.channel}`, { r: refOf(a, devices, device), dir }])).values()];
	// the devices of this stage that cannot be reached: their channels are dimmed and their keys off (the dashboard does not cover the
	// widget for its own device, since a stage may move channels of several devices; the stop button stays)
	const offline = [...new Map(rows.filter(({ r }) => r.offline).map(({ r }) => [r.axis.device, { id: r.axis.device, status: r.info?.status ?? 'missing', error: r.info?.error }])).values()];
	// the room inside the card (the strip's padding, the card's own padding and border); a table with mode and speed needs more
	const inner = room.w - 2 * GAP - 34;
	const layout: Layout = inner >= (details ? 600 : 330) ? 'table' : inner >= 240 ? 'stacked' : 'tiny';
	// when the widget is too low for the whole card, the step fields go behind "…" (the error stays): measured, with the height the
	// fields had when they were last shown, so hiding them cannot make them come back
	const section = useRef<HTMLElement>(null);
	const footer = useRef<HTMLElement>(null);
	const stepsHeight = useRef(41);
	const [short, setShort] = useState(false);
	const showSteps = !short || details;
	useLayoutEffect(() => {
		const el = section.current;
		if (!el) return;
		const shown = showSteps && units.length > 0 ? footer.current : null;
		if (shown) stepsHeight.current = shown.offsetHeight;
		const without = el.offsetHeight - (shown?.offsetHeight ?? 0);
		setShort(without + stepsHeight.current > room.h - 2 * GAP + 1);
	});
	const canDetail = (short && units.length > 0) || rows.some(({ r }) => (r.c?.modes?.length ?? 0) > 1 || (r.has('set_velocity') && typeof r.c?.velocity === 'number'));
	const detailLabel = short && units.length > 0 ? 'mode, speed and step' : 'mode and speed';
	return (
		<section ref={section} data-card data-group={g.id} data-testid={`jog-group-${g.id}`} onPointerDown={onSelect}
			className={`flex w-max max-w-full flex-col rounded-xl border bg-panel transition-colors ${selected ? 'border-accent/50 ring-1 ring-accent/25' : 'border-line'}`}>
			<header className="flex items-center gap-2 py-2 pl-4 pr-2">
				<h3 className="truncate text-sm font-medium text-ink">{g.name}</h3>
				{gamepad && <span title="The gamepad moves this stage (LB and RB choose another)" className="text-accent"><Icon name="gamepad" size={16} /></span>}
				{locked && <span className="rounded-full bg-warn/15 px-2 py-0.5 text-xs text-warn">Locked</span>}
				{offline.length > 0 && (
					<span className="rounded-full bg-warn/15 px-2 py-0.5 text-xs text-warn" data-testid={`jog-offline-${g.id}`}
						title={offline.map((i) => `${i.id}: ${i.status}${i.error ? ` (${i.error})` : ''}`).join('\n')}>{offline.length === 1 && rows.every(({ r }) => r.offline) ? offline[0]!.status.replace(/^./, (x) => x.toUpperCase()) : `${offline.map((i) => i.id).join(', ')} ${offline.length === 1 ? offline[0]!.status : 'not ready'}`}</span>
				)}
				<span className="flex-1" />
				{canDetail && <IconButton icon="more" label={details ? `Hide ${detailLabel}` : `Show ${detailLabel}`} aria-pressed={details} className={details ? 'bg-raised text-ink' : ''} data-testid={`jog-details-${g.id}`} onClick={() => setDetails(!details)} />}
				<IconButton icon={locked ? 'lock' : 'unlock'} label={locked ? 'Locked: click to allow moves' : 'Lock: no moves until unlocked'} aria-pressed={locked} data-testid={`jog-lock-${g.id}`}
					className={locked ? 'text-warn' : ''} onClick={() => onLock(!locked)} />
				<IconButton icon="stop" label="Stop every channel of this stage (Escape)" data-testid={`jog-stop-${g.id}`} className="hover:!text-bad" onClick={onStop} />
			</header>
			<div className={`flex flex-wrap items-center gap-x-6 gap-y-4 px-4 pb-4 pt-1 ${locked ? 'pointer-events-none opacity-45' : ''}`}>
				<div className="flex flex-wrap items-center gap-5">
					{g.controls.map((control, i) => (
						<ControlView key={i} control={control} refs={[control.x, control.y].map((a) => (a ? refOf(a, devices, device) : undefined))} active={active} testId={`jog-${g.id}-${i}`}
							onPress={onPress} onRelease={onRelease} onStop={onStop} />
					))}
				</div>
				{layout === 'table' ? (
					<div className="grid items-center gap-x-3 gap-y-1.5" style={{ gridTemplateColumns: `minmax(4.5rem, auto) auto auto${details ? ' auto auto' : ''}` }}>
						<span className="text-[11px] uppercase tracking-wide text-faint">Channel</span>
						<span className="text-right text-[11px] uppercase tracking-wide text-faint">Position</span>
						<span className="text-[11px] uppercase tracking-wide text-faint">Target</span>
						{details && <><span className="text-[11px] uppercase tracking-wide text-faint">Mode</span><span className="text-[11px] uppercase tracking-wide text-faint">Speed</span></>}
						{rows.map(({ r, dir }) => <Row key={r.key} r={r} dir={dir} layout={layout} details={details} fail={fail} testId={`jog-${g.id}-axis-${r.axis.channel}`} />)}
					</div>
				) : (
					<div className="flex w-full min-w-0 flex-col gap-3">
						{rows.map(({ r, dir }) => <Row key={r.key} r={r} dir={dir} layout={layout} details={details} fail={fail} testId={`jog-${g.id}-axis-${r.axis.channel}`} />)}
					</div>
				)}
			</div>
			{((showSteps && units.length > 0) || error) && <footer ref={footer} className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-line px-4 py-2 text-xs text-muted">
				{showSteps && units.map((u) => (
					<label key={u} className="flex items-center gap-1.5" title="How far a click moves; holding a button moves until it is let go">
						Step
						<Field value={stepOf(u)} format={(v) => String(v)} parse={Number} label={`Step in ${UNIT[u] ?? u}`} suffix={UNIT[u]} testId={`jog-step-${g.id}-${u}`} className="w-24 rounded-md"
							onCommit={(v) => v > 0 && onStep(u, v)} />
					</label>
				))}
				{error && <span className="min-w-0 flex-1 truncate text-right text-bad" title={error} data-testid={`jog-error-${g.id}`}>{error}</span>}
			</footer>}
		</section>
	);
}

/** A key of a pad: an arm of the cross (rounded at its outer end), lit while it is held by the pointer, a key or the gamepad. */
function Arrow({ r, direction, side, label, active, testId, onPress, onRelease }: {
	r: Ref | undefined; direction: 1 | -1; side: 'up' | 'down' | 'left' | 'right'; label: string; active: string[]; testId: string;
	onPress: (key: string, r: Ref, direction: 1 | -1) => void; onRelease: (key: string) => void;
}) {
	const key = `${testId}:${direction}`;
	const lit = !!r && active.includes(`${r.key}:${direction}`);
	const round = { up: 'rounded-t-xl', down: 'rounded-b-xl', left: 'rounded-l-xl', right: 'rounded-r-xl' }[side];
	return (
		<button type="button" aria-label={`${label} ${r?.label ?? ''}`} title={`${r?.label ?? 'No channel'} ${direction > 0 ? '+' : '−'} (click: one step; hold: moves until let go)`} data-testid={`${testId}-${side}`}
			disabled={!r?.c || r.offline} aria-pressed={lit}
			className={`flex size-11 touch-none select-none items-center justify-center ${round} transition-colors duration-75 disabled:opacity-35 ${lit ? 'bg-accent text-white dark:text-ground' : 'bg-raised text-ink hover:bg-hover'}`}
			onPointerDown={(e) => { if (!r || e.button !== 0) return; e.currentTarget.setPointerCapture(e.pointerId); onPress(key, r, direction); }}
			onPointerUp={() => onRelease(key)} onPointerCancel={() => onRelease(key)} onLostPointerCapture={() => onRelease(key)}>
			<Icon name={`chevron-${side}` as IconName} size={20} />
		</button>
	);
}

/** One control: a cross of arrows (a pad), or a column or row of two, around a stop key; its channels named under it. */
function ControlView({ control, refs, active, testId, onPress, onRelease, onStop }: {
	control: Control; refs: (Ref | undefined)[]; active: string[]; testId: string;
	onPress: (key: string, r: Ref, direction: 1 | -1) => void; onRelease: (key: string) => void; onStop: () => void;
}) {
	const [x, y] = refs;
	const shared = { active, onPress, onRelease };
	const stop = <button type="button" aria-label="Stop" title="Stop" data-testid={`${testId}-stop`} className="flex size-11 items-center justify-center bg-field text-muted transition-colors hover:text-bad" onClick={onStop}><Icon name="stop" size={14} /></button>;
	const short = (r: Ref | undefined) => r?.label ?? '—';
	return (
		<figure className="flex flex-col items-center gap-2" data-testid={testId}>
			{control.kind === 'pad' ? (
				<div className="grid grid-cols-[repeat(3,2.75rem)] grid-rows-[repeat(3,2.75rem)] gap-0.5">
					<div className="col-start-2"><Arrow r={y} direction={1} side="up" label="Up" testId={`${testId}-y`} {...shared} /></div>
					<div className="col-start-1 row-start-2"><Arrow r={x} direction={-1} side="left" label="Left" testId={`${testId}-x`} {...shared} /></div>
					<div className="col-start-2 row-start-2">{stop}</div>
					<div className="col-start-3 row-start-2"><Arrow r={x} direction={1} side="right" label="Right" testId={`${testId}-x`} {...shared} /></div>
					<div className="col-start-2 row-start-3"><Arrow r={y} direction={-1} side="down" label="Down" testId={`${testId}-y`} {...shared} /></div>
				</div>
			) : control.kind === 'vertical' ? (
				<div className="flex flex-col gap-0.5">
					<Arrow r={y} direction={1} side="up" label="Up" testId={`${testId}-y`} {...shared} />
					{stop}
					<Arrow r={y} direction={-1} side="down" label="Down" testId={`${testId}-y`} {...shared} />
				</div>
			) : (
				<div className="flex gap-0.5">
					<Arrow r={x} direction={-1} side="left" label="Left" testId={`${testId}-x`} {...shared} />
					{stop}
					<Arrow r={x} direction={1} side="right" label="Right" testId={`${testId}-x`} {...shared} />
				</div>
			)}
			<figcaption className="max-w-36 truncate text-xs text-muted">{control.kind === 'pad' ? `${short(x)} · ${short(y)}` : short(control.kind === 'vertical' ? y : x)}</figcaption>
		</figure>
	);
}

/** A channel of a card: name (with the direction it moves in on the screen), where it is, the target to type, and when asked for its mode
 * and speed, which belong to the channel (every widget shows the same). A row of the table, or a block in a narrow widget. */
function Row({ r, dir, layout, details, fail, testId }: { r: Ref; dir: 'x' | 'y'; layout: Layout; details: boolean; fail: (e: unknown) => void; testId: string }) {
	const c = r.c;
	const unit = c ? UNIT[c.unit] ?? c.unit : '';
	const modes = c?.modes ?? [];
	const table = layout === 'table';
	const dim = r.offline ? 'pointer-events-none opacity-45' : '';
	const name = (
		<span className={`flex min-w-0 items-center gap-1.5 text-sm text-ink ${table ? '' : 'flex-1'} ${dim}`} data-testid={testId}
			title={layout === 'tiny' && c ? `${r.label}: at ${readout(c.actual_position, c.unit)} ${unit}` : undefined}>
			<svg aria-hidden="true" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" className={`flex-none text-faint ${dir === 'y' ? 'rotate-90' : ''}`}>
				<path d="M2 8h12M5 5L2 8l3 3M11 5l3 3-3 3" />
			</svg>
			<span className={`truncate ${table ? 'max-w-40' : ''}`}>{r.label}</span>
			{c?.is_inverted && <span className="text-[11px] text-faint" title="Inverted on screen (a setting of the device's channel)">inv.</span>}
			{/* a slot of its own, there also while empty: the moving dot must not change the width of the column */}
			<span className="flex size-3 flex-none items-center justify-center">
				{c?.status && c.status !== 'ok' ? <span title={c.status}><Icon name="warning" size={12} className="text-warn" /></span>
					: <span className={`size-1.5 rounded-full bg-busy ${c?.is_moving ? 'animate-pulse' : 'invisible'}`} title={c?.is_moving ? 'Moving' : undefined} data-testid={`${testId}-moving`} />}
			</span>
			{!c && <span className="text-xs text-warn">{r.info ? `no channel ${r.axis.channel}` : `${r.axis.device} is not there`}</span>}
		</span>
	);
	const position = (
		<span className={`whitespace-nowrap text-right tabular-nums ${dim}`} data-testid={`${testId}-actual`}>
			{/* room for "-1234.56" (tabular digits), so the column keeps its width while the stage moves */}
			<span className="inline-block min-w-[8ch] text-lg text-ink">{readout(c?.actual_position, c?.unit ?? '')}</span>
			<span className="ml-1 text-xs text-faint">{unit}</span>
		</span>
	);
	const target = (
		<Field value={c?.target_position} format={(v) => show(v, c?.unit ?? '')} parse={Number} label={`Target of ${r.label}`} suffix={unit} testId={`${testId}-target`} className={`w-24 flex-none rounded-md ${dim}`}
			onCommit={(v) => void call(r, 'set_position', v).catch(fail)} />
	);
	const width = `${table ? 'w-32' : 'w-full'} ${dim}`;
	const canMode = modes.length > 1;
	const canSpeed = r.has('set_velocity') && typeof c?.velocity === 'number';
	const mode = canMode ? (
		<Select aria-label={`Mode of ${r.label}`} title="How the stage is driven (the channel's mode: the same in every widget)" className={`${width} [&>select]:!h-7`} value={c?.mode ?? ''} onChange={(e) => void call(r, 'set_mode', e.target.value).catch(fail)}>
			{modes.map((m) => <option key={m} value={m}>{MODE_LABEL[m] ?? m}</option>)}
		</Select>
	) : <span className="text-xs text-faint">{c?.mode ? MODE_LABEL[c.mode] ?? c.mode : ''}</span>;
	const speed = canSpeed ? (
		<Field value={c!.velocity as number} format={(v) => String(Number(v.toPrecision(4)))} parse={Number} label={`Speed of ${r.label}`} suffix={`${unit}/s`} testId={`${testId}-speed`} className={`${width} rounded-md`}
			onCommit={(v) => void call(r, 'set_velocity', v).catch(fail)} />
	) : <span />;
	if (table) return <>{name}{position}{target}{details && mode}{details && speed}</>;
	return (
		<div className="flex flex-col gap-1.5">
			{name}
			<div className={`flex items-center gap-3 pl-5 ${layout === 'tiny' ? 'justify-end' : 'justify-between'}`}>{layout === 'stacked' && position}{target}</div>
			{details && (canMode || canSpeed) && <div className={`grid gap-1.5 pl-5 ${layout === 'tiny' ? 'grid-cols-1' : 'grid-cols-2'}`}>{mode}{speed}</div>}
		</div>
	);
}

/** The small widget of one channel (size S): − and + keys on either side of the position, as in the stage control (a click steps, held it moves until
 * let go), and the position to type. The step is the instance's prop `step` (for µm and °), else a default of the unit. */
export function JogTile({ id, device, info, props }: WidgetProps) {
	const channel = typeof props.channel === 'number' ? props.channel : 0;
	const r = refOf({ device, channel }, { [device]: info }, device);
	const c = r.c;
	const many = channelsOf(info).length > 1;
	// the step per unit is the instance's own (saved in the view); `step` of older views counts for µm, ° and slots
	const [steps, setSteps] = useOwnProp<Record<string, number>>(id, props, 'steps', {});
	const unit = c?.unit ?? '';
	const step = steps[unit] ?? (typeof props.step === 'number' && ['um', 'deg', 'slot'].includes(unit) ? props.step : STEP[unit] ?? 1);
	const panel = useFlyout(`${id}:settings`); // mode, speed and step: a small window, kept per browser like every flyout
	const [error, setError] = useState<string | null>(null);
	const fail = (e: unknown) => setError(e instanceof Error ? e.message : String(e));
	const pressed = useRef<(() => void) | null>(null);
	const [lit, setLit] = useState<0 | 1 | -1>(0);
	const release = () => { pressed.current?.(); pressed.current = null; setLit(0); };
	useEffect(() => {
		const away = () => document.hidden && release();
		document.addEventListener('visibilitychange', away);
		return () => { document.removeEventListener('visibilitychange', away); release(); };
	}, []); // eslint-disable-line react-hooks/exhaustive-deps
	const key = (direction: 1 | -1) => (
		<button type="button" aria-label={direction > 0 ? 'Step up' : 'Step down'} title={`${direction > 0 ? '+' : '−'} (click: one step of ${String(step)} ${UNIT[c?.unit ?? ''] ?? ''}; hold: moves until let go)`}
			disabled={!c} aria-pressed={lit === direction} data-testid={`positioner-${direction > 0 ? 'up' : 'down'}-${device}-${channel}`}
			className={`flex h-full w-7 touch-none select-none items-center justify-center outline-none transition-colors duration-75 disabled:opacity-35 ${lit === direction ? 'bg-accent text-white dark:text-ground' : 'bg-raised text-ink hover:bg-hover focus-visible:bg-hover focus-visible:text-accent'}`}
			onPointerDown={(e) => {
				if (!c || e.button !== 0) return;
				e.currentTarget.setPointerCapture(e.pointerId);
				release();
				setError(null);
				pressed.current = press(r, direction, step, fail);
				setLit(direction);
			}}
			onPointerUp={release} onPointerCancel={release} onLostPointerCapture={release}
			// the keyboard (Enter, Space) clicks without a pointer: one step
			onClick={(e) => { if (e.detail === 0 && c) { setError(null); press(r, direction, step, fail)(); } }}>
			<Icon name={direction > 0 ? 'chevron-right' : 'chevron-left'} size={16} />
		</button>
	);
	const problem = error ?? (!c ? `no channel ${channel}` : c.status && c.status !== 'ok' ? c.status : null);
	const modes = c?.modes ?? [];
	// laid out like a Tile, with the stop key, the moving dot and the mode in the line of the name, so the tile stays narrow
	return (
		<div data-testid={`positioner-${device}-${channel}`} title={problem ?? undefined} className={`flex h-full flex-col justify-center gap-0.5 rounded-lg border bg-panel px-3 ${problem ? 'border-warn' : 'border-line'}`}>
			<div className="flex items-center gap-1 text-xs leading-4 text-muted">
				<span className="truncate">{channelLabel(c) ?? (many ? `${device} ${channel}` : device)}</span>
				{problem && <Icon name="warning" size={12} className="text-warn" />}
				<span className={`size-1.5 flex-none rounded-full bg-busy ${c?.is_moving ? 'animate-pulse' : 'hidden'}`} title="Moving" />
				<span className="flex-1" />
				<button ref={panel.opener} type="button" aria-label="Mode, speed and step" title="Mode, speed and step" aria-expanded={panel.open} data-testid={`positioner-more-${device}-${channel}`}
					className={`flex size-4 flex-none items-center justify-center rounded transition-colors hover:text-ink ${panel.open ? 'text-ink' : ''}`} onClick={panel.toggle}>
					<Icon name="more" size={12} />
				</button>
				{r.has('stop') && (
					<button type="button" aria-label="Stop" title="Stop" disabled={!c} className="-mr-1 flex size-4 flex-none items-center justify-center rounded text-muted transition-colors hover:text-bad disabled:opacity-35"
						onClick={() => { release(); void call(r, 'stop').catch(fail); }}>
						<Icon name="stop" size={9} />
					</button>
				)}
			</div>
			{/* one frame round the keys and the field: the outline of the focus goes round all three */}
			<div className="flex h-7 items-stretch self-start overflow-hidden rounded-lg border border-line focus-within:border-accent">
				{key(-1)}
				<Field value={c?.actual_position ?? c?.target_position} format={(v) => show(v, c?.unit ?? '')} parse={Number} onCommit={(v) => void call(r, 'set_position', v).catch(fail)}
					testId={`positioner-input-${device}-${channel}`} label="Position" suffix={UNIT[c?.unit ?? ''] ?? c?.unit} className="!h-full w-24 rounded-none border-0" />
				{key(1)}
			</div>
			{panel.open && c && (
				<Flyout flyout={panel} title={channelLabel(c) ?? (many ? `${device} ${channel}` : device)} extra={channelLabel(c) ? <span className="text-muted">{device}</span> : undefined}
					resizable={false} foldable={false} width={256} testId={`positioner-panel-${device}-${channel}`}>
					<div className="flex flex-col gap-3 p-3 text-sm">
					{modes.length > 1 && (
						<div className="flex flex-col gap-1.5">
							<span className="text-xs text-muted" title="How the stage is driven (the channel's mode: the same in every widget)">Mode</span>
							<Segmented label="Mode" value={c.mode ?? ''} testId={`positioner-mode-${device}-${channel}`} options={modes.map((m) => ({ value: m, label: MODE_LABEL[m] ?? m }))}
								onChange={(m) => void call(r, 'set_mode', m).catch(fail)} />
						</div>
					)}
					<div className="grid grid-cols-[auto_1fr] items-center gap-x-4 gap-y-2">
						{r.has('set_velocity') && typeof c.velocity === 'number' && (
							<>
								<span className="text-xs text-muted" title="The channel's speed (the same in every widget)">Speed</span>
								<Field value={c.velocity} format={(v) => String(Number(v.toPrecision(4)))} parse={Number} label="Speed" suffix={`${UNIT[unit] ?? unit}/s`} testId={`positioner-speed-${device}-${channel}`} className="w-full rounded-md"
									onCommit={(v) => void call(r, 'set_velocity', v).catch(fail)} />
							</>
						)}
						<span className="text-xs text-muted" title="How far a click on − or + moves; held, it moves until let go (this widget's own setting)">Step</span>
						<Field value={step} format={(v) => String(v)} parse={Number} label="Step" suffix={UNIT[unit] ?? unit} testId={`positioner-step-${device}-${channel}`} className="w-full rounded-md"
							onCommit={(v) => v > 0 && setSteps({ ...steps, [unit]: v })} />
					</div>
					</div>
				</Flyout>
			)}
		</div>
	);
}


/** The line of the stage control's window tile: where the channels of its first stage are, and a dot while one moves (all stages in the tooltip). */
export function JogWindowStatus({ device, info, props }: WidgetProps) {
	const groups = useMemo(() => groupsOf(props, device, info), [props, device, info]);
	const ids = useMemo(() => [...new Set([device, ...groups.flatMap((g) => g.controls.flatMap((c) => [c.x?.device, c.y?.device]))].filter((d): d is string => !!d))], [device, groups]);
	const devices = useStoreSelect((s) => Object.fromEntries(ids.map((d) => [d, s.devices[d]])) as Record<string, DeviceInfo | undefined>,
		(a, b) => ids.every((d) => a[d] === b[d]));
	const axes = (g: Group) => [...new Map(g.controls.flatMap((c) => [c.x, c.y]).filter((a): a is Axis => !!a).map((a) => [`${a.device}:${a.channel}`, a])).values()];
	const text = (a: Axis) => {
		const c = channelsOf(devices[a.device])[a.channel];
		const unit = c?.unit ?? '';
		return `${channelLabel(c) ?? `Channel ${a.channel}`} ${readout(c?.actual_position ?? c?.target_position, unit)}${c?.unit ? `${c.unit === 'deg' ? '' : ' '}${UNIT[c.unit] ?? c.unit}` : ''}`;
	};
	const first = groups[0] ? axes(groups[0]) : [];
	const moving = groups.some((g) => axes(g).some((a) => channelsOf(devices[a.device])[a.channel]?.is_moving === true));
	const offline = ids.filter((d) => !isUp(devices[d]?.status));
	const tip = groups.map((g) => `${g.name}: ${axes(g).map(text).join(', ')}`).join('\n');
	return (
		<span className="flex min-w-0 flex-1 items-center gap-1.5" title={tip} data-testid={`jog-window-status-${device}`}>
			{offline.length > 0 ? <Icon name="warning" size={14} className="flex-none text-warn" aria-label={`${offline.join(', ')} not ready`} /> : null}
			<span className="min-w-0 truncate">{first.length ? first.map(text).join(' · ') : <span className="text-muted">no channels</span>}</span>
			<span className={`size-1.5 flex-none rounded-full bg-busy ${moving ? 'animate-pulse' : 'invisible'}`} title="moving" />
		</span>
	);
}
