import { createContext, useContext } from 'react';
import { Flyout, useFlyout } from './FloatingPanel';
import { useStoreFields } from './store';
import { Icon, Tile } from './ui';
import type { WidgetDef, WidgetProps } from './widgets';

/** True inside the window of a `<type>_window` tile: a widget may start differently there (the camera with its column folded, the picture first). */
export const InWindowContext = createContext(false);
export const useInWindow = () => useContext(InWindowContext);

/**
 * A large widget as a small tile (a `<type>_window`, made for every definition with `window`): its name, an icon and a line of status; a click opens the
 * large widget in a window that floats over the page (`Flyout`: moved, folded, resized, pinned, kept per browser). What is in the window only runs while it
 * is open, so a closed camera window costs no bandwidth. The settings and own props of the large widget are those of the tile.
 */
export function WidgetWindow({ def, ...p }: WidgetProps & { def: WidgetDef }) {
	const flyout = useFlyout(p.id);
	const window = def.window ?? {};
	const Status = window.status ?? DefaultStatus;
	const ready = p.info.status === 'ready' || p.info.status === 'degraded';
	const name = def.type.replaceAll('_', '-');
	const Component = def.component;
	return (
		<>
			<div ref={flyout.opener} role="button" tabIndex={0} aria-expanded={flyout.open} onClick={flyout.toggle}
				onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && (e.preventDefault(), flyout.toggle())}
				className="h-full cursor-pointer rounded-lg" title={flyout.open ? 'Close the window' : `Open the ${def.title.toLowerCase()} in a window`}>
				<Tile label={p.device} testId={`${name}-window-${p.device}`} problem={!ready && !def.showsOffline ? `${p.device} is ${p.info.status}` : null}>
					<div className="flex min-w-0 items-center gap-2 whitespace-nowrap text-sm tabular-nums">
						{window.icon && <Icon name={window.icon} size={16} className={`flex-none ${flyout.open ? 'text-accent' : 'text-muted'}`} />}
						{window.status ? <Status {...p} /> : <DefaultStatus {...p} testId={`${name}-window-record-${p.device}`} />}
					</div>
				</Tile>
			</div>
			{flyout.open && (
				<Flyout flyout={flyout} title={p.device} icon={window.icon && <Icon name={window.icon} size={16} />} defaultSize={window.defaultSize} testId={`${name}-window-panel-${p.device}`}>
					<InWindowContext.Provider value={true}>
						<div className="absolute inset-0">
							<Component {...p} />
						</div>
					</InWindowContext.Provider>
				</Flyout>
			)}
		</>
	);
}

/**
 * The line of a window tile unless the widget gives its own: from the fields the profiles share. A recording that takes the device's data (red), running or
 * stopped, a channel that moves, else the device's status; and whether its data goes into recordings (the sign beside Start/Stop of the large widgets).
 */
export function DefaultStatus({ device, info, testId }: WidgetProps & { testId?: string }) {
	const state = (info.state ?? {}) as Record<string, unknown>;
	const ready = info.status === 'ready' || info.status === 'degraded';
	// the device's own flag is set once it has started writing; a recording of the server that takes this device's data counts from its start
	const { recording: server } = useStoreFields('recording');
	const inRecordings = state.record_data !== false;
	const recording = ready && (state.is_recording === true || (server.active === true && typeof state.record_data === 'boolean' && inRecordings));
	const moving = Array.isArray(state.channels) && state.channels.some((c) => (c as { is_moving?: unknown })?.is_moving === true);
	let text;
	if (!ready) text = <span className="text-muted">{info.status}</span>;
	else if (recording) text = (
		<span className="flex items-center gap-1.5 font-medium text-bad" title="recording">
			<span className="size-2 animate-pulse rounded-full bg-bad" />recording
		</span>
	);
	else if (typeof state.is_running === 'boolean') text = <span className={state.is_running ? '' : 'text-muted'}>{state.is_running ? 'running' : 'stopped'}</span>;
	else if (moving) text = <span className="flex items-center gap-1.5"><span className="size-1.5 animate-pulse rounded-full bg-busy" />moving</span>;
	else text = <span className="text-muted">{info.status}</span>;
	return (
		<>
			{text}
			{typeof state.record_data === 'boolean' && (
				// the same sign as the switch beside Start/Stop of the large widget: a filled dot = in recordings, crossed out = only watched
				<span className={`ml-auto ${inRecordings ? 'text-bad' : 'text-warn'}`} title={inRecordings ? 'In recordings' : 'Not recorded: only watched'}
					data-testid={testId ?? `window-record-${device}`} data-in-recordings={inRecordings}>
					<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true">
						<circle cx="8" cy="8" r="4.75" stroke="currentColor" strokeWidth="1.5" fill={inRecordings ? 'currentColor' : 'none'} />
						{!inRecordings && <path d="M2.5 13.5l11-11" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />}
					</svg>
				</span>
			)}
		</>
	);
}
