import { useState } from 'react';
import { OpenFileButtons } from './OpenFileButtons';
import { Button, Dialog, DialogBody, DialogFooter, ErrorText, FormRow, Input } from './ui';
import { api, ScaffoldedPlugin } from './api';

const PASCAL = /^[A-Z][A-Za-z0-9]{0,39}$/;

/** "New plugin": makes a C# project in plugin_src/<Name> (a simulated driver, a README, the editor settings). A plugin is built code, so the dialog says
 *  how to build it; the server loads the result by itself. Needs the .NET SDK on this computer for the build, and a client on the server's computer. */
export function NewPluginDialog({ onClose }: { onClose: () => void }) {
	const [name, setName] = useState('');
	const [error, setError] = useState<string | null>(null);
	const [saving, setSaving] = useState(false);
	const [made, setMade] = useState<ScaffoldedPlugin | null>(null);

	async function create() {
		setError(null);
		if (!PASCAL.test(name)) return setError('The name must be written like a C# class: letters and digits, starting with a capital letter, e.g. CryoController');
		setSaving(true);
		try {
			setMade(await api.scaffoldPlugin(name));
		} catch (e) {
			setError((e as Error).message);
		} finally {
			setSaving(false);
		}
	}

	return (
		<Dialog title={made ? `Plugin “${name}” created` : 'New C# plugin'} testId="new-plugin-dialog" width="max-w-lg" onClose={onClose}>
			{(close) =>
				made ? (
					<div className="flex min-h-0 flex-col" data-testid="new-plugin-done">
						<DialogBody>
							<p className="text-sm text-muted">
								The project is in your workspace, with a simulated driver <code className="font-mono text-ink">{made.driver}</code> as a starting point. Edit
								<code className="font-mono text-ink"> {name}Device.cs</code>, then build it (needs the .NET SDK):
							</p>
							<p className="break-all rounded-md bg-ground p-2.5 font-mono text-xs" data-testid="new-plugin-command">cd "{made.path}" &amp;&amp; dotnet build</p>
							<p className="text-sm text-muted">
								The build writes <code className="font-mono text-ink">{name}.dll</code> into the plugins folder of the workspace; the server loads it as soon as it appears (without a restart), and the driver shows up in the list.
								Then add a device with <b className="text-ink">Add existing…</b> and the driver <code className="font-mono text-ink">{made.driver}</code>. The README in the project folder says how to replace the plugin while the server runs, and how to debug it.
							</p>
							<OpenFileButtons file={`plugin_src/${name}/${name}Device.cs`} />
							<OpenFileButtons file={`plugin_src/${name}/README.md`} compact />
						</DialogBody>
						<DialogFooter>
							<Button variant="primary" onClick={close}>Done</Button>
						</DialogFooter>
					</div>
				) : (
					<form className="flex min-h-0 flex-col" onSubmit={(e) => { e.preventDefault(); void create(); }}>
						<DialogBody>
							<p className="text-sm text-muted">A plugin is a driver written in C# that runs inside the server: for high data rates (oscilloscopes, cameras) or instruments whose vendor library is for .NET. For everything else, a Python device is simpler (<b className="text-ink">New device…</b>).</p>
							<FormRow label="Name" htmlFor="new-plugin-name">
								<Input id="new-plugin-name" data-testid="new-plugin-name" autoFocus value={name} placeholder="e.g. CryoController" onChange={(e) => setName(e.target.value)} />
							</FormRow>
							<p className="text-xs text-faint">The driver gets the name in snake_case (CryoController becomes cryo_controller). Only available in a browser on the computer that runs the server.</p>
							{error && <ErrorText testId="dialog-error">{error}</ErrorText>}
						</DialogBody>
						<DialogFooter>
							<Button type="button" variant="ghost" onClick={close}>Cancel</Button>
							<Button variant="primary" data-testid="create-plugin" disabled={saving}>Create</Button>
						</DialogFooter>
					</form>
				)
			}
		</Dialog>
	);
}
