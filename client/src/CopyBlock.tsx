import { useState } from 'react';
import { IconButton } from './ui';

/** A command (or anything to type elsewhere) in a box with a button that copies it. */
export function CopyBlock({ testId, text, note }: { testId: string; text: string; note?: string }) {
	const [copied, setCopied] = useState(false);
	return (
		<div className="mt-2">
			{note && <p className="mb-1 text-xs text-muted">{note}</p>}
			<div className="flex items-start gap-2 rounded-md bg-ground p-2.5">
				<pre data-testid={testId} className="min-w-0 flex-1 overflow-x-auto whitespace-pre-wrap break-all font-mono text-xs">{text}</pre>
				<IconButton small icon="copy" label="Copy" onClick={() => void navigator.clipboard.writeText(text).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); }, () => undefined)} />
				{copied && <span className="text-xs text-good">Copied</span>}
			</div>
		</div>
	);
}
