import { useRef, useState, type DragEvent, type ReactNode } from 'react';
import { channelLabel } from './format';
import { assign, type Axis, channelsOf, type Control, defaultGroups, type Group, groupsOf, isPositioner, moveControl, moveGroup, newGroupId, sameAxis, type Slot, slotsOf, UNIT, withKind } from './jogGroups';
import type { WidgetInstance } from './layout';
import { useStore } from './store';
import { Button, Dialog, DialogBody, DialogFooter, Icon, IconButton } from './ui';

/** What is being dragged in the dialog: a channel (from the list, or out of a slot), a control, or a stage. (`new`: a control that is
 * not there yet, what a click on "Control" adds.) */
type Drag =
	| { kind: 'channel'; axis: Axis; from?: Slot }
	| { kind: 'control'; from: { group: number; control: number } }
	| { kind: 'new'; control: Control['kind'] }
	| { kind: 'group'; from: number };

const KINDS: { value: Control['kind']; title: string }[] = [
	{ value: 'pad', title: 'Pad: one channel left and right, one up and down' },
	{ value: 'horizontal', title: 'One channel, left and right' },
	{ value: 'vertical', title: 'One channel, up and down' },
];

/** The settings of a stage control: its stages (groups), their controls and the channel on each axis of a control, any positioner of the
 * lab. Channels are dragged onto the axes (or clicked, then the axis clicked), controls and stages are dragged into their order. */
