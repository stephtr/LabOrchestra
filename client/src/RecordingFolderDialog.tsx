import { useEffect, useState } from 'react';
import { api, RecordingFolder } from './api';
import { useStoreFields } from './store';
import { Section } from './Section';
import { Button, Dialog, DialogBody, DialogFooter, ErrorText, FormRow, Input } from './ui';

const size = (bytes: number) => (bytes >= 2 ** 40 ? `${(bytes / 2 ** 40).toFixed(1)} TB` : `${(bytes / 2 ** 30).toFixed(0)} GB`);

const PLACEHOLDERS = [
	{ text: '{year}' }, { text: '{month}' }, { text: '{day}' }, { text: '{date}', hint: 'like 2026-11-30' }, { text: '{time}' }, { text: '{device.field}', hint: 'a value of a device' },
];

/** Where recordings and snapshots go. The server owns the setting: what is typed is shown as the server would use it right now, before it is saved. */
export function RecordingFolderDialog({ onClose }: { onClose: () => void }) {
	const [current, setCurrent] = useState<RecordingFolder | null>(null);
	const [pattern, setPattern] = useState('');
	const [preview, setPreview] = useState<RecordingFolder | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [checking, setChecking] = useState(false); // a check is on its way (not: the user is still typing)
	const [numbering, setNumbering] = useState(false); // not ticked before the server has said so

	useEffect(() => {
		api.getRecordingFolder().then((info) => { setCurrent(info); setPattern(info.pattern); setPreview(info); setNumbering(info.numbering === true); }, (e: Error) => setError(e.message));
	}, []);
	useEffect(() => {
		if (!current || current.fixed) return;
		let outdated = false;
		// the check starts when the typing has settled; the last answer stays untouched until then
		const timer = setTimeout(() => {
			setChecking(true);
			api.previewRecordingFolder(pattern).then((info) => { if (!outdated) { setPreview(info); setChecking(false); } }, () => { if (!outdated) setChecking(false); });
		}, 400);
		return () => { outdated = true; clearTimeout(timer); };
	}, [pattern, current]);

	async function save(close: () => void) {
		try {
			if (numbering !== current!.numbering) await api.setRecordingNumbering(numbering);
			if (pattern.trim() !== current!.pattern) await api.setRecordingFolder(pattern);
			close();
		} catch (e) {
			setError((e as Error).message);
		}
	}

	const checked = preview?.pattern === pattern.trim() ? preview : null;
	// the last answer stays while typing and is dimmed only while the server is asked, so the dialog neither jumps nor flickers
	const shown = checked ?? preview;
	const stale = checking;
	return (
		<Dialog title="Recording folder" testId="recording-folder-dialog" width="max-w-2xl" onClose={onClose}>
			{(close) => (
				<form className="flex min-h-0 flex-1 flex-col" onSubmit={(e) => { e.preventDefault(); void save(close); }}>
					<DialogBody>
						<p className="text-sm text-muted">Recordings and snapshots are saved on the computer the server runs on. A change applies from the next recording on.</p>
						<FormRow label="Folder" htmlFor="recording-folder" mono>
							<Input id="recording-folder" data-testid="recording-folder" className="w-full font-mono" value={pattern} disabled={!current || !!current.fixed} spellCheck={false} autoComplete="off" onChange={(e) => { setPattern(e.target.value); setError(null); }} />
						</FormRow>
						{current && !current.fixed && (
							<div className="flex flex-wrap items-center gap-1.5 text-xs text-muted">
								<span>Placeholders:</span>
								{PLACEHOLDERS.map((p) => (
									<button key={p.text} type="button" className="rounded bg-raised px-1.5 py-0.5 font-mono hover:bg-hover" title={p.hint} onClick={() => setPattern((v) => v + p.text)}>{p.text}</button>
								))}
								<span className="basis-full text-faint">The date changes at 4 in the morning, so a night’s measurements stay together. A device value is written as {'{particle_name.name}'} or {'{pressure.channels.1.name}'}.</span>
							</div>
						)}
						{current?.fixed && <p className="text-sm text-warn" data-testid="recording-folder-fixed">It cannot be changed here: it is {current.fixed}.</p>}
						{current && ( // only with the server’s value: never a box that shows a state nobody has set
							<label className="flex items-start gap-2 text-sm">
								<input type="checkbox" data-testid="recording-numbering" className="mt-0.5 size-4" checked={numbering} disabled={!!current.numbering_fixed} onChange={(e) => { setNumbering(e.target.checked); setError(null); }} />
								<span>
									Number the files
									<span className="block text-xs text-faint">{current.numbering_fixed ? `It cannot be changed here: it is ${current.numbering_fixed}.` : `Each recording and snapshot gets the next number of the folder in front, such as “${shown?.next_number ?? 12} scan”. The name may then stay empty.`}</span>
								</span>
							</label>
						)}
						{shown?.problem && <p className={`text-sm text-bad ${stale ? 'opacity-50' : ''}`} data-testid="recording-folder-problem">{shown.problem}</p>}
						{shown?.folder && (
							<div className={`rounded-md bg-ground px-3 py-2 text-sm ${stale ? 'opacity-50' : ''}`}>
								<div className="text-xs text-muted">The next recording goes to</div>
								<div className="break-all font-mono" data-testid="recording-folder-preview">{shown.folder}</div>
								<div className="text-xs text-faint">
									{shown.free_bytes != null ? `${size(shown.free_bytes)} free` : ''}{shown.exists ? '' : ' · the folder is created then'}
								</div>
								{(shown.missing?.length ?? 0) > 0 && <div className="text-xs text-warn" data-testid="recording-folder-missing">No value right now for {shown.missing!.join(', ')}: the name stands in its place.</div>}
							</div>
						)}
						{error && <ErrorText testId="recording-folder-error">{error}</ErrorText>}
					</DialogBody>
					<DialogFooter>
						<Button type="button" variant="ghost" onClick={close}>Cancel</Button>
						<Button type="submit" variant="primary" data-testid="recording-folder-save" disabled={!current || !!checked?.problem || (pattern.trim() === current.pattern && numbering === current.numbering)}>Save</Button>
					</DialogFooter>
				</form>
			)}
		</Dialog>
	);
}

/** The recording folder on the settings page (tab Data), with the button that changes it. */
export function RecordingsPanel() {
	const { epoch } = useStoreFields('epoch');
	const [info, setInfo] = useState<RecordingFolder | null>(null);
	const [open, setOpen] = useState(false);
	useEffect(() => {
		if (!open) api.getRecordingFolder().then(setInfo, () => undefined);
	}, [epoch, open]);
	return (
		<Section testId="recordings-folder" title="Recordings" description="Where recordings and snapshots are saved." actions={<Button data-testid="change-recording-folder" onClick={() => setOpen(true)}>Change folder…</Button>}>
			<div className="px-4 py-3 text-sm">
				<div className="break-all font-mono" data-testid="recording-pattern">{info?.pattern ?? '…'}</div>
				{info?.folder && info.folder !== info.pattern && <div className="break-all text-xs text-muted">now: <span className="font-mono">{info.folder}</span></div>}
				{info?.free_bytes != null && <div className="text-xs text-faint">{size(info.free_bytes)} free</div>}
			</div>
			{open && <RecordingFolderDialog onClose={() => setOpen(false)} />}
		</Section>
	);
}
