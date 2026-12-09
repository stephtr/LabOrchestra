import { useEffect, useState } from 'react';
import { api, DeviceEntry } from './api';
import { FeedbackDialog } from './FeedbackDialog';
import { DeviceDialog } from './DeviceDialog';
import { NewDeviceDialog } from './NewDeviceDialog';
import { EnvironmentsPanel } from './EnvironmentsPanel';
import { AiAccessPanel } from './AiAccessPanel';
import { NetworkPanel } from './NetworkPanel';
import { PluginsPanel } from './PluginsPanel';
import { EventLogPanel } from './EventLogPanel';
import { RecordingsPanel } from './RecordingFolderDialog';
import { RemoteWorkersPanel } from './RemoteWorkersPanel';
import { SecretsPanel } from './SecretsPanel';
import { Header } from './Header';
import { Section, TABLE } from './Section';
import { Button, ErrorText, IconButton, MenuButton, StatusBadge } from './ui';
import { isService, useStoreFields } from './store';

/** Add, change, restart and remove the devices of the workspace (devices.json), and manage secrets. */
export function DevicesPage() {
	const { devices, epoch, info } = useStoreFields('devices', 'epoch', 'info');
	const [feedback, setFeedback] = useState(false);
	const [entries, setEntries] = useState<Record<string, DeviceEntry>>({});
	const [dialog, setDialog] = useState<{ id: string | null } | null>(null);
	const [creating, setCreating] = useState<'device' | 'service' | null>(null);
	const [error, setError] = useState<string | null>(null);
	const ids = Object.keys(devices).sort();

	useEffect(() => {
		void api.listDeviceEntries().then((loaded) => { setEntries(loaded); setError(null); }, (e: Error) => setError(e.message));
	}, [ids.join(','), epoch]); // eslint-disable-line react-hooks/exhaustive-deps
	const sourceOf = (id: string) => (entries[id]?.package ? `package: ${entries[id]!.package}${entries[id]!.entry ? ` (${entries[id]!.entry})` : ''}` : entries[id]?.driver ? `driver: ${entries[id]!.driver}` : entries[id]?.remote ? 'remote worker' : (entries[id]?.file ?? ''));

	async function run(action: Promise<unknown>) {
		try {
			setError(null);
			await action;
		} catch (e) {
			setError((e as Error).message);
		}
	}

	const deviceIds = ids.filter((id) => !isService(devices[id]));
	const serviceIds = ids.filter((id) => isService(devices[id]));

	// a function that is called, not a component: a component made inside another is a new one at every render and would be mounted again each time
	const renderTable = (ids: string[], empty: string) => (
		<>
			<table className={TABLE}>
							<thead>
								<tr><th>Name</th><th>Status</th><th>Source</th><th /></tr>
							</thead>
							<tbody>
								{ids.map((id) => {
									const info = devices[id]!;
									return (
										<tr key={id} data-testid={`row-${id}`}>
											<td>
												<div className="font-medium">{id}</div>
												<div className="text-xs text-faint">{info.schema?.class ?? ''}</div>
											</td>
											<td>
												<StatusBadge status={info.status} testId={`row-status-${id}`} title={info.error ?? undefined} />
												{info.changed && !info.file_missing && <div data-testid={`row-changed-${id}`} className="text-xs text-accent">file changed</div>}
												{info.file_missing && <div data-testid={`row-missing-${id}`} className="text-xs text-warn" title="The file was removed or renamed. The device runs on what it had loaded and will not start again until the file is back or the device points to another file.">file missing</div>}
												{info.in_editor && <div data-testid={`row-in-editor-${id}`} className="text-xs text-accent">running in an editor</div>}
												{info.error && <div className="max-w-64 truncate text-xs text-bad" title={info.error}>{info.error.split('\n').filter(Boolean).at(-1)}</div>}
											</td>
											<td className="break-all font-mono text-xs text-muted">{sourceOf(id)}</td>
											<td>
												<div className="flex items-center justify-end">
													{/* what is needed often is a button (stop or start, restart); the rest is under the dots */}
													{info.status === 'stopped' ? (
														<IconButton icon="play" label={`Start ${id}`} data-testid={`start-${id}`} onClick={() => void run(api.startDevice(id))} />
													) : (
														<IconButton icon="stop" label={`Stop ${id}`} data-testid={`stop-${id}`} onClick={() => void run(api.stopDevice(id))} />
													)}
													<IconButton icon="restart" label={`Restart ${id}`} data-testid={`restart-${id}`} disabled={info.status === 'stopped'} onClick={() => void run(api.restartDevice(id))} />
													<MenuButton
														label={`More for ${id}`}
														testId={`more-${id}`}
														menu={[
															{ key: 'edit', label: 'Change…', icon: 'edit', testId: `edit-${id}`, onSelect: () => setDialog({ id }) },
															...(entries[id]?.file ? [
																{ key: 'editor', label: 'Open in editor', icon: 'code' as const, testId: `open-editor-${entries[id]!.file}`, onSelect: () => void run(api.openFile(entries[id]!.file!, 'editor')) },
																{ key: 'folder', label: 'Show in folder', icon: 'folder' as const, testId: `open-folder-${entries[id]!.file}`, onSelect: () => void run(api.openFile(entries[id]!.file!, 'folder')) },
															] : []),
															{
																key: 'remove', label: 'Remove…', icon: 'trash', danger: true, separatorBefore: true, testId: `remove-${id}`,
																onSelect: () => { if (window.confirm(`Remove the device "${id}" from devices.json? Its saved settings stay.`)) void run(api.removeDevice(id)); },
															},
														]}
													/>
												</div>
											</td>
										</tr>
									);
								})}
							</tbody>
						</table>
						{ids.length === 0 && <p className="border-t border-line px-4 py-8 text-center text-sm text-muted">{empty}</p>}
		</>
	);

	return (
		<>
			<Header />
			<main className="min-h-0 flex-1 overflow-y-auto" style={{ viewTransitionName: 'page-content' }}>
				<div className="mx-auto flex max-w-5xl flex-col gap-8 px-4 py-6">
					{error && <ErrorText>{error}</ErrorText>}
					<Section
						title="Devices"
						description="Instruments and the like: what the dashboards show."
						actions={<Button data-testid="add-device" variant="primary" icon="plus" onClick={() => setDialog({ id: null })}>Add device…</Button>}
					>
						{renderTable(deviceIds, "No devices yet. Start with “Add device…” (a driver or a file you have), or write a new driver under “Drivers” below.")}
					</Section>
					<Section
						title="Background services"
						testId="services"
						description="Tasks that run all the time and watch or do things, such as an uploader or a notifier. They are devices without hardware: kept off the dashboards, and restarted by themselves when their file changes."
						actions={<Button data-testid="new-service" onClick={() => setCreating('service')}>New service…</Button>}
					>
						{renderTable(serviceIds, "No services yet. “New service…” makes one from a template.")}
					</Section>
					<PluginsPanel onNewPython={() => setCreating('device')} />
					<RecordingsPanel />
					<EventLogPanel />
					<NetworkPanel />
					<AiAccessPanel />
					<RemoteWorkersPanel entries={entries} />
					<EnvironmentsPanel />
					<SecretsPanel />
					{info && <p className="text-center text-xs text-faint"><span data-testid="version">LabOrchestra {info.version}</span> · <button type="button" data-testid="feedback" className="hover:text-accent hover:underline" onClick={() => setFeedback(true)}>Send feedback</button></p>}
				</div>
			</main>
			{feedback && info && <FeedbackDialog version={info.version} onClose={() => setFeedback(false)} />}
			{creating && <NewDeviceDialog key={creating} kind={creating} onClose={() => setCreating(null)} />}
			{dialog && <DeviceDialog key={dialog.id ?? '+'} deviceId={dialog.id} onClose={() => setDialog(null)} onNewPython={() => { setDialog(null); setCreating('device'); }} />}
		</>
	);
}
