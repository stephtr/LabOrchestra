import { useEffect, useState } from 'react';
import { api, DeviceEntry } from './api';
import { CopyForAi, copyText, deviceReport } from './CopyForAi';
import { DeviceDialog } from './DeviceDialog';
import { NewDeviceDialog } from './NewDeviceDialog';
import { PluginsPanel } from './PluginsPanel';
import { Header } from './Header';
import { Section, TABLE } from './Section';
import { InstrumentNetworkSection } from './InstrumentNetworkSection';
import { Button, Dialog, DialogBody, DialogFooter, ErrorText, Icon, IconButton, MenuButton, StatusBadge } from './ui';
import { isService, useStoreFields } from './store';

/** Add, change, restart and remove the devices, services and drivers of the workspace (devices.json). What is set up once (recordings, network, Python, secrets) is on the settings page. */
export function DevicesPage() {
	const { devices, epoch, info } = useStoreFields('devices', 'epoch', 'info');
	const problems = info?.workspace_problems ?? [];
	const [entries, setEntries] = useState<Record<string, DeviceEntry>>({});
	const [dialog, setDialog] = useState<{ id: string | null; copyOf?: string } | null>(null);
	const [creating, setCreating] = useState<'device' | 'service' | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [improving, setImproving] = useState<string | null>(null);
	const [needing, setNeeding] = useState<string | null>(null);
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
												{(info.schema?.improvements?.length ?? 0) > 0 && !entries[id]?.driver && !entries[id]?.file?.startsWith('shipped:') && (
													<button
														type="button"
														data-testid={`row-improvements-${id}`}
														className="block text-left text-xs text-faint underline decoration-dotted underline-offset-2 hover:text-ink"
														title="Newer LabOrchestra versions offer things this file does not use yet. Click to see what and how to apply it."
														onClick={() => setImproving(id)}
													>
														{info.schema!.improvements!.length === 1 ? '1 improvement possible' : `${info.schema!.improvements!.length} improvements possible`}
													</button>
												)}
												{(info.missing_packages?.length ?? 0) > 0 && (
													<button
														type="button"
														data-testid={`row-missing-packages-${id}`}
														className="block text-left text-xs text-warn underline decoration-dotted underline-offset-2 hover:text-ink"
														title="A library the device needs could not be installed. Click to see where to put it."
														onClick={() => setNeeding(id)}
													>
														needs {info.missing_packages!.join(', ')}
													</button>
												)}
												{info.resources?.high_memory && (
													<div data-testid={`row-memory-${id}`} className="flex items-center gap-1 text-xs text-warn"
														title={`The worker uses ${(info.resources.memory_mb / 1024).toFixed(1)} GB of memory. If it keeps growing, something in the device's code holds on to data (a list that is never emptied, a cache). Nothing is stopped.`}>
														<Icon name="chip" size={12} />{info.resources.memory_mb >= 10240 ? Math.round(info.resources.memory_mb / 1024) : (info.resources.memory_mb / 1024).toFixed(1)} GB
													</div>
												)}
												{info.resources?.high_cpu && (
													<div data-testid={`row-cpu-${id}`} className="flex items-center gap-1 text-xs text-warn"
														title={`The worker keeps ${Math.round(info.resources.cpu_cores * 100)} % of a processor core busy (${(info.resources.cpu_share * 100).toFixed(0)} % of this computer's processor). A loop in run() without a pause (self.sleep) does that. Nothing is stopped.`}>
														<Icon name="chip" size={12} />{(info.resources.cpu_share * 100).toFixed(0)} % CPU
													</div>
												)}
												{info.in_editor && <div data-testid={`row-in-editor-${id}`} className="text-xs text-accent">running in an editor</div>}
												{info.error && <div className="max-w-64 truncate text-xs text-bad" title={info.error}>{info.error.split('\n').filter(Boolean).at(-1)}</div>}
												{/* between two attempts the status is "starting": the last error stays readable and copyable until the device is ready */}
												{!info.error && info.last_error && (
													<div data-testid={`row-last-error-${id}`} className="max-w-64 truncate text-xs text-bad/80" title={info.last_error}>
														Last attempt: {info.last_error.split('\n').filter(Boolean).at(-1)}
													</div>
												)}
												{(info.error || info.last_error) && <CopyForAi testId={`copy-ai-${id}`} className="-ml-1" report={() => deviceReport(id, info, entries[id])} />}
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
															...(entries[id] ? [{ key: 'duplicate', label: 'Duplicate…', icon: 'copy' as const, testId: `duplicate-${id}`, onSelect: () => setDialog({ id: null, copyOf: id }) }] : []),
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
					{problems.length > 0 && (
						<div role="alert" data-testid="workspace-problems" className="flex flex-col gap-1.5 rounded-md bg-bad/10 px-3 py-2 text-sm text-bad">
							{problems.map((p) => (
								<p key={p.file} className="whitespace-pre-wrap break-words"><span className="font-medium">{p.file}</span> is not valid: {p.message}</p>
							))}
							<p className="text-xs">The server leaves {problems.length === 1 ? 'the file' : 'these files'} as {problems.length === 1 ? 'it is' : 'they are'} and does not write {problems.length === 1 ? 'it' : 'them'} until {problems.length === 1 ? 'it is' : 'they are'} fixed by hand; what was loaded before keeps running.</p>
						</div>
					)}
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
					<InstrumentNetworkSection />
					<PluginsPanel onNewPython={() => setCreating('device')} />
				</div>
			</main>
			{improving && devices[improving] && <ImprovementsDialog id={improving} reasons={(devices[improving]!.schema?.improvements ?? []).map((i) => i.reason)} onClose={() => setImproving(null)} />}
			{needing && devices[needing] && <MissingPackagesDialog id={needing} packages={devices[needing]!.missing_packages ?? []} onClose={() => setNeeding(null)} />}
			{creating && <NewDeviceDialog key={creating} kind={creating} onClose={() => setCreating(null)} />}
			{dialog && <DeviceDialog key={dialog.id ?? dialog.copyOf ?? '+'} deviceId={dialog.id} copyOf={dialog.copyOf} takenIds={ids} onClose={() => setDialog(null)} onEdit={(id) => setDialog({ id })} onNewPython={() => { setDialog(null); setCreating('device'); }} />}
		</>
	);
}

