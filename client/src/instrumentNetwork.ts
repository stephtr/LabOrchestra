import { useEffect, useSyncExternalStore } from 'react';
import { api, InstrumentNetworkInfo } from './api';
import { onInstrumentNetworkChanged, useStoreFields } from './store';

/** The instrument network as the server describes it (settings, allowed devices, devices that asked): one copy for the header's chip, the Devices page and the
 *  notification, fetched again when the server says it changed. */
let current: InstrumentNetworkInfo | null = null;
const listeners = new Set<() => void>();
let started = 0;
let stop: (() => void) | null = null;
let asking = false;
let again = false;

const emit = () => listeners.forEach((l) => l());

/** Asks the server again (after something that does not announce itself, such as the firewall rule). */
export async function refresh() {
	if (asking) { again = true; return; }
	asking = true;
	try {
		const next = await api.getInstrumentNetwork();
		notifyAboutNew(current, next);
		current = next;
		emit();
	} catch {
		/* not connected yet: asked again at the next change or connection */
	} finally {
		asking = false;
		if (again) { again = false; void refresh(); }
	}
}

/** Devices in the list of new ones that were not in it before (not at the first look: what was there before the page was opened is no news). */
function notifyAboutNew(before: InstrumentNetworkInfo | null, next: InstrumentNetworkInfo) {
	if (!before || !next.enabled || typeof Notification === 'undefined' || Notification.permission !== 'granted') return;
	const known = new Set(before.unknown.map((d) => d.mac));
	for (const device of next.unknown.filter((d) => !known.has(d.mac))) {
		try {
			new Notification('A device asks for an IP address', { body: `${device.hostname ?? device.vendor_class ?? 'A device'} (${device.mac}) asks for an address.`, tag: `lo-network-${device.mac}` });
		} catch {
			/* a browser that does not allow it: the chip in the header is there anyway */
		}
	}
}

export function useInstrumentNetwork(): InstrumentNetworkInfo | null {
	const { epoch } = useStoreFields('epoch');
	useEffect(() => {
		if (started++ === 0) stop = onInstrumentNetworkChanged(() => void refresh());
		void refresh();
		return () => {
			if (--started === 0) { stop?.(); stop = null; current = null; }
		};
	}, [epoch]);
	return useSyncExternalStore((l) => { listeners.add(l); return () => void listeners.delete(l); }, () => current);
}

/** "5 minutes ago", "just now", "yesterday": when a device was last seen, as a person says it. */
export function ago(iso: string | null, now = Date.now()): string {
	if (!iso) return 'not yet';
	const seconds = Math.max(0, Math.round((now - Date.parse(iso)) / 1000));
	if (seconds < 20) return 'just now';
	if (seconds < 90) return 'a minute ago';
	const minutes = Math.round(seconds / 60);
	if (minutes < 60) return `${minutes} minutes ago`;
	const hours = Math.round(minutes / 60);
	if (hours < 24) return hours === 1 ? 'an hour ago' : `${hours} hours ago`;
	const days = Math.round(hours / 24);
	return days === 1 ? 'yesterday' : `${days} days ago`;
}