export function JogPadSettings({ instance, onSave, onClose }: { instance: WidgetInstance; onSave: (props: Record<string, unknown>) => void; onClose: () => void }) {
	const { devices } = useStore();
	const device = instance.device ?? '';
	const [groups, setGroups] = useState<Group[]>(() => groupsOf(instance.props ?? {}, device, devices[device]));
	// the widget's own device first, then the other positioners of the lab
	const sources = Object.entries(devices).filter(([, info]) => isPositioner(info)).sort(([a], [b]) => Number(b === device) - Number(a === device) || a.localeCompare(b));
	const nameOf = (a: Axis | undefined) => {
		const c = a && channelsOf(devices[a.device])[a.channel];
		return c ? channelLabel(c) ?? `Channel ${a.channel}` : a ? `channel ${a.channel}` : '';
	};
	const unitOf = (a: Axis) => { const c = channelsOf(devices[a.device])[a.channel]; return c ? UNIT[c.unit] ?? c.unit : ''; };
	const usedIn = (a: Axis) => groups.filter((g) => g.controls.some((c) => sameAxis(c.x, a) || sameAxis(c.y, a))).map((g) => g.name);

	// what is dragged: in a ref for the handlers (dragover cannot read the data), in state for the look, set after the browser started the
	// drag (a page that changes under a drag that is starting may end it)
	const dragged = useRef<Drag | null>(null);
	const [drag, setDrag] = useState<Drag | null>(null);
	const [over, setOver] = useState<string | null>(null);
	// the channel picked with a click, for an axis clicked next (the way without dragging)
	const [armed, setArmed] = useState<Axis | null>(null);
	const startDrag = (e: DragEvent, d: Drag) => {
		e.stopPropagation();
		e.dataTransfer.effectAllowed = 'move';
		e.dataTransfer.setData('text/plain', d.kind);
		dragged.current = d;
		setTimeout(() => setDrag(d));
	};
	const endDrag = () => { dragged.current = null; setDrag(null); setOver(null); };
	/** The handlers of a place things can be dropped on: `accepts` says what it takes, `onDrop` does it. */
	const target = (key: string, accepts: (d: Drag) => boolean, onDrop: (d: Drag) => void) => ({
		onDragOver: (e: DragEvent) => {
			const d = dragged.current;
			if (!d || !accepts(d)) return;
			e.preventDefault();
			e.stopPropagation();
			e.dataTransfer.dropEffect = 'move';
			if (over !== key) setOver(key);
		},
		onDragLeave: (e: DragEvent) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null) && over === key) setOver(null); },
		onDrop: (e: DragEvent) => {
			const d = dragged.current;
			if (!d || !accepts(d)) return;
			e.preventDefault();
			e.stopPropagation();
			onDrop(d);
			endDrag();
		},
	});
	const isControl = (d: Drag) => d.kind === 'control' || d.kind === 'new';
	const controlFrom = (d: Drag, axis?: Axis): Control => (d.kind === 'new' ? { kind: d.control } : { kind: 'horizontal', x: axis });
	/** Puts what was dropped (a control, a new control or a channel as a left-and-right control) at `index` of a group. */
	const placeControl = (gs: Group[], d: Drag, group: number, index: number): Group[] => {
		if (d.kind === 'control') return moveControl(gs, d.from, { group, index });
		const control = d.kind === 'channel' ? { kind: 'horizontal' as const, x: d.axis } : controlFrom(d);
		let next = gs.map((g, i) => (i === group ? { ...g, controls: [...g.controls.slice(0, index), control, ...g.controls.slice(index)] } : g));
		if (d.kind === 'channel' && d.from) next = assign(next, d.from.group === group && d.from.control >= index ? { ...d.from, control: d.from.control + 1 } : d.from, undefined);
		return next;
	};
	const newGroup = (gs: Group[]): Group => ({ id: newGroupId(gs), name: `Stage ${gs.length + 1}`, controls: [] });

	const change = (gi: number, next: Partial<Group>) => setGroups(groups.map((g, i) => (i === gi ? { ...g, ...next } : g)));
	const setControl = (gi: number, ci: number, c: Control) => change(gi, { controls: groups[gi]!.controls.map((x, i) => (i === ci ? c : x)) });

	return (
		<Dialog title="Stage control" testId="widget-settings" width="max-w-4xl" onClose={onClose}>
			{(close) => (
				<form className="flex min-h-0 flex-col" onSubmit={(e) => { e.preventDefault(); onSave({ ...(instance.props ?? {}), groups }); close(); }}
					onKeyDown={(e) => { if (e.key === 'Escape' && armed) { e.preventDefault(); setArmed(null); } }}>
					<DialogBody>
						<p className="text-sm text-muted">Drag a channel onto an axis, or click the channel and then the axis.</p>
						<div className="grid min-h-0 gap-5 sm:grid-cols-[12rem_1fr]">
							<aside className="flex min-w-0 flex-col gap-3 sm:sticky sm:top-0 sm:self-start">
								{sources.length === 0 && <p className="text-sm text-muted">No device with positioner channels.</p>}
								{sources.map(([id, info]) => (
									<section key={id} className="flex flex-col">
										<h3 className="truncate px-2 pb-1 text-[11px] font-medium uppercase tracking-wide text-faint">{id}</h3>
										{channelsOf(info).map((c, i) => {
											const axis = { device: id, channel: i };
											const used = usedIn(axis);
											const picked = sameAxis(armed ?? undefined, axis);
											return (
												<button key={i} type="button" draggable data-testid={`jog-chip-${id}-${i}`} aria-pressed={picked}
													title={used.length ? `On ${used.join(', ')}` : 'Not on a stage yet'}
													onDragStart={(e) => startDrag(e, { kind: 'channel', axis })} onDragEnd={endDrag} onClick={() => setArmed(picked ? null : axis)}
													className={`flex cursor-grab items-center gap-2 rounded-md px-2 py-1 text-left text-sm active:cursor-grabbing ${picked ? 'bg-accent/15 text-ink ring-1 ring-accent/50' : 'hover:bg-hover'}`}>
													<span className={`size-1.5 flex-none rounded-full ${used.length ? 'bg-accent' : 'border border-faint'}`} />
													<span className={`min-w-0 flex-1 truncate ${used.length ? 'text-muted' : 'text-ink'}`}>{channelLabel(c) ?? `Channel ${i}`}</span>
													<span className="text-xs text-faint">{UNIT[c.unit] ?? c.unit}</span>
												</button>
											);
										})}
									</section>
								))}
								<p className="px-2 text-xs text-faint">A channel that moves the wrong way: <span className="text-muted">Inverted on screen</span> in the device's settings.</p>
							</aside>

							<div className="flex min-w-0 flex-col gap-3">
								{groups.map((g, gi) => (
									<fieldset key={g.id} data-testid={`jog-settings-group-${gi}`}
										{...target(`group-${gi}`, (d) => d.kind === 'group' && d.from !== gi && d.from !== gi - 1, (d) => d.kind === 'group' && setGroups(moveGroup(groups, d.from, gi)))}
										className={`group/stage relative flex flex-col gap-2 rounded-xl border border-line p-3 transition-opacity ${drag?.kind === 'group' && drag.from === gi ? 'opacity-40' : ''}`}>
										{over === `group-${gi}` && <span className="absolute inset-x-2 -top-2 h-0.5 rounded bg-accent" />}
										<div className="flex items-center gap-1">
											<input aria-label="Name of the stage" value={g.name} onChange={(e) => change(gi, { name: e.target.value })}
												className="h-7 min-w-0 flex-1 rounded-md border border-transparent bg-transparent px-1.5 -ml-1.5 text-sm font-medium text-ink outline-none hover:border-line focus:border-accent" />
											<span draggable title="Drag to move the stage" className="cursor-grab p-0.5 text-faint opacity-0 transition-opacity focus:opacity-100 active:cursor-grabbing group-hover/stage:opacity-100"
												onDragStart={(e) => startDrag(e, { kind: 'group', from: gi })} onDragEnd={endDrag}>
												<Icon name="grip" size={14} />
											</span>
											<IconButton icon="trash" small label="Remove the stage" className="opacity-0 transition-opacity focus:opacity-100 group-hover/stage:opacity-100" onClick={() => setGroups(groups.filter((_, i) => i !== gi))} />
										</div>
										<div className="flex flex-wrap items-start gap-2">
											{g.controls.map((c, ci) => (
												<div key={ci} data-testid={`jog-settings-control-${gi}-${ci}`} draggable
													onDragStart={(e) => startDrag(e, { kind: 'control', from: { group: gi, control: ci } })} onDragEnd={endDrag}
													{...target(`control-${gi}-${ci}`, (d) => isControl(d) && !(d.kind === 'control' && d.from.group === gi && (d.from.control === ci || d.from.control === ci - 1)),
														(d) => setGroups(placeControl(groups, d, gi, ci)))}
													className={`group/control relative flex w-56 cursor-grab flex-col gap-1 rounded-lg bg-raised/60 p-1.5 active:cursor-grabbing ${drag?.kind === 'control' && drag.from.group === gi && drag.from.control === ci ? 'opacity-40' : ''}`}>
													{over === `control-${gi}-${ci}` && <span className="absolute inset-y-1 -left-1.5 w-0.5 rounded bg-accent" />}
													<div className="flex items-center gap-1">
														<KindSwitch value={c.kind} testId={`jog-settings-kind-${gi}-${ci}`} onChange={(kind) => setControl(gi, ci, withKind(c, kind))} />
														<span className="flex-1" />
														<IconButton icon="close" small label="Remove the control" className="opacity-0 transition-opacity focus:opacity-100 group-hover/control:opacity-100"
															onClick={() => change(gi, { controls: g.controls.filter((_, i) => i !== ci) })} />
													</div>
													{slotsOf(c.kind).map((axis) => {
														const slot: Slot = { group: gi, control: ci, axis };
														const key = `slot-${gi}-${ci}-${axis}`;
														const value = c[axis];
														return (
															<AxisSlot key={axis} testId={`jog-slot-${gi}-${ci}-${axis}`} axis={axis} pad={c.kind === 'pad'} name={nameOf(value)}
																detail={value ? `${value.device === device ? '' : `${value.device} · `}${unitOf(value)}` : ''} missing={!!value && !channelsOf(devices[value.device])[value.channel]}
																lit={over === key} waiting={!!armed || drag?.kind === 'channel'}
																dropProps={target(key, (d) => d.kind === 'channel', (d) => d.kind === 'channel' && setGroups(assign(groups, slot, d.axis, d.from)))}
																onDragStart={value ? (e) => startDrag(e, { kind: 'channel', axis: value, from: slot }) : undefined} onDragEnd={endDrag}
																onClick={() => { if (armed) { setGroups(assign(groups, slot, armed)); setArmed(null); } }}
																onClear={value ? () => setGroups(assign(groups, slot, undefined)) : undefined} />
														);
													})}
												</div>
											))}
											<AddButton testId={`jog-add-control-${gi}`} label="Control" title="Add a control (a pad; its kind can be changed)" dropping={!!drag && drag.kind !== 'group'} lit={over === `end-${gi}`}
												dropProps={target(`end-${gi}`, (d) => isControl(d) || d.kind === 'channel', (d) => setGroups(placeControl(groups, d, gi, g.controls.length)))}
												onClick={() => setGroups(placeControl(groups, { kind: 'new', control: 'pad' }, gi, g.controls.length))} />
										</div>
									</fieldset>
								))}
								<AddButton testId="jog-settings-add-group" label="Stage" wide title="Add a stage (it has its own step, lock and page)" dropping={!!drag && (drag.kind !== 'group' || drag.from !== groups.length - 1)} lit={over === 'new-group'}
									dropLabel={drag?.kind === 'group' ? 'Move to the end' : 'New stage'}
									dropProps={target('new-group', (d) => d.kind !== 'group' || d.from !== groups.length - 1, (d) => {
										if (d.kind === 'group') return setGroups(moveGroup(groups, d.from, groups.length));
										const added = [...groups, newGroup(groups)];
										setGroups(placeControl(added, d, added.length - 1, 0));
									})}
									onClick={() => setGroups([...groups, { ...newGroup(groups), controls: [{ kind: 'pad' }] }])} />
							</div>
						</div>
					</DialogBody>
					<DialogFooter>
						<Button type="button" variant="ghost" className="mr-auto" title={`One stage for every three channels of ${device} (the device this widget was added for): a pad and an up-and-down control`}
							onClick={() => setGroups(defaultGroups(device, devices[device]))}>Reset to {device}'s channels</Button>
						<Button type="button" variant="ghost" onClick={close}>Cancel</Button>
						<Button variant="primary" data-testid="settings-save">Save</Button>
					</DialogFooter>
				</form>
			)}
		</Dialog>
	);
}

