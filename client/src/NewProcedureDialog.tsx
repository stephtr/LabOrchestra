import { useEffect, useMemo, useState } from 'react';
import { OpenFileButtons } from './OpenFileButtons';
import { Button, Dialog, DialogBody, DialogFooter, ErrorText, FormRow, Input, Select } from './ui';
import { api, ScaffoldedProcedure, TemplateInfo } from './api';
import { useStoreSelect } from './store';

const SNAKE = /^[a-z][a-z0-9]*(_[a-z0-9]+)*$/;

/** The actions of the running devices that a parameter scan can step: those with a number parameter. Keyed "device action". */
function useScannable(): { device: string; actions: string[] }[] {
	const key = useStoreSelect((s) =>
		Object.entries(s.devices)
			.filter(([, d]) => d.schema && d.kind !== 'service' && d.schema.kind !== 'service')
			.map(([id, d]) => `${id}:${(d.schema?.actions ?? []).filter((a) => a.params.some((p) => p.type === 'float' || p.type === 'int')).map((a) => a.name).join(',')}`)
			.sort()
			.join(';'),
	);
	return useMemo(() => key.split(';').filter(Boolean).map((entry) => {
		const [device = '', actions] = entry.split(':');
		return { device, actions: actions ? actions.split(',') : [] };
	}).filter((d) => d.actions.length > 0), [key]);
}

/** "New procedure": the server writes procedures/<name>.py from a template; the parameter scan is filled in for one action of a device. */
export function NewProcedureDialog({ onClose }: { onClose: () => void }) {
	const [templates, setTemplates] = useState<TemplateInfo[]>([]);
	const [template, setTemplate] = useState('blank');
	const [name, setName] = useState('');
	const scannable = useScannable();
	const [device, setDevice] = useState('');
	const [action, setAction] = useState('');
	const [error, setError] = useState<string | null>(null);
	const [made, setMade] = useState<ScaffoldedProcedure | null>(null);
	const needsAction = templates.find((t) => t.id === template)?.needs === 'action';
	const actions = scannable.find((d) => d.device === device)?.actions ?? [];

	useEffect(() => {
		void api.listProcedureTemplates().then(setTemplates, (e: Error) => setError(e.message));
	}, []);
	useEffect(() => {
		if (!scannable.some((d) => d.device === device)) setDevice(scannable[0]?.device ?? '');
	}, [scannable, device]);
	useEffect(() => {
		if (!actions.includes(action)) setAction(actions.find((a) => a.startsWith('set_')) ?? actions[0] ?? '');
	}, [actions, action]);

	async function create() {
		setError(null);
		if (!SNAKE.test(name)) return setError('The name must be snake_case: lowercase letters, digits and underscores, e.g. detuning_scan');
		if (needsAction && (!device || !action)) return setError('Choose the device and the action the scan steps');
		try {
			setMade(await api.scaffoldProcedure(template, name, needsAction ? device : null, needsAction ? action : null));
		} catch (e) {
			setError((e as Error).message);
		}
	}

	return (
		<Dialog title={made ? `Procedure “${made.procedure}” created` : 'New procedure'} testId="new-procedure-dialog" width="max-w-lg" onClose={onClose}>
			{(close) =>
				made ? (
					<div className="flex min-h-0 flex-col" data-testid="new-procedure-done">
						<DialogBody>
							<p className="text-sm text-muted">
								It is in the list of procedures now. Every time you save the file, the next run uses what you saved; a mistake shows in the list.
							</p>
							<p className="break-all rounded-md bg-ground p-2.5 font-mono text-xs" data-testid="new-procedure-path">{made.path}</p>
							<OpenFileButtons file={made.file} />
						</DialogBody>
						<DialogFooter>
							<Button variant="primary" onClick={close}>Done</Button>
						</DialogFooter>
					</div>
				) : (
					<form className="flex min-h-0 flex-col" onSubmit={(e) => { e.preventDefault(); void create(); }}>
						<DialogBody>
							<fieldset className="flex flex-col gap-1.5" aria-label="Kind of procedure">
								{templates.map((t) => (
									<label key={t.id} className={`flex cursor-pointer items-start gap-3 rounded-lg border p-3 text-sm ${template === t.id ? 'border-accent bg-accent/10' : 'border-line hover:bg-raised'}`}>
										<input type="radio" name="procedure-template" data-testid={`procedure-template-${t.id}`} className="mt-0.5" checked={template === t.id} onChange={() => setTemplate(t.id)} />
										<span>
											<span className="font-medium">{t.title}</span>
											{t.source === 'workspace' && <span className="ml-2 rounded bg-raised px-1.5 text-xs text-muted">your template</span>}
											<span className="block text-xs text-muted">{t.description}</span>
										</span>
									</label>
								))}
							</fieldset>
							{needsAction && (scannable.length === 0 ? (
								<p className="text-sm text-muted" data-testid="no-scannable">No running device has an action with a number to step through.</p>
							) : (
								<>
									<FormRow label="Device" htmlFor="new-procedure-device">
										<Select id="new-procedure-device" data-testid="new-procedure-device" value={device} onChange={(e) => setDevice(e.target.value)}>
											{scannable.map((d) => <option key={d.device} value={d.device}>{d.device}</option>)}
										</Select>
									</FormRow>
									<FormRow label="Action it steps" htmlFor="new-procedure-action">
										<Select id="new-procedure-action" data-testid="new-procedure-action" value={action} onChange={(e) => setAction(e.target.value)}>
											{actions.map((a) => <option key={a} value={a}>{a}</option>)}
										</Select>
									</FormRow>
								</>
							))}
							<FormRow label="Name" htmlFor="new-procedure-name">
								<Input id="new-procedure-name" data-testid="new-procedure-name" autoFocus value={name} placeholder="e.g. detuning_scan" onChange={(e) => setName(e.target.value)} />
							</FormRow>
							{error && <ErrorText testId="dialog-error">{error}</ErrorText>}
						</DialogBody>
						<DialogFooter>
							<Button type="button" variant="ghost" onClick={close}>Cancel</Button>
							<Button variant="primary" data-testid="create-procedure" disabled={templates.length === 0 || (needsAction && scannable.length === 0)}>Create</Button>
						</DialogFooter>
					</form>
				)
			}
		</Dialog>
	);
}
