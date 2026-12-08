import { useState } from 'react';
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
								{/* plain text: nothing in the notes is run or loaded */}
								<p data-testid="update-notes" className="max-h-80 overflow-y-auto whitespace-pre-wrap rounded-md bg-field p-3 text-sm">
									{update.notes || 'There are no notes for this version.'}
								</p>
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
