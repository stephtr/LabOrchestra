import { ReactNode, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useInstrumentNetwork } from './instrumentNetwork';
import { networkWarning, useNetwork } from './network';
import logoDark from '../../docs/assets/laborchestra-logo-dark.svg';
import logoLight from '../../docs/assets/laborchestra-logo-light.svg';
import { navigate, navigatePage, usePath, href } from './router';
import { TOUR_EVENT } from './demo/tourEvent';
import { isDemo, isService, logout, runIsActive, useStoreFields, useStoreSelect } from './store';
import { setTheme, useTheme } from './theme';
import { Icon, Segmented, SplitButton } from './ui';
import { UpdateIndicator } from './UpdateIndicator';

function NavLink({ to, children }: { to: string; children: string }) {
	const path = usePath();
	const active = to === '/' ? path === '/' || path.startsWith('/views') : path.startsWith(to);
	if (to === '/' && active) return null; // on the dashboard itself, a button to it says nothing (the tabs of the views are there)
	return (
		<a
			href={href(to)}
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

/** Tells that the values on the screen may be old. It overlays the top of the page (no jump of the layout), appears only after a moment without
 *  a connection (a restart of the server or a reload is no news) and says for four seconds that the connection is back. */
function ConnectionBanner({ connection }: { connection: string }) {
	const lost = connection === 'reconnecting';
	const [phase, setPhase] = useState<'hidden' | 'lost' | 'back'>('hidden');
	useEffect(() => {
		if (lost) {
			const timer = setTimeout(() => setPhase('lost'), 1500);
			return () => clearTimeout(timer);
		}
		setPhase((p) => (p === 'lost' ? 'back' : 'hidden'));
	}, [lost]);
	useEffect(() => {
		if (phase !== 'back') return;
		const timer = setTimeout(() => setPhase('hidden'), 4000);
		return () => clearTimeout(timer);
	}, [phase]);
	// slides down from under the header and slides back: it stays mounted while it leaves, with the text it had
	const want = phase !== 'hidden';
	const [mounted, setMounted] = useState(false);
	const [visible, setVisible] = useState(false);
	const last = useRef<'lost' | 'back'>('lost');
	if (phase !== 'hidden') last.current = phase;
	useEffect(() => {
		if (want) {
			setMounted(true);
			const frame = requestAnimationFrame(() => requestAnimationFrame(() => setVisible(true))); // after the first paint, so that there is something to animate from
			return () => cancelAnimationFrame(frame);
		}
		setVisible(false);
		const timer = setTimeout(() => setMounted(false), 500);
		return () => clearTimeout(timer);
	}, [want]);
	// the pill is as wide as the message it shows, and the width moves from one to the other
	const lostText = useRef<HTMLSpanElement>(null);
	const backText = useRef<HTMLSpanElement>(null);
	const [widths, setWidths] = useState<[number, number]>([0, 0]);
	useLayoutEffect(() => {
		if (mounted) setWidths([lostText.current?.offsetWidth ?? 0, backText.current?.offsetWidth ?? 0]);
	}, [mounted]);
	if (!mounted) return null;
	const back = last.current === 'back';
	// both messages lie in one cell and cross-fade; the colours, the dot and the width of the pill change smoothly, too
	return (
		<div className="pointer-events-none absolute inset-x-0 top-full z-30 flex justify-center overflow-hidden pb-2">
			<div
				role="status"
				data-testid="connection-banner"
				className={`inline-flex items-center gap-2 rounded-b-md border border-t-0 bg-panel px-3 py-1 text-xs shadow-sm transition-[transform,opacity,color,border-color] duration-500 ease-out motion-reduce:transition-none ${visible ? 'translate-y-0 opacity-100' : '-translate-y-full opacity-0'} ${back ? 'border-good/40 text-good' : 'border-warn/40 text-warn'}`}
			>
				<span className={`size-1.5 flex-none rounded-full transition-colors duration-500 motion-reduce:transition-none ${back ? 'bg-good' : 'animate-pulse bg-warn motion-reduce:animate-none'}`} />
				<span className="relative block h-4 overflow-hidden whitespace-nowrap transition-[width] duration-500 ease-out motion-reduce:transition-none" style={{ width: widths[back ? 1 : 0] || undefined }}>
					<span ref={lostText} className={`absolute left-0 top-0 transition-opacity duration-500 motion-reduce:transition-none ${back ? 'opacity-0' : 'opacity-100'}`} aria-hidden={back}>Connection to the server lost · reconnecting…</span>
					<span ref={backText} className={`absolute left-0 top-0 transition-opacity duration-500 motion-reduce:transition-none ${back ? 'opacity-100' : 'opacity-0'}`} aria-hidden={!back}>Connected again</span>
				</span>
			</div>
		</div>
	);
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
	const newDevices = useInstrumentNetwork()?.unknown.length ?? 0;
	const problems = info?.workspace_problems ?? [];
	const path = usePath();
	const theme = useTheme();
	return (
		<header className="relative flex min-h-12 flex-none flex-wrap items-center gap-x-3 gap-y-1 border-b border-line bg-panel px-3 py-1.5">
			{/* the demo is a guest on the website: its logo leads back there */}
			<a
				href={isDemo() ? 'https://laborchestra.com' : href('/')}
				data-testid="nav-logo"
				title={isDemo() ? 'laborchestra.com' : info ? `LabOrchestra ${info.version}: the first dashboard` : 'The first dashboard'}
				className="flex-none rounded-md"
				onClick={isDemo() ? undefined : (e) => { e.preventDefault(); navigatePage('/'); }}
			>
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
			{newDevices > 0 && (
				<a
					href={href('/devices')}
					data-testid="network-new-devices"
					className="inline-flex items-center gap-1.5 rounded-md bg-accent/10 px-2 py-1 text-sm text-accent hover:bg-accent/20"
					title="Devices on the instruments’ network card are asking for an IP address and are not allowed yet: see Instrument addresses on the Devices page"
					onClick={(e) => {
						e.preventDefault();
						navigate('/devices');
					}}
				>
					<Icon name="chip" size={13} />
					{newDevices === 1 ? '1 device asks for an address' : `${newDevices} devices ask for an address`}
				</a>
			)}
			{failing.length > 0 && (
				<a
					href={href('/devices')}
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
			{problems.length > 0 && (
				<a
					href={href('/devices')}
					data-testid="workspace-problem-chip"
					className="inline-flex items-center gap-1.5 rounded-md bg-bad/10 px-2 py-1 text-sm text-bad hover:bg-bad/20"
					title={problems.map((p) => `${p.file}: ${p.message}`).join('\n')}
					onClick={(e) => {
						e.preventDefault();
						navigate('/devices');
					}}
				>
					<Icon name="warning" size={13} />
					{problems.length === 1 ? `${problems[0]!.file} is not valid` : `${problems.length} workspace files are not valid`}
				</a>
			)}
			{network && (
				<a
					href={href('/settings/access')}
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
					href={href('/procedures')}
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
			{isDemo() && (
				<a href="https://laborchestra.com" target="_blank" rel="noreferrer" data-testid="demo-chip" title="A demo: simulated instruments in your browser, without a server. Open laborchestra.com" aria-label="Simulated demo"
					className="hidden items-center gap-1.5 rounded-md bg-warn/15 px-2 py-1 text-sm text-warn hover:bg-warn/25 lg:inline-flex">
					<Icon name="flask" size={13} />
					<span className="hidden 2xl:inline">Simulated demo</span>
				</a>
			)}
			{isDemo() && (
				<button type="button" data-testid="demo-tour-start" title="A short walk through the demo" className="hidden h-7 items-center rounded-md border border-line px-2 text-sm text-muted hover:bg-hover hover:text-ink lg:inline-flex" onClick={() => window.dispatchEvent(new Event(TOUR_EVENT))}>
					Tour
				</button>
			)}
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
					{
							key: 'status',
							label: `Server: ${connection}`,
							onSelect: () => undefined,
							custom: (
								<span data-testid="connection-menu" className="inline-flex items-center gap-2 text-sm text-muted">
									{isDemo() ? 'Demo' : 'Server'}
									<span className={`inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs ${connection === 'connected' ? 'bg-good/15 text-good' : 'bg-warn/15 text-warn'}`}>
										<span className={`size-1.5 rounded-full ${connection === 'connected' ? 'bg-good' : 'animate-pulse motion-reduce:animate-none bg-warn'}`} />
										{connection}
									</span>
								</span>
							),
						},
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
					...(isDemo() ? [] : [{ key: 'logout', label: 'Sign out', icon: 'logout' as const, testId: 'sign-out', separatorBefore: true, onSelect: logout }]),
				]}
			/>
			{/* the state is the dot on the arrow (amber and pulsing while not connected) and the line in its menu: no chip of its own */}
			<span data-testid="connection" className="sr-only">{connection}</span>
			<ConnectionBanner connection={connection} />
		</header>
	);
}
