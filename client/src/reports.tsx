import { useEffect, useState } from 'react';
import { api } from './api';
import type { ReportEntry } from './store';

/** Object URLs of report pictures, by run and number: a picture is fetched once (over the hub, so the token is used) and kept for the page's life. */
const images = new Map<string, Promise<string>>();

function imageUrl(run: string, n: number): Promise<string> {
	const key = `${run}/${n}`;
	let found = images.get(key);
	if (!found) {
		found = api.getReportImage(run, n).then(({ mime, data }) => URL.createObjectURL(new Blob([data.slice()], { type: mime })));
		found.catch(() => images.delete(key)); // try again next time
		images.set(key, found);
	}
	return found;
}

/** The picture of a report entry, once it is there (null meanwhile or when it cannot be had). */
export function useReportImage(run: string, entry: ReportEntry): string | null {
	const [url, setUrl] = useState<string | null>(null);
	useEffect(() => {
		if (!entry.image) return;
		let live = true;
		imageUrl(run, entry.n).then((u) => live && setUrl(u), () => live && setUrl(null));
		return () => void (live = false);
	}, [run, entry.n, entry.image]);
	return url;
}

/** A procedure's name as a title, for places that only know the name (snake_case). */
export const procedureTitle = (name: string) => (name.charAt(0).toUpperCase() + name.slice(1)).replaceAll('_', ' ');

/** One entry: its title, the message (plain text; the browser shows a picture as an image, so an SVG runs no script), the picture. */
export function ReportView({ run, entry, compact = false, testId }: { run: string; entry: ReportEntry; compact?: boolean; testId?: string }) {
	const url = useReportImage(run, entry);
	return (
		<div data-testid={testId} className="flex min-w-0 flex-col gap-1.5">
			{entry.title && <p className="text-sm font-medium">{entry.title}</p>}
			{entry.text && <p data-testid={testId && `${testId}-text`} className={`whitespace-pre-wrap break-words text-sm ${compact ? 'line-clamp-4' : ''}`}>{entry.text}</p>}
			{entry.image &&
				(url ? (
					<img data-testid={testId && `${testId}-image`} src={url} alt={entry.title ?? 'A picture the procedure reported'} className={`rounded-md bg-white ${compact ? 'max-h-48 object-contain object-left' : 'max-w-full'}`} />
				) : (
					<div className={`rounded-md bg-raised ${compact ? 'h-24' : 'h-48'}`} />
				))}
		</div>
	);
}
