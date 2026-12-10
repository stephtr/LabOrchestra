import { useEffect, useState } from 'react';
import { procedureTitle, ReportView } from './reports';
import { navigatePage } from './router';
import { onReport, ReportEntry } from './store';
import { Button, IconButton } from './ui';

type Popup = { run: string; procedure: string; entries: ReportEntry[] };
const SHOWN = 3;

/** What runs report (lab.report) pops up at the lower right of every page, one card per run, until it is closed: an analysis
 * that runs by itself after a recording has nobody watching its run. The card shows every entry of its run (a number and its plot belong together). "Open" shows the run on the Procedures page with all its reports. */
export function ReportPopups() {
	const [popups, setPopups] = useState<Popup[]>([]);
	useEffect(
		() =>
			onReport(({ run, procedure, entry }) =>
				setPopups((list) => {
					const before = list.find((p) => p.run === run);
					return [{ run, procedure, entries: [...(before?.entries ?? []), entry] }, ...list.filter((p) => p.run !== run)];
				}),
			),
		[],
	);
	if (popups.length === 0) return null;
	const close = (run: string) => setPopups((list) => list.filter((p) => p.run !== run));
	return (
		<div className="pointer-events-none fixed right-4 bottom-4 z-50 flex w-96 max-w-[calc(100vw-2rem)] flex-col gap-2" aria-live="polite">
			{popups.slice(0, SHOWN).map((popup) => {
				return (
					<section key={popup.run} data-testid={`report-popup-${popup.run}`} className="pointer-events-auto flex flex-col gap-2 rounded-lg border border-line bg-panel p-3 shadow-lg">
						<div className="flex items-center gap-2">
							<h3 className="min-w-0 flex-1 truncate text-sm font-semibold">{procedureTitle(popup.procedure)}</h3>
							{popup.entries.length > 1 && <span className="text-xs tabular-nums text-muted">{popup.entries.length} reports</span>}
							<IconButton icon="close" label="Close" small data-testid="report-popup-close" onClick={() => close(popup.run)} />
						</div>
						<div className="flex max-h-96 flex-col gap-3 overflow-y-auto">
							{popup.entries.map((entry) => <ReportView key={entry.n} run={popup.run} entry={entry} compact testId={`report-popup-entry-${entry.n}`} />)}
						</div>
						<div className="flex justify-end">
							<Button data-testid="report-popup-open" onClick={() => { close(popup.run); navigatePage(`/procedures/${popup.run}`); }}>Open</Button>
						</div>
					</section>
				);
			})}
			{popups.length > SHOWN && (
				<div className="pointer-events-auto flex items-center justify-end gap-2 text-xs text-muted">
					<span data-testid="report-popups-more">{popups.length - SHOWN} more</span>
					<Button onClick={() => setPopups([])}>Close all</Button>
				</div>
			)}
		</div>
	);
}
