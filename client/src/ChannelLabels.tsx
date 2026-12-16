import { useEffect, useMemo, useState } from 'react';
import { api } from './api';
import { channelLists, checkLabels, humanize, type Inverted, type Labels } from './channelNames';
import { formatNumber, formatValue, unitFor } from './format';
import { Button, Checkbox, Input } from './ui';

const SI_UNITS = ['V', 'Hz', 's', 'A', 'W'];

/** A short reading of a channel, so that a person can tell which socket is which ("pressure 3.2e-7 mbar"): up to two numbers with their unit
 *  (a unit that has a prefix already, mV or mbar, is not given another one), and a switch that is on by its name ("active"). */
function reading(channel: Record<string, unknown>, path: string, units: Record<string, string> | undefined): string {
	const parts: string[] = [];
	for (const [key, value] of Object.entries(channel)) {
		if (['name', 'label', 'status', 'index', 'is_inverted'].includes(key) || parts.length >= 2) continue;
		const words = key.replace(/^(is|has|can)_/, '').replace(/_/g, ' ');
		if (typeof value === 'number') {
			const unit = unitFor(units, `${path}.*.${key}`);
			// a unit with a prefix of its own (mV, mbar) gets no other: the number as it is, in exponent form where it is small
			parts.push(`${key.replace(/_/g, ' ')} ${!unit ? formatNumber(value) : SI_UNITS.includes(unit) ? formatValue(value, unit) : `${formatNumber(value)} ${unit}`}`);
		}
		else if (value === true) parts.push(words);
	}
	if (typeof channel.status === 'string' && channel.status !== 'ok') parts.push(channel.status);
	return parts.join(' · ');
}

/** The heading of a list of channels: none for the top-level one, the mount in words for a mounted one ("Inputs"). */
const listTitle = (path: string) => (path === 'channels' ? 'Channels' : humanize(path.slice(0, path.lastIndexOf('.')).replace(/\./g, ' ')));

/**
 * The labels of a device's channels (the option channel_names), one field per channel. What is typed is the label the dashboard shows; under it
 * the name scripts use, made from it (`lab.<device>.<name>`), or what is wrong with it. With the device's state the rows are its channels, with
 * their readings, so that a person can tell which socket is which; without it (a device that never ran) labels are typed in order.
 * `fallback`: the driver's own labels, used where nothing is typed. `before`: the names the channels have now, to say which files use a name
 * that a new label changes. `inverted` (positioners): a box per stage channel that turns its plus round on the screen and the gamepad.
 */
