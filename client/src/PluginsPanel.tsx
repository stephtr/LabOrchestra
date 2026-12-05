import { useEffect, useState } from 'react';
import { api, DeviceFile, DriverInfo, PluginInfo } from './api';
import { NewPluginDialog } from './NewPluginDialog';
import { Section, TABLE } from './Section';
import { Button } from './ui';

/** The C# plugins the server has loaded (drivers that run inside it), and "New plugin…". The list looks again every few seconds: a plugin that
 *  has just been built appears by itself. */
export function PluginsPanel({ onNewPython }: { onNewPython: () => void }) {
	const [plugins, setPlugins] = useState<PluginInfo[] | null>(null);
	const [creating, setCreating] = useState(false);
	const [files, setFiles] = useState<DeviceFile[]>([]);
	const [shipped, setShipped] = useState<{ name: string; doc: string | null }[]>([]);
	const [builtIn, setBuiltIn] = useState<DriverInfo[]>([]);

	useEffect(() => {
		let alive = true;
		const load = () => Promise.all([api.listPlugins(), api.listDeviceFiles(), api.listShippedDrivers(), api.listDrivers()]).then(([r, f, sh, d]) => {
			if (!alive) return;
			setPlugins(r.plugins);
			setFiles(f);
			setShipped(sh);
			setBuiltIn(d.filter((x) => !r.plugins.some((p) => p.drivers.includes(x.driver))));
		}, () => undefined);
		void load();
		const timer = setInterval(() => void load(), 4000);
		return () => { alive = false; clearInterval(timer); };
	}, []);

	return (
		<Section
			title="Drivers"
			testId="plugins"
			description="Everything a device can be made from: your Python files, the Python drivers that come with LabOrchestra, and C# drivers (built in, or plugins that run inside the server: for high data rates and vendor libraries for .NET). Write a new one with the buttons."
			actions={
				<span className="flex gap-2">
					<Button data-testid="new-device" variant="primary" icon="plus" onClick={onNewPython}>New Python driver…</Button>
					<Button data-testid="new-plugin" onClick={() => setCreating(true)}>New C# plugin…</Button>
				</span>
			}
		>
			{plugins ? (
				<table className={TABLE}>
					<thead><tr><th>Driver</th><th>Kind</th><th>Status</th></tr></thead>
					<tbody>
						{files.map((f) => (
							<tr key={`file:${f.file}`}>
								<td className="font-medium">{f.file}</td>
								<td className="text-xs text-muted">Python file of the workspace</td>
								<td className="text-xs text-muted">{f.devices.length > 0 ? `used by ${f.devices.join(', ')}` : 'not used yet'}</td>
							</tr>
						))}
						{shipped.map((d) => (
							<tr key={`shipped:${d.name}`} title={d.doc ?? undefined}>
								<td className="font-medium">{d.name}</td>
								<td className="text-xs text-muted">Python, comes with LabOrchestra</td>
								<td className="text-xs text-muted">updated with LabOrchestra</td>
							</tr>
						))}
						{builtIn.map((d) => (
							<tr key={`csharp:${d.driver}`} title={d.doc ?? undefined}>
								<td className="font-medium">{d.driver}</td>
								<td className="text-xs text-muted">C#, built into the server</td>
								<td className="text-xs text-muted">loaded</td>
							</tr>
						))}
						{plugins.map((p) => (
							<tr key={p.file} data-testid={`plugin-${p.file.split(/[\\/]/).pop()}`}>
								<td className="font-medium">{p.file.split(/[\\/]/).pop()}<span className="ml-2 font-mono text-xs font-normal text-muted">{p.drivers.join(', ')}</span></td>
								<td className="text-xs text-muted">C# plugin</td>
								<td className={`text-xs ${p.problem ? 'text-bad' : 'text-muted'}`}>{p.problem ?? (p.reloadable ? 'loaded, can be replaced while running' : 'loaded')}</td>
							</tr>
						))}
					</tbody>
				</table>
			) : (
				<p className="px-4 py-3 text-sm text-muted">Loading…</p>
			)}
			{creating && <NewPluginDialog onClose={() => setCreating(false)} />}
		</Section>
	);
}
