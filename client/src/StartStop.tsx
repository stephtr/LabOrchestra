import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useCloseOnOutside } from './OscilloscopeWidget';
import { useStoreFields } from './store';
import { Button } from './ui';

type Note = 'off' | 'on' | 'locked';

/** Start/Stop of a device that writes data into recordings (oscilloscope, camera), joined with a square switch on its right: a red dot while
 * recordings take the device's data, a crossed-out circle (amber) for a device that is only watched (its state is still recorded). A click
 * switches it and says beside the button what that means (with Undo); while a recording runs the server refuses a change, and the note says
 * why. Without `record_data` in the state it is the plain button. */
export function StartStop({ state, ready, call, testId, recordTestId, narrow = false }: { state: Record<string, any>; ready: boolean; call: (action: string, ...args: unknown[]) => unknown; testId: string; recordTestId: string;
	/** a collapsed column: only the icon, the switch below it */ narrow?: boolean }) {
	const { recording } = useStoreFields('recording');
	const switchRef = useRef<HTMLButtonElement>(null);
	const [note, setNote] = useState<{ kind: Note; anchor: DOMRect } | null>(null);
	const [justSet, setJustSet] = useState(false); // no hover preview until the pointer has left: it would show the opposite of what was just chosen
	const running = state.running === true;
	const has = typeof state.record_data === 'boolean';
	// shown at once, before the device's state says so (else the old icon would flash back until it does)
	const [pending, setPending] = useState<boolean | null>(null);
	const on = pending ?? state.record_data !== false;
	const locked = recording.active === true;
	const set = (next: boolean) => {
		setPending(next);
		void Promise.resolve(call('set_record_data', next)).finally(() => setPending(null));
	};
	const press = () => {
		const anchor = switchRef.current!.getBoundingClientRect();
		if (locked) { setNote({ kind: 'locked', anchor }); return; }
		set(!on);
		setJustSet(true);
		setNote({ kind: on ? 'off' : 'on', anchor });
	};
	return (
		<div className={`flex w-full flex-none gap-px ${narrow ? 'flex-col' : ''}`}>
			<Button data-testid={testId} variant={running ? 'default' : 'primary'} icon={running ? 'stop' : 'play'} aria-label={running ? 'Stop' : 'Start'} title={narrow ? (running ? 'Stop' : 'Start') : undefined}
				className={`!h-10 min-w-0 ${narrow ? 'w-full !px-0' : '!flex-1'} ${!has ? '!rounded-lg' : narrow ? '!rounded-none !rounded-t-lg' : '!rounded-none !rounded-l-lg'}`} disabled={!ready} onClick={() => void call(running ? 'stop' : 'start')}>
				{!narrow && (running ? 'Stop' : 'Start')}
			</Button>
			{has && (
				<button ref={switchRef} type="button" role="switch" aria-checked={on} aria-label={on ? 'In recordings' : 'Not recorded'} data-testid={recordTestId} data-record-switch
					disabled={!ready} aria-disabled={locked} data-just-set={justSet || undefined} onClick={press} onPointerLeave={() => setJustSet(false)}
					className={`flex flex-none items-center justify-center transition-colors ${narrow ? 'h-8 w-full rounded-b-lg' : 'h-10 w-9 rounded-r-lg'} disabled:opacity-40 ${on ? 'bg-raised text-bad hover:bg-hover' : 'bg-warn/15 text-warn hover:bg-warn/25'} ${locked ? 'opacity-60' : ''}`}>
					<svg className="lo-rec-icon" width="14" height="14" viewBox="0 0 16 16" aria-hidden="true">
						<circle cx="8" cy="8" r="4.75" stroke="currentColor" strokeWidth="1.5" />
						<path d="M2.5 13.5l11-11" pathLength={1} fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
					</svg>
				</button>
			)}
			{note && <RecordNote kind={note.kind} anchor={note.anchor} testId={`${recordTestId}-note`} undo={note.kind === 'locked' ? null : () => { set(note.kind === 'off'); setNote(null); }} onClose={() => setNote(null)} />}
		</div>
	);
}

const TEXT: Record<Note, { title: string; body: string }> = {
	off: { title: 'Not recorded', body: 'Recordings leave out this device\'s data: it is only watched. Its settings and readings are still recorded.' },
	on: { title: 'In recordings', body: 'Recordings take this device\'s data again.' },
	locked: { title: 'Not while recording', body: 'This applies to whole recordings: change it when this one has ended.' },
};

/** The note beside the switch: on the page's body (the widget's column would clip it), gone after a few seconds, a click elsewhere or Escape. */
function RecordNote({ kind, anchor, testId, undo, onClose }: { kind: Note; anchor: DOMRect; testId: string; undo: (() => void) | null; onClose: () => void }) {
	const panel = useRef<HTMLDivElement>(null);
	const [hover, setHover] = useState(false);
	const close = useRef(onClose);
	close.current = onClose;
	useCloseOnOutside(panel, '[data-record-switch]', onClose);
	useEffect(() => { // (not restarted by the widget's renders, which come with every state update)
		if (hover) return;
		const timer = setTimeout(() => close.current(), 5000);
		return () => clearTimeout(timer);
	}, [kind, anchor, hover]);
	const { title, body } = TEXT[kind];
	return createPortal(
		<div ref={panel} role="status" data-testid={testId} onPointerEnter={() => setHover(true)} onPointerLeave={() => setHover(false)}
			style={{ position: 'fixed', left: anchor.right + 6, top: anchor.top }}
			className="z-50 flex w-64 flex-col gap-1 rounded-lg border border-line bg-panel px-3 py-2.5 text-xs text-muted shadow-lg">
			<span className={`text-sm font-medium ${kind === 'off' ? 'text-warn' : 'text-ink'}`}>{title}</span>
			<span>{body}</span>
			{undo && <button type="button" data-testid={`${testId}-undo`} className="mt-1 self-start text-xs font-medium text-accent hover:underline" onClick={undo}>Undo</button>}
		</div>,
		document.body,
	);
}