export function ChannelLabels({ device, state, units, actions, labels, fallback, onChange, before, inverted, onInvert }: {
	device: string;
	state: Record<string, unknown> | null;
	units?: Record<string, string>;
	actions: string[];
	labels: Labels;
	fallback: Labels;
	onChange: (labels: Labels) => void;
	before?: Record<string, string[]>;
	inverted?: Inverted;
	onInvert?: (inverted: Inverted) => void;
}) {
	const lists = channelLists(state);
	const known = lists.length > 0;
	// without a state: the labels typed so far, one more empty field to type the next
	const [free, setFree] = useState(() => Math.max(1, (labels.channels ?? []).length));
	const shape = known ? lists.map((l) => ({ path: l.path, count: l.channels.length })) : [{ path: 'channels', count: free }];
	const effective: Labels = Object.fromEntries(shape.map(({ path, count }) =>
		[path, Array.from({ length: count }, (_, i) => labels[path]?.[i]?.trim() || fallback[path]?.[i] || '')]));
	const rows = checkLabels(shape, effective, actions);
	const set = (path: string, index: number, text: string) => {
		const list = [...(labels[path] ?? [])];
		while (list.length <= index) list.push('');
		list[index] = text;
		onChange({ ...labels, [path]: list });
	};

	const invert = (path: string, index: number, on: boolean) => {
		const list = [...(inverted?.[path] ?? [])];
		while (list.length <= index) list.push(false);
		list[index] = on;
		onInvert?.({ ...inverted, [path]: list });
	};

	// files that use a name a new label takes away (asked when the names settle)
	const gone = useMemo(() => {
		if (!before) return [] as string[];
		const now = new Set(rows.map((r) => r.name));
		return Object.values(before).flat().filter((n) => n && !now.has(n));
	}, [before, rows.map((r) => r.name).join(',')]); // eslint-disable-line react-hooks/exhaustive-deps
	const [uses, setUses] = useState<Record<string, string[]>>({});
	useEffect(() => {
		if (gone.length === 0 || !device) return setUses({});
		const timer = setTimeout(() => void api.findChannelNameUses(device, gone).then(setUses, () => setUses({})), 400);
		return () => clearTimeout(timer);
	}, [device, gone.join(',')]); // eslint-disable-line react-hooks/exhaustive-deps
	const renamed = (path: string, index: number, name: string) => {
		const old = before?.[path]?.[index];
		return old && old !== name ? old : null;
	};

	return (
		<section className="flex flex-col gap-3" data-testid="channel-labels">
			<p className="text-xs text-muted">
				{known ? 'What each channel is called on the dashboard. Scripts use the name under it, made from the label: when cables are swapped, swap the labels too, and scripts follow the signal.'
					: 'How many channels the device has is known once it runs: until then the labels are used in order. Scripts use the name under each label.'}
			</p>
			{shape.map(({ path }) => (
				<div key={path} className="flex flex-col gap-2">
					{shape.length > 1 && <h4 className="text-xs font-medium text-muted">{listTitle(path)}</h4>}
					{rows.filter((r) => r.path === path).map((r) => {
						const channel = lists.find((l) => l.path === path)?.channels[r.index];
						const old = renamed(path, r.index, r.name);
						const files = old ? uses[old] ?? [] : [];
						return (
							<div key={r.index} className="grid grid-cols-[1.5rem_minmax(0,1fr)_minmax(0,1fr)] items-start gap-x-3 gap-y-0.5" data-testid={`channel-label-${path}-${r.index}`}>
								<span className="pt-1.5 text-right text-xs tabular-nums text-faint">{r.index}</span>
								<div className="flex min-w-0 flex-col gap-0.5">
									<Input aria-label={`Label of ${listTitle(path).toLowerCase()} ${r.index}`} data-testid={`channel-label-input-${path}-${r.index}`} value={labels[path]?.[r.index] ?? ''}
										placeholder={fallback[path]?.[r.index] || humanize(r.name)} onChange={(e) => set(path, r.index, e.target.value)} />
									{r.problem ? <span className="text-xs text-warn" data-testid="channel-label-problem">{r.problem}</span>
										: <span className="truncate font-mono text-[11px] text-faint" title="The name in scripts">lab.{device || '…'}.{r.name}</span>}
									{old && !r.problem && (
										<span className="text-xs text-warn" data-testid="channel-label-renamed">
											lab.{device}.{old} becomes lab.{device}.{r.name}{files.length > 0 ? `: used in ${files.join(', ')}` : ''}
										</span>
									)}
								</div>
								<div className="flex min-w-0 flex-col gap-1 pt-1.5">
									<span className="truncate text-xs text-muted tabular-nums" title={channel ? reading(channel, path, units) : undefined}>{channel ? reading(channel, path, units) : ''}</span>
									{inverted && channel && 'actual_position' in channel && (
										<span title="The plus of this stage points the other way on the dashboard, the keyboard and the gamepad (positions and scripts are not changed)">
											<Checkbox testId={`channel-inverted-${path}-${r.index}`} checked={inverted[path]?.[r.index] === true} onChange={(on) => invert(path, r.index, on)}
												label={<span className="text-xs text-muted">Inverted on screen</span>} />
										</span>
									)}
								</div>
							</div>
						);
					})}
				</div>
			))}
			{!known && <Button type="button" className="self-start" data-testid="channel-label-add" onClick={() => setFree(free + 1)}>Add a label</Button>}
		</section>
	);
}

/** Whether the labels can be saved: none of them is refused. */
export function labelsProblem(state: Record<string, unknown> | null, labels: Labels, fallback: Labels, actions: string[]): string | null {
	const lists = channelLists(state);
	const shape = lists.length > 0 ? lists.map((l) => ({ path: l.path, count: l.channels.length })) : [{ path: 'channels', count: (labels.channels ?? []).length }];
	const effective: Labels = Object.fromEntries(shape.map(({ path, count }) =>
		[path, Array.from({ length: count }, (_, i) => labels[path]?.[i]?.trim() || fallback[path]?.[i] || '')]));
	const bad = checkLabels(shape, effective, actions).find((r) => r.problem);
	return bad ? `The label of channel ${bad.index}${bad.path === 'channels' ? '' : ` (${listTitle(bad.path).toLowerCase()})`} ${bad.problem}` : null;
}
