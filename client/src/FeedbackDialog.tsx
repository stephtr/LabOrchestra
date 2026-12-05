import { Dialog, DialogBody } from './ui';

const LINK = 'inline-flex w-full items-center justify-center rounded-md border border-line px-3 py-1.5 text-sm font-medium hover:bg-hover';

/** Where feedback goes. Nothing is sent from here: both links open a page in a new tab, with the version and the system filled in, and the person
 * reads and sends it there (a GitHub issue, or the form of laborchestra.com for those without an account). No logs, no device names. */
export function FeedbackDialog({ version, onClose }: { version: string; onClose: () => void }) {
	const system = `${navigator.platform || 'unknown system'}, ${navigator.userAgent}`;
	const issue = `https://github.com/stephtr/LabOrchestra/issues/new?${new URLSearchParams({
		title: '',
		body: `**What happened, or what would help?**\n\n\n\n---\nLabOrchestra ${version}\n${system}\n`,
	})}`;
	const form = `https://laborchestra.com/?${new URLSearchParams({ topic: 'feedback', version, from: 'the dashboard' })}#contact`;
	return (
		<Dialog title="Send feedback" testId="feedback-dialog" onClose={onClose} width="max-w-md">
			{(close) => (
				<>
					<DialogBody>
						<p className="text-sm text-muted">Something broke, is unclear, or is missing? Tell us. Each button opens a page in a new tab that you read and send yourself; the version and your browser are filled in, and nothing else (no logs, no device names).</p>
						<div className="flex flex-col gap-2">
							<a data-testid="feedback-github" className={`${LINK} !border-accent bg-accent text-white hover:opacity-90`} href={issue} target="_blank" rel="noreferrer" onClick={close}>Open a GitHub issue</a>
							<a data-testid="feedback-form" className={LINK} href={form} target="_blank" rel="noreferrer" onClick={close}>Use the form on laborchestra.com</a>
						</div>
						<p className="text-xs text-faint">The form needs no account. GitHub does.</p>
					</DialogBody>
				</>
			)}
		</Dialog>
	);
}
