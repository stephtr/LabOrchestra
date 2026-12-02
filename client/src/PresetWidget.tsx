import { Tile } from './compact';
import { usePresets } from './presets';
import { usePresetStart } from './PresetStart';
import { runIsActive, useStore } from './store';
import { api } from './api';
import { Button, IconButton } from './ui';
import type { WidgetProps } from './widgets';

/** A button on a dashboard that starts a preset; while its run goes on, the progress and a way to abort it. */
export function PresetWidget({ props }: WidgetProps) {
	const listing = usePresets();
	const { runs } = useStore();
	const { start, dialog, error } = usePresetStart();
	const id = typeof props.preset === 'string' ? props.preset : '';
	const preset = listing?.presets.find((p) => p.id === id);
	const run = Object.values(runs).filter((r) => r.preset === id && runIsActive(r)).sort((a, b) => b.started - a.started)[0];
	const last = Object.values(runs).filter((r) => r.preset === id).sort((a, b) => b.started - a.started)[0];
	const failed = !run && last && (last.status === 'failed' || last.status === 'crashed') ? `The last run ${last.status}: ${last.error?.message ?? ''}` : null;
	const problem = error ?? preset?.error ?? (listing && !preset ? `There is no preset “${id}”` : failed);
	const fraction = run?.progress?.total ? Math.min(1, run.progress.done / run.progress.total) : null;
	return (
		<Tile label={typeof props.label === 'string' && props.label ? props.label : (preset?.title ?? id)} testId={`preset-widget-${id}`} problem={problem}>
			<div className="flex items-center gap-2">
				{run ? (
					<>
						<div className="h-2 w-28 overflow-hidden rounded-full bg-raised" role="progressbar" aria-label="Progress">
							<div className={`h-full rounded-full bg-accent ${fraction === null ? 'w-1/3 animate-pulse motion-reduce:animate-none' : ''}`} style={fraction === null ? undefined : { width: `${fraction * 100}%` }} />
						</div>
						<span className="whitespace-nowrap text-xs tabular-nums text-muted" data-testid="preset-progress">{run.status === 'paused' ? 'paused' : run.progress?.total ? `${run.progress.done}/${run.progress.total}` : '…'}</span>
						<IconButton className="!size-7" icon="stop" variant="danger" label="Abort this run" data-testid="preset-abort" onClick={() => window.confirm(`Abort “${preset?.title ?? id}”?`) && void api.abortRun(run.id, false)} />
					</>
				) : (
					<>
						<Button className="!h-7 !px-3" variant="primary" icon="play" data-testid="preset-run" disabled={!preset || !!preset.error} title={preset?.missing.length ? `Asks for ${preset.missing.join(', ')}` : preset?.procedure_title ?? undefined} onClick={() => preset && void start(preset)}>{preset?.missing.length ? 'Run…' : 'Run'}</Button>
						<span className="max-w-32 truncate text-xs text-faint">{preset?.procedure_title ?? ''}</span>
					</>
				)}
			</div>
			{dialog}
		</Tile>
	);
}
