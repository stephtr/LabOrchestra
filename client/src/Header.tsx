import { ReactNode, useEffect, useState } from 'react';
import { networkWarning, useNetwork } from './network';
import logoDark from '../../docs/assets/laborchestra-logo-dark.svg';
import logoLight from '../../docs/assets/laborchestra-logo-light.svg';
import { navigate, navigatePage, usePath } from './router';
import { isService, logout, runIsActive, useStoreFields, useStoreSelect } from './store';
import { setTheme, useTheme } from './theme';
import { Icon, Segmented, SplitButton } from './ui';
import { UpdateIndicator } from './UpdateIndicator';

function NavLink({ to, children }: { to: string; children: string }) {
	const path = usePath();
	const active = to === '/' ? path === '/' || path.startsWith('/views') : path.startsWith(to);
	if (to === '/' && active) return null; // on the dashboard itself, a button to it says nothing (the tabs of the views are there)
	return (
		<a
			href={to}
			data-testid={`nav-${to === '/' ? 'dashboard' : to.slice(1)}`}
			aria-current={active ? 'page' : undefined}
			className={`inline-flex h-8 items-center rounded-md px-2.5 text-sm ${active ? 'bg-raised text-ink' : 'text-muted hover:text-ink'}`}
			onClick={(e) => {
				e.preventDefault();
				navigatePage(to);
			}}
		>
			{children}
		</a>
	);
}

/** Seconds since the start of the recording, while there is one. */
export function useRecordingTime(): string | null {
	const { recording } = useStoreFields('recording');
	const [now, setNow] = useState(Date.now());
	useEffect(() => {
		if (!recording.active) return;
		setNow(Date.now());
		const timer = setInterval(() => setNow(Date.now()), 500);
		return () => clearInterval(timer);
	}, [recording.active]);
	if (!recording.active || !recording.start_time) return null;
	const s = Math.max(0, Math.round((now - Date.parse(recording.start_time)) / 1000));
	const h = Math.floor(s / 3600);
	return `${h > 0 ? `${h}:` : ''}${String(Math.floor(s / 60) % 60).padStart(h > 0 ? 2 : 1, '0')}:${String(s % 60).padStart(2, '0')}`;
}

