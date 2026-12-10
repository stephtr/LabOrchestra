import { useState } from 'react';
import { aiReportText, MAX_LOG_LINES, type AiReport, type LogLine } from './aiReport';
import { getStore, invokeHub } from './store';
import { Icon } from './ui';

/** Copies text; also where the page is not a secure context (plain http from another computer), where navigator.clipboard is missing. */
export async function copyText(text: string) {
	if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
	const area = document.createElement('textarea');
	area.value = text;
	area.style.position = 'fixed';
	area.style.opacity = '0';
	document.body.appendChild(area);
	area.select();
	const done = document.execCommand('copy');
	area.remove();
	if (!done) throw new Error('The browser did not copy');
}

/** The error as a text for a coding agent or a chat: what failed, error, traceback, recent log, version and workspace. */
export async function copyForAi(report: AiReport): Promise<string> {
	let logs: LogLine[] = [];
	if (report.logSource) {
		try {
			logs = await invokeHub<LogLine[]>('get_logs', report.logSource, null, 0, MAX_LOG_LINES);
		} catch {
			/* without the log */
		}
	}
	const info = getStore().info;
	const text = aiReportText(report, { version: info?.version, workspace: info?.workspace }, logs);
	await copyText(text);
	return text;
}

/** A small "Copy for AI" button next to an error. */
export function CopyForAi({ report, testId, className = '' }: { report: () => AiReport; testId?: string; className?: string }) {
	const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle');
	return (
		<button
			type="button"
			data-testid={testId}
			title="Copies the error with its context and recent log, to paste into Claude Code (in the workspace folder) or another AI assistant"
			className={`inline-flex items-center gap-1 rounded px-1 text-xs text-muted hover:bg-raised hover:text-ink ${className}`}
			onClick={(e) => {
				e.stopPropagation();
				void copyForAi(report()).then(
					() => setState('copied'),
					() => setState('failed'),
				).finally(() => setTimeout(() => setState('idle'), 1800));
			}}
		>
			<Icon name="copy" size={12} />
			{state === 'copied' ? 'Copied' : state === 'failed' ? 'Could not copy' : 'Copy for AI'}
		</button>
	);
}

/** The report of a device in error or offline. `entry` (devices.json) adds where it comes from. */
export function deviceReport(id: string, info: { status: string; error: string | null; last_error?: string | null; last_error_at?: string | null; kind?: string | null; schema?: { kind?: string; class?: string } | null }, entry?: { file?: string | null; driver?: string | null; package?: string | null } | null): AiReport {
	const what = (info.schema?.kind ?? info.kind) === 'service' ? 'service' : 'device';
	const file = entry?.file ?? null;
	// between two attempts the status is "starting" and only the last error says what went wrong
	const retrying = !info.error && !!info.last_error;
	const at = retrying && info.last_error_at ? ` (the last attempt failed at ${new Date(info.last_error_at).toLocaleTimeString()})` : '';
	return {
		title: retrying ? `The ${what} ${id} failed and is starting again` : `The ${what} ${id} is ${info.status}`,
		context: [[what, id], ['class', info.schema?.class], ['file', file], ['driver', entry?.driver], ['package', entry?.package], ['status', retrying ? `${info.status}${at}` : info.status]],
		error: info.error ?? info.last_error ?? '(no error text)',
		logSource: `device:${id}`,
		file: file && !file.startsWith('shipped:') ? file : null,
	};
}
