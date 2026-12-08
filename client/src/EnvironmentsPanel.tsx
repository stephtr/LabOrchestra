import { useEffect, useState } from 'react';
import { api, EnvironmentInfo } from './api';
import { Section, TABLE } from './Section';
import { useStoreFields } from './store';
import { Button } from './ui';

const isNewEnough = (version: string) => {
	const [major = 0, minor = 0] = version.split('.').map(Number);
	return major > 3 || (major === 3 && minor >= 11);
};

/** The Python environments on disk (one per set of dependencies, shared by devices that need the same) and their clean-up. */
export function EnvironmentsPanel() {
	const [environments, setEnvironments] = useState<EnvironmentInfo[] | null>(null);
	const [message, setMessage] = useState<string | null>(null);
	/** True when the computer has no Python that environments can be made with (3.11 or newer). */
	const [noPython, setNoPython] = useState(false);
	const [downloading, setDownloading] = useState(false);

	const { epoch } = useStoreFields('epoch');
	const refresh = () => api.listEnvironments().then(setEnvironments, (e: Error) => setMessage(e.message));
	const lookForPython = () => api.listPythons().then((pythons) => setNoPython(!pythons.some((p) => isNewEnough(p.version))), () => undefined);
	useEffect(() => { setMessage(null); void refresh(); void lookForPython(); }, [epoch]); // eslint-disable-line react-hooks/exhaustive-deps

	async function download() {
		setDownloading(true);
		try {
			await api.installPython();
			setMessage('Python was downloaded.');
			await lookForPython();
		} catch (e) {
			setMessage((e as Error).message);
		} finally {
			setDownloading(false);
		}
	}

	async function cleanUp(days: number) {
		try {
			const removed = await api.cleanupEnvironments(days);
			setMessage(removed.length === 0 ? 'Nothing to remove.' : `Removed ${removed.length} environment(s), ${removed.reduce((s, e) => s + e.size_mb, 0).toFixed(0)} MB.`);
			await refresh();
		} catch (e) {
			setMessage((e as Error).message);
		}
	}

	return (
		<Section
			testId="environments"
			title="Python environments"
			description="One per set of dependencies. Old ones stay for a while, for going back."
			actions={
				<span className="flex items-center gap-2">
					{message && <span role="status" className="text-xs text-muted">{message}</span>}
					<Button variant="ghost" data-testid="env-cleanup" onClick={() => void cleanUp(30)}>Remove unused for 30 days</Button>
					<Button variant="ghost" onClick={() => void cleanUp(0)}>Remove all unused</Button>
				</span>
			}
		>
			{noPython && (
				<div data-testid="no-python" className="flex flex-wrap items-center gap-3 border-b border-line bg-warn/10 px-4 py-3 text-sm">
					<span className="min-w-0 flex-1">No Python 3.11 or newer was found on the server’s computer. Python devices and procedures need one: install it yourself, or let LabOrchestra download it (about 30 MB, for this user account).</span>
					<Button data-testid="download-python" disabled={downloading} onClick={() => void download()}>{downloading ? 'Downloading…' : 'Download Python'}</Button>
				</div>
			)}
			{(environments ?? []).length > 0 && (
				<table className={TABLE}>
					<thead>
						<tr><th>Used by</th><th>Packages</th><th>Python</th><th>Size</th><th>Last used</th><th>Key</th></tr>
					</thead>
					<tbody>
						{(environments ?? []).map((e) => (
							<tr key={e.key} data-testid={`env-${e.key}`}>
								<td>{e.used_by.join(', ') || <span className="text-faint">unused</span>}</td>
								<td className="break-all text-muted">{e.dependencies.join(', ') || 'none'}</td>
								<td className="text-muted">{e.python ?? 'any'}</td>
								<td className="whitespace-nowrap tabular-nums text-muted">{e.size_mb.toFixed(0)} MB</td>
								<td className="whitespace-nowrap text-muted">{new Date(e.last_used * 1000).toLocaleDateString()}</td>
								<td className="font-mono text-xs text-faint">{e.key}</td>
							</tr>
						))}
					</tbody>
				</table>
			)}
			{environments?.length === 0 && <p className="px-4 py-4 text-sm text-muted">No environments yet.</p>}
		</Section>
	);
}
