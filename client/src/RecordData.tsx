import { useStoreFields } from './store';

/** The switch "In recordings" of a device that writes data into recordings (oscilloscope, camera): off for one that is only watched (its
 * state is still recorded). The server refuses a change while a recording runs, so the switch is locked then. */
export function RecordData({ state, ready, call, testId }: { state: Record<string, any>; ready: boolean; call: (action: string, ...args: unknown[]) => unknown; testId: string }) {
	const { recording } = useStoreFields('recording');
	if (typeof state.record_data !== 'boolean') return null;
	const on = state.record_data;
	const locked = recording.active === true;
	const title = locked ? 'Not while recording: it applies to whole recordings'
		: on ? 'Recordings take this device\'s data. Switch off for a device that is only watched (its settings and readings are still recorded).'
		: 'Recordings leave this device\'s data out: it is only watched. Its settings and readings are still recorded.';
	return (
		<button type="button" role="switch" aria-checked={on} data-testid={testId} disabled={!ready || locked} title={title} onClick={() => void call('set_record_data', !on)}
			className={`flex h-8 w-full flex-none items-center gap-2 rounded-lg px-3 text-xs font-medium transition-colors disabled:cursor-not-allowed ${on ? 'bg-raised text-muted hover:text-ink' : 'bg-warn/15 text-warn'} ${locked ? 'opacity-60' : ''}`}>
			<span className={`size-2 flex-none rounded-full ${on ? 'bg-bad' : 'border border-current'}`} />
			<span className="truncate">{on ? 'In recordings' : 'Not recorded'}</span>
		</button>
	);
}
