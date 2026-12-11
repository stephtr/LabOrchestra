import { useRef, useState } from 'react';
import { CameraWidget } from './CameraWidget';
import { Tile } from './compact';
import { Flyout, useFlyoutSaved } from './FloatingPanel';
import { useStoreFields } from './store';
import { Icon } from './ui';
import type { WidgetProps } from './widgets';

/**
 * A camera as a small tile (name, running or not, frame rate); a click opens its picture in a window that floats over the page: it can be moved, folded to its title, resized
 * and pinned (see `Flyout`). The picture is only requested while the window is open, so a closed one costs no bandwidth. In addition to the large camera widget, not instead of it.
 */
export function CameraFlyoutWidget(p: WidgetProps) {
	const [saved, patch] = useFlyoutSaved(p.id);
	// a pinned window that was open comes back with the page
	const [open, setOpen] = useState(saved.pinned === true && saved.open === true);
	const tile = useRef<HTMLDivElement>(null);
	const state = (p.info.state ?? {}) as Record<string, any>;
	const ready = p.info.status === 'ready' || p.info.status === 'degraded';
	const running = ready && state.running === true;
	// the camera's own flag is set once it has started writing; a recording of the server that takes this camera's data counts from its start
	const { recording: server } = useStoreFields('recording');
	const inRecordings = state.record_data !== false;
	const recording = ready && (state.recording === true || (server.active === true && state.record_data !== false));
	const show = (next: boolean) => {
		setOpen(next);
		// where it was put is forgotten when it is closed: opened again it appears next to its tile (a reload of a pinned, open window keeps it)
		patch(next ? { open: true } : { open: false, left: undefined, top: undefined });
	};
	return (
		<>
			<div
				ref={tile}
				role="button"
				tabIndex={0}
				aria-expanded={open}
				onClick={() => show(!open)}
				onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && (e.preventDefault(), show(!open))}
				className="h-full cursor-pointer rounded-lg"
				title={open ? 'Close the picture' : 'Show the picture in a window'}
			>
				<Tile label={p.device} testId={`camera-window-${p.device}`} problem={!ready ? `the camera is ${p.info.status}` : null}>
					<div className="flex items-center gap-2 whitespace-nowrap text-sm tabular-nums">
						<Icon name="camera" size={16} className={open ? 'text-accent' : 'text-muted'} />
						{recording ? (
							<span className="flex items-center gap-1.5 font-medium text-bad" title="recording">
								<span className="size-2 animate-pulse rounded-full bg-bad" />
								recording
							</span>
						) : (
							<span className={running ? '' : 'text-muted'}>{running ? 'running' : 'stopped'}</span>
						)}
						{typeof state.record_data === 'boolean' && (
							// the same sign as the switch beside Start/Stop of the large widget: a filled dot = in recordings, crossed out = only watched
							<span className={`ml-auto ${inRecordings ? 'text-bad' : 'text-warn'}`} title={inRecordings ? 'In recordings' : 'Not recorded: only watched'} data-testid={`camera-window-record-${p.device}`} data-in-recordings={inRecordings}>
								<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true">
									<circle cx="8" cy="8" r="4.75" stroke="currentColor" strokeWidth="1.5" fill={inRecordings ? 'currentColor' : 'none'} />
									{!inRecordings && <path d="M2.5 13.5l11-11" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />}
								</svg>
							</span>
						)}
					</div>
				</Tile>
			</div>
			{open && (
				<Flyout title={p.device} icon="camera" testId={`camera-window-panel-${p.device}`} opener={tile} saved={saved} patch={patch} onClose={() => show(false)}>
					<CameraWidget
						id={p.device}
						instanceId={p.id}
						info={p.info}
						pinned={Array.isArray(p.props.pinned) ? p.props.pinned.filter((x): x is string => typeof x === 'string') : []}
						props={p.props}
						columnDefault
					/>
				</Flyout>
			)}
		</>
	);
}
