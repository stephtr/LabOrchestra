import { useState } from 'react';
import { parseNotes, type Span } from './notes';
import { useStoreFields } from './store';
import { Button, Dialog, DialogBody, DialogFooter } from './ui';

/** A newer version of LabOrchestra, as the tray app on the server's computer found it. Installing is done there, not from the browser. */
export function UpdateIndicator() {
	const { update } = useStoreFields('update');
	const [open, setOpen] = useState(false);
	if (!update) return null;
	return (
		<>
			<button type="button" data-testid="update-notice" className="inline-flex items-center rounded-md bg-accent/15 px-2 py-1 text-sm text-accent hover:bg-accent/25" onClick={() => setOpen(true)}>
				Version {update.version} available
			</button>
			{open && (
				<Dialog title={`LabOrchestra ${update.version} is available`} testId="update-dialog" onClose={() => setOpen(false)}>
					{(close) => (
						<>
							<DialogBody>
								<ReleaseNotes notes={update.notes} />
								<p className="text-sm text-muted">Updates are installed on the computer that runs the server: see the LabOrchestra tray menu there. Nothing is installed by itself.</p>
							</DialogBody>
							<DialogFooter>
								<Button onClick={close}>Close</Button>
							</DialogFooter>
						</>
					)}
				</Dialog>
			)}
		</>
	);
}

/** The notes as text runs (headings, items, bold, code), never as HTML: nothing in them is run or loaded. */
function ReleaseNotes({ notes }: { notes?: string | null }) {
	const blocks = notes ? parseNotes(notes) : [];
	const inline = (spans: Span[]) =>
		spans.map((s, i) => (s.code ? <code key={i} className="rounded bg-raised px-1 font-mono text-[0.92em]">{s.text}</code> : s.bold ? <strong key={i} className="font-semibold">{s.text}</strong> : <span key={i}>{s.text}</span>));
	return (
		<div data-testid="update-notes" className="max-h-80 overflow-y-auto rounded-md bg-field p-3 text-sm">
			{blocks.length === 0 && 'There are no notes for this version.'}
			{blocks.map((b, i) =>
				b.kind === 'heading' ? (
					<p key={i} className={`font-semibold text-ink ${i ? 'mt-3' : ''} mb-1`}>{inline(b.spans)}</p>
				) : b.kind === 'item' ? (
					<p key={i} className="relative my-0.5 pl-4 before:absolute before:left-1 before:content-['•']">{inline(b.spans)}</p>
				) : (
					<p key={i} className="my-1">{inline(b.spans)}</p>
				),
			)}
		</div>
	);
}