/** An axis of a control in the dialog: the channel on it (dragged out to move it elsewhere, × to take it off) or a place to drop one. */
function AxisSlot({ testId, axis, pad, name, detail, missing, lit, waiting, dropProps, onDragStart, onDragEnd, onClick, onClear }: {
	testId: string; axis: 'x' | 'y'; pad: boolean; name: string; detail: string; missing: boolean; lit: boolean; waiting: boolean;
	dropProps: Record<string, unknown>; onDragStart?: (e: DragEvent) => void; onDragEnd: () => void; onClick: () => void; onClear?: () => void;
}) {
	const look = lit ? 'border-accent bg-accent/10' : name ? `bg-panel ${waiting ? 'border-accent/60' : 'border-line'}` : `border-dashed bg-panel/50 ${waiting ? 'border-accent/60' : 'border-line'}`;
	let content: ReactNode = <span className="text-faint">{waiting ? 'Drop here' : 'Drop a channel'}</span>;
	if (name) content = (
		<>
			<span className={`min-w-0 flex-1 truncate ${missing ? 'text-warn' : 'text-ink'}`} title={missing ? 'This channel is not there' : undefined}>{name}</span>
			<span className="text-xs text-faint">{detail}</span>
		</>
	);
	return (
		<div {...dropProps} data-testid={testId} role="button" tabIndex={0} draggable={!!onDragStart} onDragStart={onDragStart} onDragEnd={onDragEnd} onClick={onClick}
			onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onClick(); } }}
			className={`group/slot flex h-8 items-center gap-2 rounded-md border px-2 text-sm transition-colors ${look} ${onDragStart ? 'cursor-grab active:cursor-grabbing' : ''}`}>
			{pad && <span className="w-3 flex-none text-center text-faint" title={axis === 'x' ? 'Left and right' : 'Up and down'}>{axis === 'x' ? '↔' : '↕'}</span>}
			{content}
			{onClear && <IconButton icon="close" small className="-mr-1 opacity-0 transition-opacity focus:opacity-100 group-hover/slot:opacity-100" label={`Take ${name} off ${pad ? (axis === 'x' ? 'left and right' : 'up and down') : 'the control'}`} onClick={(e) => { e.stopPropagation(); onClear(); }} />}
		</div>
	);
}