/** The one bar of every page: logo, pages, what the page puts there (the views), and what is always worth knowing (recording, connection). */
/** `recording`: controls that replace the small recording indicator (the dashboard's recording bar). */
export function Header({ children, actions, recording: recordingControls }: { children?: ReactNode; actions?: ReactNode; recording?: ReactNode }) {
	const { connection, recording, runs, info } = useStoreFields('connection', 'recording', 'runs', 'info');
	// only the services that fail, as text: the header does not render again at every state update of a device
	const failingText = useStoreSelect((s) => Object.entries(s.devices).filter(([, d]) => isService(d) && (d.status === 'error' || d.status === 'degraded' || d.status === 'offline')).map(([id, d]) => `${id}: ${d.status}`).join('\n'));
	const failing = failingText ? failingText.split('\n').map((line) => line.split(': ') as [string, string]) : [];
	// a timed recording is what the recording bar shows (its time left on the stop button): no chip of its own, also not in the moments
	// before its recording has started and after it has stopped, while the run starts and ends (that was a green flash)
	const running = Object.values(runs).filter((r) => runIsActive(r) && !(recordingControls && r.procedure === 'timed_recording'));
	const time = useRecordingTime();
	const network = networkWarning(useNetwork());
	const path = usePath();
	const theme = useTheme();
	return (
		<header className="flex min-h-12 flex-none flex-wrap items-center gap-x-3 gap-y-1 border-b border-line bg-panel px-3 py-1.5">
			<a href="/" data-testid="nav-logo" title={info ? `LabOrchestra ${info.version}: the first dashboard` : 'The first dashboard'} className="flex-none rounded-md" onClick={(e) => { e.preventDefault(); navigatePage('/'); }}>
				<img src={logoLight} alt="LabOrchestra" className="h-7 dark:hidden" />
				<img src={logoDark} alt="LabOrchestra" className="hidden h-7 dark:block" />
			</a>
			{children}
			{recordingControls ? (
				// centred in the room between the page's own part (the tabs) and the rest; a container, so the bar can fold up as the room gets less
				<div className="@container flex min-w-52 flex-1 justify-center">{recordingControls}</div>
			) : (
				<span className="flex-1" />
			)}
			{time && !recordingControls && (
				<span data-testid="recording-indicator" className="inline-flex items-center gap-1.5 rounded-md bg-bad/10 px-2 py-1 text-sm tabular-nums text-bad" title={`Recording “${recording.name}”`}>
					<Icon name="record" size={12} className="animate-pulse motion-reduce:animate-none" /> {time}
				</span>
			)}
			{failing.length > 0 && (
				<a
					href="/devices"
					data-testid="service-warning"
					className="inline-flex items-center gap-1.5 rounded-md bg-bad/10 px-2 py-1 text-sm text-bad hover:bg-bad/20"
					title={failingText}
					onClick={(e) => {
						e.preventDefault();
						navigate('/devices');
					}}
				>
					<Icon name="warning" size={13} />
					{failing.length === 1 ? `${failing[0]![0]} is not working` : `${failing.length} services are not working`}
				</a>
			)}
			{network && (
				<a
					href="/settings/access"
					data-testid="network-warning"
					className="inline-flex items-center gap-1.5 rounded-md bg-warn/10 px-2 py-1 text-sm text-warn hover:bg-warn/20"
					onClick={(e) => {
						e.preventDefault();
						navigate('/settings/access');
					}}
				>
					<Icon name="warning" size={13} />
					{network}
				</a>
			)}
			{running.length > 0 && (
				<a
					href="/procedures"
					data-testid="run-indicator"
					className="inline-flex items-center gap-1.5 rounded-md bg-accent/15 px-2 py-1 text-sm text-accent hover:bg-accent/25"
					title={running.map((r) => r.procedure).join(', ')}
					onClick={(e) => {
						e.preventDefault();
						navigate('/procedures');
					}}
				>
					<Icon name={running.some((r) => r.status === 'paused') ? 'stop' : 'play'} size={11} />
					{running[0]!.procedure.replaceAll('_', ' ')}
					{running[0]!.progress?.total ? <span className="tabular-nums">{running[0]!.progress!.done}/{running[0]!.progress!.total}</span> : null}
					{running.length > 1 ? <span>+{running.length - 1}</span> : null}
				</a>
			)}
			<UpdateIndicator />
			{actions}
			{(children || actions) && <span className="h-5 w-px bg-line" />}
			<nav className="flex gap-0.5" aria-label="Pages">
				<NavLink to="/">Dashboard</NavLink>
				<NavLink to="/procedures">Procedures</NavLink>
				<NavLink to="/devices">Devices</NavLink>
			</nav>
			<SplitButton
				variant="ghost"
				size="md"
				icon="settings"
				iconOnly
				title="Settings"
				testId="nav-settings"
				current={path.startsWith('/settings')}
				onClick={() => navigatePage('/settings')}
				menuLabel="Connection and sign out"
				menuTestId="account-menu"
				badge={
					<span
						data-testid="connection-dot"
						title={`Server: ${connection}`}
						className={`pointer-events-none absolute right-0.5 top-1 size-1.5 rounded-full ring-2 ring-ground ${connection === 'connected' ? 'bg-good' : 'animate-pulse motion-reduce:animate-none bg-warn'}`}
					/>
				}
				menu={[
					{ key: 'status', label: `Server: ${connection}`, disabled: true, onSelect: () => undefined },
					{
						key: 'theme',
						label: 'Theme',
						separatorBefore: true,
						onSelect: () => undefined,
						custom: (
							<div className="flex flex-col gap-1">
								<span className="text-xs text-muted">Theme</span>
								<Segmented
									label="Theme"
									value={theme}
									onChange={setTheme}
									options={[
										{ value: 'system', label: 'System', title: 'Follow the system', testId: 'theme-system' },
										{ value: 'light', label: 'Light', testId: 'theme-light' },
										{ value: 'dark', label: 'Dark', testId: 'theme-dark' },
									]}
								/>
							</div>
						),
					},
					{ key: 'logout', label: 'Sign out', icon: 'logout', testId: 'sign-out', separatorBefore: true, onSelect: logout },
				]}
			/>
			{connection === 'connected' ? (
				<span data-testid="connection" className="sr-only">connected</span>
			) : (
				<span className="inline-flex items-center gap-1.5 rounded-md bg-warn/15 px-2 py-1 text-xs text-warn" title={`Server: ${connection}`}>
					<span data-testid="connection">{connection}</span>
				</span>
			)}
		</header>
	);
}
