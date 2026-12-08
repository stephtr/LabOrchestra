import { Tile } from './compact';
import { usePresets, useProcedures } from './presets';
import { usePresetStart } from './PresetStart';
import { runIsActive, useStoreFields } from './store';
import { api } from './api';
import { IconButton, SplitButton } from './ui';
import type { WidgetProps } from './widgets';

/** One widget for a procedure: Run starts the preset used last (or the first one; without presets it asks for the parameters), the arrow beside it
 *  chooses another preset (which starts at once) or opens the form to change the parameters. While a run goes on: its progress and a way to abort it.
 *  `props.procedure` names the procedure; a widget made when each preset had its own (`props.preset`) shows the procedure of that preset. */
export function PresetWidget({ props }: WidgetProps) {
	const listing = usePresets();
	const procedures = useProcedures();
	const { runs } = useStoreFields('runs');
	const { start, ask, dialog, error } = usePresetStart();
	const all = listing?.presets ?? [];
	const legacy = typeof props.preset === 'string' ? all.find((p) => p.id === props.preset) : undefined;
	const name = typeof props.procedure === 'string' && props.procedure ? props.procedure : (legacy?.procedure ?? '');
	const procedure = procedures?.find((p) => p.name === name);
	const named = all.filter((p) => p.procedure === name && !p.error);
	// presets that all say how long they take are sorted by that (the shortest first), the others stay in the order of the list
	const presets = named.every((p) => typeof p.params.duration_s === 'number') ? [...named].sort((x, y) => (x.params.duration_s as number) - (y.params.duration_s as number)) : named;
	const title = procedure?.title ?? presets[0]?.procedure_title ?? name;
	const mine = Object.values(runs).filter((r) => r.procedure === name).sort((a, b) => b.started - a.started);
	const run = mine.find(runIsActive);
	// the preset of the latest run (runs are global, so the dashboard looks the same on every computer), else the one the widget was made with, else the first
	const current = presets.find((p) => p.id === mine.find((r) => r.preset)?.preset) ?? legacy ?? presets[0];
	const last = mine[0];
	const failed = !run && last && (last.status === 'failed' || last.status === 'crashed') ? `The last run ${last.status}: ${last.error?.message ?? ''}` : null;
	const problem = error ?? listing?.problem ?? (listing && procedures && !procedure && name ? `There is no procedure “${name}”` : failed);
	const fraction = run?.progress?.total ? Math.min(1, run.progress.done / run.progress.total) : null;
	const unusable = !name || (!!procedures && !procedure);
	return (
		<Tile label={title} testId={`procedure-widget-${name}`} problem={problem}>
			<div className="flex items-center gap-2">
				{run ? (
					<>
						<div className="h-2 w-28 overflow-hidden rounded-full bg-raised" role="progressbar" aria-label="Progress">
							<div className={`h-full rounded-full bg-accent ${fraction === null ? 'w-1/3 animate-pulse motion-reduce:animate-none' : ''}`} style={fraction === null ? undefined : { width: `${fraction * 100}%` }} />
						</div>
						<span className="whitespace-nowrap text-xs tabular-nums text-muted" data-testid="preset-progress">{run.status === 'paused' ? 'paused' : run.progress?.total ? `${run.progress.done}/${run.progress.total}` : '…'}</span>
						<IconButton className="!size-7" icon="stop" variant="danger" label="Abort this run" data-testid="preset-abort" onClick={() => window.confirm(`Abort “${title}”?`) && void api.abortRun(run.id, false)} />
					</>
				) : (
					<>
						<SplitButton
							variant="primary"
							icon="play"
							testId="preset-run"
							menuTestId="preset-menu"
							menuLabel="Other presets, or change the parameters"
							disabled={unusable}
							title={current ? (current.missing.length ? `${current.title}: asks for ${current.missing.join(', ')}` : current.title) : 'Asks for the parameters'}
							onClick={() => (current ? void start(current) : void ask(name))}
							menu={[
								...presets.map((p) => ({ key: p.id, label: p.title, icon: 'play' as const, hint: p.missing.length ? 'asks' : p.id === current?.id ? 'last' : undefined, testId: `preset-pick-${p.id}`, onSelect: () => void start(p) })),
								{ key: '_form', label: 'Set parameters…', icon: 'settings' as const, testId: 'preset-form', separatorBefore: presets.length > 0, onSelect: () => void ask(name, current) },
							]}
						>
							Run
						</SplitButton>
						<span className="max-w-32 truncate text-xs text-faint">{current?.title ?? ''}</span>
					</>
				)}
			</div>
			{dialog}
		</Tile>
	);
}
