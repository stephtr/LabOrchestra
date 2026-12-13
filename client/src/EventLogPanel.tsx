import { useEffect, useState } from 'react';
import { api, EventLogInfo } from './api';
import { useStoreFields } from './store';
import { whatSavingDeletes } from './eventLog';
import { formatSizeMb, parseSizeMb } from './format';
import { Section } from './Section';
import { Button, ErrorText, Input } from './ui';

const size = (bytes: number) => (bytes >= 2 ** 30 ? `${Number((bytes / 2 ** 30).toFixed(1))} GB` : `${Number(Math.max(0.1, bytes / 2 ** 20).toFixed(bytes >= 2 ** 20 * 10 ? 0 : 1))} MB`);
const num = (value: number) => String(Number(value.toFixed(3)));
/** The size limit as it is typed: "1 GB", "512 MB", or 0 for none. */
const limitText = (mb: number) => (mb === 0 ? '0' : formatSizeMb(mb));

/** The event log (actions, status changes, the history of numeric fields) and the log files on the settings page (tab Data): how much they take, how long they are kept, and the two limits that can be set. */
export function EventLogPanel() {
	const { epoch } = useStoreFields('epoch');
	const [info, setInfo] = useState<EventLogInfo | null>(null);
	const [limit, setLimit] = useState('');
	const [days, setDays] = useState('');
	const [editing, setEditing] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [confirming, setConfirming] = useState<string[] | null>(null); // what saving would delete, asked about first
	useEffect(() => {
		const load = () => api.getEventLogSettings().then((i) => { setInfo(i); if (!editing) { setLimit(limitText(i.max_mb)); setDays(num(i.history_days)); } }, () => undefined);
		void load();
		const timer = setInterval(load, 30_000); // it grows while the page is open
		return () => clearInterval(timer);
	}, [epoch, editing]);

	const limitValue = parseSizeMb(limit), daysValue = Number(days);
	const limitValid = limit.trim() !== '' && Number.isFinite(limitValue) && (limitValue === 0 || !info || limitValue >= info.least_mb);
	const daysValid = days.trim() !== '' && Number.isFinite(daysValue) && daysValue >= 1 && daysValue <= 3650;
	const limitChanged = info !== null && limitValid && limitValue !== info.max_mb;
	const daysChanged = info !== null && daysValid && daysValue !== info.history_days;
	const canSave = (limitChanged || daysChanged) && limitValid && daysValid;
	async function save() {
		setConfirming(null);
		try {
			if (limitChanged) await api.setEventLogLimit(limitValue);
			const latest = daysChanged ? await api.setHistoryDays(daysValue) : await api.getEventLogSettings();
			setInfo(latest);
			setEditing(false);
			setError(null);
		} catch (e) {
			setError((e as Error).message);
		}
	}
	const bytesLimit = info && info.max_mb > 0 ? info.max_mb * 2 ** 20 : 0;
	const edit = (set: (v: string) => void) => (e: { target: { value: string } }) => { set(e.target.value); setEditing(true); setError(null); setConfirming(null); };
	return (
		<Section testId="event-log" title="Event log and log files" description="Two different things the server keeps on disk. Recordings are never deleted.">
			<div className="flex flex-col divide-y divide-line text-sm">
				<div className="flex flex-col gap-3 px-4 py-3" data-testid="event-log-block">
					<div>
						<h3 className="font-medium">Event log</h3>
						<p className="text-xs text-muted">Actions with their caller, status changes, and the history of numeric fields (the traces). The oldest entries are deleted when it is over its size limit.</p>
					</div>
					<div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
						<span className="tabular-nums" data-testid="event-log-used">{info ? size(info.used_bytes) : '…'}</span>
						{info && bytesLimit > 0 && <span className="text-muted">of <span data-testid="event-log-of">{size(bytesLimit)}</span></span>}
					</div>
					{info && bytesLimit > 0 && (
						<div className="h-1.5 w-full max-w-md overflow-hidden rounded-full bg-field" aria-hidden>
							<div className={`h-full ${info.used_bytes > bytesLimit * 0.9 ? 'bg-warn' : 'bg-accent'}`} style={{ width: `${Math.min(100, (info.used_bytes / bytesLimit) * 100)}%` }} />
						</div>
					)}
					<form className="flex flex-col gap-2" onSubmit={(e) => { e.preventDefault(); if (!canSave) return; const notes = info ? whatSavingDeletes(info, limitValue, daysValue) : []; if (notes.length) setConfirming(notes); else void save(); }}>
						<div className="flex flex-wrap items-center gap-2">
							<label htmlFor="event-log-limit" className="text-muted">Size limit</label>
							<Input id="event-log-limit" data-testid="event-log-limit" className="w-28 tabular-nums" inputMode="decimal" autoComplete="off" spellCheck={false} placeholder="1 GB" title="For example 512 MB or 2 GB" value={limit} disabled={!info || !!info.fixed} onChange={edit(setLimit)} />
							<span className="text-muted">(0: no limit)</span>
							{info && !info.fixed && info.max_mb !== info.default_mb && <Button type="button" variant="ghost" onClick={() => { setLimit(limitText(info.default_mb)); setEditing(true); }}>Default ({formatSizeMb(info.default_mb)})</Button>}
						</div>
						<div className="flex flex-wrap items-center gap-2">
							<label htmlFor="history-days" className="text-muted">Keep the history of fields for</label>
							<Input id="history-days" data-testid="history-days" className="w-28 tabular-nums" type="number" min={1} max={3650} step="any" value={days} disabled={!info || !!info.history_days_fixed} onChange={edit(setDays)} />
							<span className="text-muted">days</span>
							{info && !info.history_days_fixed && info.history_days !== info.default_history_days && <Button type="button" variant="ghost" onClick={() => { setDays(num(info.default_history_days)); setEditing(true); }}>Default ({num(info.default_history_days)} days)</Button>}
						</div>
						{info && <p className="text-xs text-muted" data-testid="event-log-retention">Actions and status changes are kept for {info.events_days} days.</p>}
						{info?.fixed && <p className="text-xs text-muted">The size limit cannot be changed here: it is {info.fixed}.</p>}
						{info?.history_days_fixed && <p className="text-xs text-muted">The time of the history cannot be changed here: it is {info.history_days_fixed}.</p>}
						{info && !info.fixed && limit.trim() !== '' && !limitValid && <p className="text-xs text-warn">Size limit: give 0 (no limit) or at least {formatSizeMb(info.least_mb)}, for example “512 MB” or “2 GB”.</p>}
						{days.trim() !== '' && !daysValid && <p className="text-xs text-warn">History: give 1 to 3650 days.</p>}
						{error && <ErrorText>{error}</ErrorText>}
						{confirming && (
							<div className="flex flex-col gap-2 rounded-md border border-warn p-3" data-testid="event-log-confirm" role="alert">
								{confirming.map((note) => <p key={note}>{note}</p>)}
								<div className="flex gap-2">
									<Button type="button" variant="primary" data-testid="event-log-confirm-save" onClick={() => void save()}>Delete and save</Button>
									<Button type="button" variant="ghost" data-testid="event-log-confirm-cancel" onClick={() => setConfirming(null)}>Cancel</Button>
								</div>
							</div>
						)}
						{info && (!info.fixed || !info.history_days_fixed) && !confirming && <div><Button data-testid="event-log-save" type="submit" variant="primary" disabled={!canSave}>Save</Button></div>}
					</form>
				</div>
				<div className="flex flex-col gap-1 px-4 py-3" data-testid="logs-block">
					<h3 className="font-medium">Log files</h3>
					<p className="text-xs text-muted">What the server and the devices write to the log: one file per day in the data folder.</p>
					<div className="flex flex-wrap items-baseline gap-x-3">
						<span className="tabular-nums" data-testid="logs-size">{info ? size(info.logs_bytes) : '…'}</span>
						{info && <span className="text-muted">in {info.logs_files} {info.logs_files === 1 ? 'file' : 'files'}</span>}
					</div>
					{info && <p className="text-xs text-muted" data-testid="logs-retention">Files older than {info.logs_days} days are deleted. There is nothing to set here.</p>}
				</div>
			</div>
		</Section>
	);
}