const IMPROVE_PROMPT = (id: string) => `Please apply the improvements for the device "${id}" listed in .laborchestra/improvements.md of this workspace (skill laborchestra-improve): change only that device's file, restart the device to check it, and tell me what you changed.`;

/** What an "improvement possible" note is, and what to do with it: nothing is applied by the server, the file works as it is. */
/** A dependency of the device that no index has: usually a library that comes with the instrument's software. It goes into the workspace's vendor folder,
 * which every environment looks into; the device then starts with it. */
function MissingPackagesDialog({ id, packages, onClose }: { id: string; packages: string[]; onClose: () => void }) {
	const { info } = useStoreFields('info');
	const [error, setError] = useState<string | null>(null);
	const workspace = info?.workspace ?? '';
	const folder = workspace ? `${workspace}${workspace.includes('\\') ? '\\' : '/'}vendor` : 'vendor';
	const names = packages.join(', ');
	return (
		<Dialog title={`${id} needs ${names}`} testId="missing-packages-dialog" onClose={onClose}>
			{(close) => (
				<>
					<DialogBody>
						<p className="text-sm text-muted">
							The device&apos;s file names <code>{names}</code> as a dependency, but {packages.length === 1 ? 'it is' : 'they are'} not on PyPI under this name. Libraries like this usually come with the instrument&apos;s software (in its installation folder, as a <code>.whl</code>, a <code>.zip</code> or <code>.tar.gz</code>, or a folder with <code>setup.py</code>).
						</p>
						<p className="text-sm text-muted">Put the file into the vendor folder of the workspace:</p>
						<p className="break-all rounded-md bg-field px-2 py-1.5 font-mono text-xs" data-testid="missing-packages-folder">{folder}</p>
						<p className="text-sm text-muted">
							A folder with <code>setup.py</code> or <code>pyproject.toml</code> becomes a wheel there with <code className="break-all">uv build --wheel --out-dir &quot;{folder}&quot; &lt;its folder&gt;</code>. Then try again: the device builds its environment with the library. Check that the vendor&apos;s licence allows keeping the file in your repository.
						</p>
						{error && <ErrorText>{error}</ErrorText>}
					</DialogBody>
					<DialogFooter>
						<Button data-testid="missing-packages-show" onClick={() => void api.openFile('vendor', 'folder').then(() => setError(null), (e: Error) => setError(e.message))}>Show folder</Button>
						<Button data-testid="missing-packages-retry" onClick={() => void api.restartDevice(id).then(close, (e: Error) => setError(e.message))}>Try again</Button>
						<Button variant="primary" onClick={close}>Close</Button>
					</DialogFooter>
				</>
			)}
		</Dialog>
	);
}

function ImprovementsDialog({ id, reasons, onClose }: { id: string; reasons: string[]; onClose: () => void }) {
	const [copied, setCopied] = useState(false);
	return (
		<Dialog title={`Improvements for ${id}`} testId="improvements-dialog" onClose={onClose}>
			{(close) => (
				<>
					<DialogBody>
						<p className="text-sm text-muted">This LabOrchestra version offers something that the device&apos;s file does not use yet. The file works as it is and nothing is changed by itself.</p>
						<ul className="list-disc space-y-1 pl-5 text-sm">{reasons.map((r) => <li key={r}>{r}</li>)}</ul>
						<p className="text-sm text-muted">To apply them, ask a coding agent such as Claude Code in the workspace folder. The details are in <code>.laborchestra/improvements.md</code> of the workspace.</p>
					</DialogBody>
					<DialogFooter>
						<Button data-testid="improvements-copy" onClick={() => void copyText(IMPROVE_PROMPT(id)).then(() => setCopied(true))}>{copied ? 'Copied' : 'Copy request for a coding agent'}</Button>
						<Button variant="primary" onClick={close}>Close</Button>
					</DialogFooter>
				</>
			)}
		</Dialog>
	);
}
