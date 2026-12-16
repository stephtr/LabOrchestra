import { useEffect, useState } from 'react';
import { AiAccessPanel } from './AiAccessPanel';
import { InstrumentNetworkPanel } from './InstrumentNetworkPanel';
import { api, DeviceEntry } from './api';
import { EnvironmentsPanel } from './EnvironmentsPanel';
import { EventLogPanel } from './EventLogPanel';
import logoDark from '../../docs/assets/laborchestra-logo-dark.svg';
import logoLight from '../../docs/assets/laborchestra-logo-light.svg';
import { FeedbackDialog } from './FeedbackDialog';
import { Header } from './Header';
import { NetworkPanel } from './NetworkPanel';
import { RecordingsPanel } from './RecordingFolderDialog';
import { RemoteWorkersPanel } from './RemoteWorkersPanel';
import { navigate, usePath, href } from './router';
import { Section } from './Section';
import { SecretsPanel } from './SecretsPanel';
import { isDemo, useStoreFields, useStoreSelect } from './store';
import { Button } from './ui';

/** The tabs of the settings page, in order; the first is the default. The address of a tab is `/settings/<id>`. */
export const SETTINGS_TABS = [
	{ id: 'data', title: 'Data', hint: 'where recordings go, and what the server remembers' },
	{ id: 'access', title: 'Access', hint: 'who can reach this server: other computers, AI assistants, remote workers' },
	{ id: 'python', title: 'Python', hint: 'the environments devices run in, and secrets' },
	{ id: 'about', title: 'About', hint: 'the version, and feedback' },
] as const;
type TabId = (typeof SETTINGS_TABS)[number]['id'];

const tabOf = (path: string): TabId => SETTINGS_TABS.find((t) => path === `/settings/${t.id}`)?.id ?? SETTINGS_TABS[0].id;

/** What is set up once and rarely touched, in tabs. The devices themselves, the services and the drivers are on the Devices page. In the demo the answers are made up (src/demo/server.ts). */
export function SettingsPage() {
	const path = usePath();
	const tab = tabOf(path);
	const { epoch, info } = useStoreFields('epoch', 'info');
	const [entries, setEntries] = useState<Record<string, DeviceEntry>>({}); // for the remote workers: which devices run on another computer
	const [feedback, setFeedback] = useState(false);
	const deviceIds = useStoreSelect((s) => Object.keys(s.devices).sort().join(',')); // only the list of devices, not their states
	useEffect(() => {
		if (tab !== 'access') return;
		void api.listDeviceEntries().then(setEntries, () => undefined);
	}, [tab, epoch, deviceIds]);

	return (
		<>
			<Header />
			<main className="min-h-0 flex-1 overflow-y-auto" style={{ viewTransitionName: 'page-content' }}>
				<div className="mx-auto flex max-w-5xl flex-col gap-6 px-4 py-6">
					<div>
						<h1 className="text-lg font-semibold">Settings</h1>
						<nav role="tablist" aria-label="Settings" className="mt-3 flex gap-1 border-b border-line">
							{SETTINGS_TABS.map((t) => (
								<a
									key={t.id}
									href={href(`/settings/${t.id}`)}
									role="tab"
									aria-selected={t.id === tab}
									data-testid={`settings-tab-${t.id}`}
									title={t.hint}
									className={`-mb-px border-b-2 px-3 py-2 text-sm ${t.id === tab ? 'border-accent text-ink' : 'border-transparent text-muted hover:text-ink'}`}
									onClick={(e) => {
										e.preventDefault();
										navigate(`/settings/${t.id}`);
									}}
								>
									{t.title}
								</a>
							))}
						</nav>
					</div>
					<div role="tabpanel" data-testid={`settings-${tab}`} className="flex flex-col gap-8">
						{tab === 'data' && (
							<>
								<RecordingsPanel />
								<EventLogPanel />
							</>
						)}
						{tab === 'access' && (
							<>
								<NetworkPanel />
								<InstrumentNetworkPanel />
								<AiAccessPanel />
								<RemoteWorkersPanel entries={entries} />
							</>
						)}
						{tab === 'python' && (
							<>
								<EnvironmentsPanel />
								<SecretsPanel />
							</>
						)}
						{tab === 'about' && (
							<Section title="About" description="The version, where it lives, and where to ask.">
								<div className="flex items-center gap-4 px-4 pt-4">
									<img src={logoLight} alt="LabOrchestra" className="h-14 dark:hidden" />
									<img src={logoDark} alt="LabOrchestra" className="hidden h-14 dark:block" />
								</div>
								<dl className="grid grid-cols-[8rem_1fr] gap-x-4 gap-y-2 px-4 py-3 text-sm">
									<dt className="text-muted">Version</dt>
									<dd data-testid="version" className="tabular-nums">{info ? `LabOrchestra ${info.version}` : '…'}</dd>
									<dt className="text-muted">Workspace</dt>
									<dd data-testid="about-workspace" className="break-all font-mono text-xs leading-5">{info?.workspace ?? '…'}</dd>
									<dt className="text-muted">Links</dt>
									<dd className="flex flex-wrap gap-x-4 gap-y-1">
										<a className="text-accent hover:underline" href="https://laborchestra.com/docs" target="_blank" rel="noreferrer">Documentation</a>
										<a className="text-accent hover:underline" href="https://github.com/stephtr/LabOrchestra" target="_blank" rel="noreferrer">Source code</a>
										<a className="text-accent hover:underline" href="https://github.com/stephtr/LabOrchestra/releases" target="_blank" rel="noreferrer">Release notes</a>
									</dd>
									<dt className="text-muted">License</dt>
									<dd>
											Server and dashboard GPL-3.0; SDKs and templates Apache-2.0.{' '}
											<a data-testid="third-party-notices" className="text-accent hover:underline" href={isDemo() ? 'https://github.com/stephtr/LabOrchestra' : '/api/third-party-notices'} target="_blank" rel="noreferrer">Third-party licenses</a>
										</dd>
								</dl>
								<div className="border-t border-line px-4 py-3">
									<Button data-testid="feedback" onClick={() => setFeedback(true)}>Send feedback…</Button>
								</div>
							</Section>
						)}
					</div>
				</div>
			</main>
			{feedback && info && <FeedbackDialog version={info.version} onClose={() => setFeedback(false)} />}
		</>
	);
}
