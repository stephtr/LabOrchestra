import type { EventLogInfo } from './api';

const MB = 2 ** 20;
const size = (bytes: number) => (bytes >= 2 ** 30 ? `${Number((bytes / 2 ** 30).toFixed(1))} GB` : `${Number(Math.max(0.1, bytes / MB).toFixed(bytes >= MB * 10 ? 0 : 1))} MB`);

/** What saving these values would delete at once (the server prunes as soon as a value is set): one sentence each, none if nothing goes. */
export function whatSavingDeletes(info: EventLogInfo, limitMb: number, days: number): string[] {
	const notes: string[] = [];
	if (!info.fixed && limitMb > 0 && info.used_bytes > limitMb * MB) {
		const target = limitMb * MB * 0.9; // the server deletes down to 90 % of the limit
		notes.push(`The event log holds ${size(info.used_bytes)}, more than the new limit. Its oldest entries are deleted now: about ${size(info.used_bytes - target)}.`);
	}
	if (!info.history_days_fixed && days < info.history_days) notes.push(`History older than ${Number(days.toFixed(3))} days is deleted now, if there is any.`);
	return notes;
}
