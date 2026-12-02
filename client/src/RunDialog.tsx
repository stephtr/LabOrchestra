import { useState } from 'react';
import { api, Preset } from './api';
import { buildParams, FormValues, initialValues, Procedure, ProcedureParam, presetValues } from './procedureForm';
import { presetId } from './presets';
import type { RunInfo } from './store';
import { Button, Dialog, DialogBody, DialogFooter, ErrorText, FormRow, Input } from './ui';

function ParamField({ param, value, error, onChange }: { param: ProcedureParam; value: string | boolean; error?: string; onChange: (v: string | boolean) => void }) {
	const id = `param-${param.name}`;
	if (param.type === 'bool')
		return (
			<label className="flex items-center gap-2 text-sm" data-testid={id}>
				<input type="checkbox" className="size-4" checked={value === true} onChange={(e) => onChange(e.target.checked)} />
				<span className="font-mono text-xs">{param.name}</span>
				{param.doc && <span className="text-xs text-faint">{param.doc}</span>}
			</label>
		);
	const hint = param.doc ?? (param.type === 'list' ? 'a list, separated by commas' : param.type === 'json' ? 'JSON' : undefined);
	return (
		<FormRow label={<>{param.name}{param.required && <span className="text-bad" title="required"> *</span>}</>} htmlFor={id} hint={hint} error={error && `${param.name} ${error}`} mono>
			{param.type === 'json' ? (
				<textarea id={id} data-testid={id} rows={3} className="rounded-md border border-line bg-field px-2.5 py-1.5 font-mono text-sm" value={String(value)} onChange={(e) => onChange(e.target.value)} />
			) : (
				<Input id={id} data-testid={id} className={param.type === 'str' ? '' : 'tabular-nums'} placeholder={param.required ? 'required' : ''} value={String(value)} onChange={(e) => onChange(e.target.value)} />
			)}
		</FormRow>
	);
}

/** The form that the procedure's signature makes, and the start of a run; also saves what is filled in as a preset. With a preset, the form
 *  starts with its values. */
export function RunDialog({ procedure, preset, busy, onStarted, onClose }: { procedure: Procedure; preset?: Preset; busy: string | null; onStarted: (run: RunInfo) => void; onClose: () => void }) {
	const [values, setValues] = useState<FormValues>(() => ({ ...initialValues(procedure.params), ...(preset ? presetValues(procedure.params, preset.params) : {}) }));
	const [errors, setErrors] = useState<Record<string, string>>({});
	const [failure, setFailure] = useState<string | null>(null);
	const [starting, setStarting] = useState(false);
	const [title, setTitle] = useState<string | null>(null); // not null: the preset is being named
	const [saved, setSaved] = useState<string | null>(null);

	async function start(close: () => void) {
		const built = buildParams(procedure.params, values);
		setErrors(built.errors);
		if (Object.keys(built.errors).length > 0) return;
		setStarting(true);
		setFailure(null);
		try {
			onStarted(preset ? await api.runPreset(preset.id, built.params) : await api.startProcedure(procedure.name, built.params));
			close();
		} catch (e) {
			setFailure((e as Error).message);
		} finally {
			setStarting(false);
		}
	}

	async function savePreset() {
		// a preset may leave required parameters open: they are asked when it is started
		const built = buildParams(procedure.params.map((p) => ({ ...p, required: false })), values);
		setErrors(built.errors);
		if (Object.keys(built.errors).length > 0) return;
		// what equals the procedure's default is not saved: it follows the procedure
		const defaults = initialValues(procedure.params);
		const parameters = Object.fromEntries(Object.entries(built.params).filter(([name]) => values[name] !== defaults[name]));
		const name = title!.trim();
		const id = presetId(name);
		if (!id) return setFailure('Give the preset a name with letters or digits.');
		try {
			const existing = (await api.listPresets()).presets.find((p) => p.id === id);
			if (existing && !window.confirm(`Replace the preset “${existing.title}”?`)) return;
			await api.savePreset(id, name, procedure.name, parameters);
			setSaved(name);
			setTitle(null);
			setFailure(null);
		} catch (e) {
			setFailure((e as Error).message);
		}
	}

	return (
		<Dialog title={preset?.title ?? procedure.title} testId="run-dialog" onClose={onClose}>
			{(close) => (
				<form className="flex min-h-0 flex-col" onSubmit={(e) => { e.preventDefault(); void (title === null ? start(close) : savePreset()); }}>
					<DialogBody>
						{procedure.doc && <p className="whitespace-pre-wrap text-sm text-muted">{procedure.doc}</p>}
						{procedure.devices.length > 0 && (
							<p className="text-xs text-faint">
								Uses <span className="font-mono">{procedure.devices.join(', ')}</span>; no other procedure can use {procedure.devices.length > 1 ? 'them' : 'it'} while this one runs.
							</p>
						)}
						{busy && <ErrorText testId="busy">{busy}</ErrorText>}
						{procedure.params.length === 0 && <p className="text-sm text-faint">This procedure has no parameters.</p>}
						<div className="flex flex-col gap-3">
							{procedure.params.map((p) => (
								<ParamField key={p.name} param={p} value={values[p.name] ?? ''} error={errors[p.name]} onChange={(v) => { setValues({ ...values, [p.name]: v }); setSaved(null); }} />
							))}
						</div>
						{failure && <ErrorText testId="dialog-error">{failure}</ErrorText>}
						{saved && <p role="status" data-testid="preset-saved" className="text-sm text-good">Saved as the preset “{saved}”. It is in the arrow menu of a Procedure widget.</p>}
					</DialogBody>
					<DialogFooter>
						{title === null ? (
							<>
								<Button type="button" variant="ghost" data-testid="save-as-preset" className="mr-auto" title="Keep these values to start them with one click" onClick={() => setTitle(preset && !preset.builtin ? preset.title : '')}>Save as preset…</Button>
								<Button type="button" variant="ghost" onClick={close}>{saved ? 'Close' : 'Cancel'}</Button>
								<Button variant="primary" icon="play" data-testid="start-run" disabled={starting}>Start</Button>
							</>
						) : (
							<>
								<Input autoFocus aria-label="Name of the preset" data-testid="preset-title" placeholder="Name of the preset" className="mr-auto min-w-0 flex-1" value={title} onChange={(e) => setTitle(e.target.value)} />
								<Button type="button" variant="ghost" onClick={() => setTitle(null)}>Back</Button>
								<Button variant="primary" data-testid="preset-save" disabled={!title.trim()}>Save preset</Button>
							</>
						)}
					</DialogFooter>
				</form>
			)}
		</Dialog>
	);
}
