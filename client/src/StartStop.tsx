import { Button } from './ui';
import { useStoreFields } from './store';

/** Start/Stop of a device that writes data into recordings (oscilloscope, camera), joined with a square switch on its right: a red dot while
 * recordings take the device's data, a crossed-out circle (amber) for a device that is only watched (its state is still recorded). The server
 * refuses a change while a recording runs, so the switch is locked then. Without `record_data` in the state it is the plain button. */
export function StartStop({ state, ready, call, testId, recordTestId }: { state: Record<string, any>; ready: boolean; call: (action: string, ...args: unknown[]) => unknown; testId: string; recordTestId: string }) {
	const { recording } = useStoreFields('recording');
	const running = state.running === true;
	const has = typeof state.record_data === 'boolean';
	const on = state.record_data !== false;
	const locked = recording.active === true;
	const title = locked ? `${on ? 'In recordings' : 'Not recorded'}. Not changed while recording: it applies to whole recordings`
		: on ? 'In recordings: click to leave this device\'s data out (for a device that is only watched; its settings and readings are still recorded)'
		: 'Not recorded: recordings leave this device\'s data out (its settings and readings are still recorded). Click to record it again';
	return (
		<div className="flex flex-none gap-px">
			<Button data-testid={testId} variant={running ? 'default' : 'primary'} icon={running ? 'stop' : 'play'} className={`!h-10 min-w-0 flex-1 !rounded-lg ${has ? '!rounded-r-none' : ''}`} disabled={!ready} onClick={() => void call(running ? 'stop' : 'start')}>
				{running ? 'Stop' : 'Start'}
			</Button>
			{has && (
				<button type="button" role="switch" aria-checked={on} aria-label="In recordings" data-testid={recordTestId} disabled={!ready || locked} title={title}
					onClick={() => void call('set_record_data', !on)}
					className={`flex h-10 w-9 flex-none items-center justify-center rounded-r-lg transition-colors disabled:cursor-not-allowed ${on ? 'bg-raised text-bad hover:bg-hover' : 'bg-warn/15 text-warn hover:bg-warn/25'} ${locked ? 'opacity-60' : ''}`}>
					<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true">
						{on ? <circle cx="8" cy="8" r="5" fill="currentColor" />
							: <><circle cx="8" cy="8" r="4.75" fill="none" stroke="currentColor" strokeWidth="1.5" /><path d="M2.5 13.5l11-11" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></>}
					</svg>
				</button>
			)}
		</div>
	);
}