/** A small picture of a control: a cross for a pad, a bar for one axis. */
function ControlIcon({ kind, className = 'text-faint' }: { kind: Control['kind']; className?: string }) {
	return (
		<svg aria-hidden="true" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" className={`flex-none ${className}`}>
			{kind !== 'vertical' && <path d="M2 8h12M4.5 5.5L2 8l2.5 2.5M11.5 5.5L14 8l-2.5 2.5" />}
			{kind !== 'horizontal' && <path d="M8 2v12M5.5 4.5L8 2l2.5 2.5M5.5 11.5L8 14l2.5-2.5" />}
		</svg>
	);
}

/** The kind of a control: three small pictures (pad, left and right, up and down). */
function KindSwitch({ value, onChange, testId }: { value: Control['kind']; onChange: (kind: Control['kind']) => void; testId: string }) {
	return (
		<span role="group" aria-label="Kind of control" data-testid={testId} className="inline-flex rounded-md p-0.5">
			{KINDS.map((k) => (
				<button key={k.value} type="button" title={k.title} aria-label={k.title} aria-pressed={value === k.value} onClick={() => onChange(k.value)}
					className={`flex size-6 items-center justify-center rounded ${value === k.value ? 'bg-panel shadow-sm dark:bg-hover' : 'opacity-60 hover:opacity-100'}`}>
					<ControlIcon kind={k.value} className={value === k.value ? 'text-ink' : 'text-muted'} />
				</button>
			))}
		</span>
	);
}

/** "+ Control" / "+ Stage": a quiet button, and while something is dragged a place to drop it. */
function AddButton({ testId, label, title, dropLabel = 'Drop here', dropping, lit, wide = false, dropProps, onClick }: {
	testId: string; label: string; title: string; dropLabel?: string; dropping: boolean; lit: boolean; wide?: boolean; dropProps: Record<string, unknown>; onClick: () => void;
}) {
	// the same size while something is dragged (only the border shows): the dialog is centred, so a place that grew would move everything
	const look = dropping ? `border-dashed ${lit ? 'border-accent bg-accent/10 text-ink' : 'border-accent/50 text-muted'}` : 'border-transparent text-muted hover:bg-hover hover:text-ink';
	return (
		<button type="button" data-testid={testId} title={title} {...dropProps} onClick={onClick}
			className={`flex h-8 min-w-28 items-center gap-1 self-start rounded-md border px-2 text-sm transition-colors ${look} ${wide ? 'self-stretch' : ''}`}>
			<Icon name="plus" size={14} />{dropping ? dropLabel : label}
		</button>
	);
}
