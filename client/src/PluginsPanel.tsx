import { useEffect, useState } from 'react';
import { api, PluginInfo } from './api';
import { NewPluginDialog } from './NewPluginDialog';
import { Section, TABLE } from './Section';
import { Button } from './ui';

/** The C# plugins the server has loaded (drivers that run inside it), and "New plugin…". The list looks again every few seconds: a plugin that
 *  has just been built appears by itself. */
export function PluginsPanel({ onNewPython }: { onNewPython: () => void }) {
	const [plugins, setPlugins] = useState<PluginInfo[] | null>(null);
	const [creating, setCreating] = useState(false);

	useEffect(() => {
		let alive = true;
		const load = () => api.listPlugins().then((r) => alive && setPlugins(r.plugins), () => undefined);
		void load();
		const timer = setInterval(() => void load(), 4000);
		return () => { alive = false; clearInterval(timer); };
	}, []);

	return (
		<Section
			title="Drivers"
			testId="plugins"
			description="Write a new driver: a Python file (simple, runs in its own process) or a C# plugin (runs inside the server: for high data rates and vendor libraries for .NET; built code that the server loads as soon as it appears). The list shows the loaded C# plugins."
			actions={
				<span className="flex gap-2">
					<Button data-testid="new-device" variant="primary" icon="plus" onClick={onNewPython}>New Python driver…</Button>
					<Button data-testid="new-plugin" onClick={() => setCreating(true)}>New C# plugin…</Button>
				</span>
			}
		>
			{plugins && plugins.length > 0 ? (
				<table className={TABLE}>
					<thead><tr><th>Plugin</th><th>Drivers</th><th>Status</th></tr></thead>
					<tbody>
						{plugins.map((p) => (
							<tr key={p.file} data-testid={`plugin-${p.file.split(/[\\/]/).pop()}`}>
								<td className="font-medium">{p.file.split(/[\\/]/).pop()}</td>
								<td className="font-mono text-xs">{p.drivers.join(', ')}</td>
								<td className={`text-xs ${p.problem ? 'text-bad' : 'text-muted'}`}>{p.problem ?? (p.reloadable ? 'loaded, can be replaced while running' : 'loaded')}</td>
							</tr>
						))}
					</tbody>
				</table>
			) : (
				<p className="px-4 py-3 text-sm text-muted">{plugins ? '“New C# plugin…” makes a project for one. Built plugins in the plugins folder of the workspace appear here.' : 'Loading…'}</p>
			)}
			{creating && <NewPluginDialog onClose={() => setCreating(false)} />}
		</Section>
	);
}
