import { useRef, useState } from 'react';
import { formatSI, parseSI } from './format';
import { buildProps, initialValues, PropSpec, Values } from './settings';
import type { WidgetInstance } from './layout';
import { Button, Checkbox, Dialog, DialogBody, DialogFooter, Field, FormRow, Input, Select } from './ui';

/** The settings of one widget instance: what the widget declares (`props` of its definition or `meta`). A widget without any has no dialog. */
export function WidgetSettingsDialog({ instance, title, specs, onSave, onPreview, onClose }: {
	instance: WidgetInstance;
	title: string;
	specs: PropSpec[];
	onSave: (props: Record<string, unknown>) => void;
	/** the values so far, at every change that passes the checks: the widget shows them while the dialog is open (Cancel puts back the saved ones) */
	onPreview?: (props: Record<string, unknown>) => void;
	onClose: () => void;
}) {
	const all = specs; // (a widget of a channel is named by the device's channel: rename it there)
	const [values, setValues] = useState<Values>(() => initialValues(all, instance.props));
	// a number field applies what was typed when it is left: Enter or a click on Save leaves it and saves in the same moment, before a new render
	const latest = useRef(values);
	const set = (name: string, value: string | boolean) => {
		latest.current = { ...latest.current, [name]: value };
		setValues(latest.current);
		const { props, errors } = buildProps(all, latest.current, instance.props);
		if (Object.keys(errors).length === 0) onPreview?.(props);
	};
	const [errors, setErrors] = useState<Record<string, string>>({});

	function save(close: () => void) {
		const { props, errors } = buildProps(all, latest.current, instance.props);
		setErrors(errors);
		if (Object.keys(errors).length > 0) return;
		onSave(props);
		close();
	}

	return (
		<Dialog title={<>{title}{instance.device && <span className="ml-2 font-normal text-muted">{instance.device}</span>}</>} testId="widget-settings" width="max-w-md" onClose={onClose}>
			{(close) => (
				<form className="flex min-h-0 flex-col" onSubmit={(e) => { e.preventDefault(); save(close); }}>
					<DialogBody>
						{all.map((spec) => {
							const shared = { id: `prop-${spec.name}`, 'data-testid': `prop-${spec.name}` };
							const error = errors[spec.name] && `${spec.label ?? spec.name} ${errors[spec.name]}`;
							if (spec.type === 'boolean')
								return (
									<label key={spec.name} className="flex items-center gap-2 text-sm">
										<Checkbox id={shared.id} testId={shared['data-testid']} checked={values[spec.name] === true} onChange={(v) => set(spec.name, v)} />
										{spec.label ?? spec.name}
									</label>
								);
							return (
								<FormRow key={spec.name} label={spec.label ?? spec.name} htmlFor={shared.id} hint={spec.help} error={error}>
									{spec.type === 'select' ? (
										<Select {...shared} value={String(values[spec.name])} onChange={(e) => set(spec.name, e.target.value)}>
											{(spec.options ?? []).map((o) => <option key={o}>{o}</option>)}
										</Select>
									) : spec.type === 'number' || spec.type === 'integer' ? (
										// the same number field as the widgets: SI prefixes, digits grouped, arrow keys change the digit left of the caret
										<Field id={shared.id} testId={shared['data-testid']} label={spec.label ?? spec.name} unit={spec.unit} className="!h-8 w-48 rounded-md"
											value={numberOf(values[spec.name], spec.unit)} onCommit={(v) => set(spec.name, String(v))} onClear={() => set(spec.name, '')}
											placeholder={spec.default === undefined ? '' : `default: ${spec.unit && typeof spec.default === 'number' ? formatSI(spec.default, spec.unit, 12) : String(spec.default)}`} />
									) : (
										<Input {...shared} value={String(values[spec.name])} placeholder={spec.default === undefined ? '' : `default: ${spec.unit && typeof spec.default === 'number' ? formatSI(spec.default, spec.unit, 6) : String(spec.default)}`} onChange={(e) => set(spec.name, e.target.value)} />
									)}
								</FormRow>
							);
						})}
					</DialogBody>
					<DialogFooter>
						<Button type="button" variant="ghost" onClick={close}>Cancel</Button>
						<Button variant="primary" data-testid="settings-save">Save</Button>
					</DialogFooter>
				</form>
			)}
		</Dialog>
	);
}

/** The number a setting's text stands for (what the dialog keeps is text, checked on Save); null while empty. */
function numberOf(text: string | boolean | undefined, unit?: string): number | null {
	const t = String(text ?? '').trim();
	if (t === '') return null;
	const n = unit ? parseSI(t, unit) : Number(t);
	return Number.isFinite(n) ? n : null;
}
