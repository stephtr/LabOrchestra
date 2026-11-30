import { useEffect, useSyncExternalStore } from 'react';
import { api, Preset, PresetListing } from './api';
import { onProceduresChanged, useStore } from './store';

// one list for everything that shows presets (many widgets, the picker, the Procedures page)
let listing: PresetListing | null = null;
let loadedFor = -1;
let loading: Promise<void> | null = null;
const listeners = new Set<() => void>();

function load(): Promise<void> {
	loading ??= api.listPresets().then(
		(next) => { listing = next; listeners.forEach((l) => l()); },
		() => { loadedFor = -1; },
	).finally(() => { loading = null; });
	return loading;
}
onProceduresChanged(() => { void (loading ?? Promise.resolve()).then(load); });

/** The presets (null until they are there): fetched once per connection, and again when presets or procedures change. */
export function usePresets(): PresetListing | null {
	const { epoch, connection } = useStore();
	useEffect(() => {
		if (connection === 'connected' && loadedFor !== epoch) {
			loadedFor = epoch;
			void load();
		}
	}, [epoch, connection]);
	return useSyncExternalStore((listener) => { listeners.add(listener); return () => listeners.delete(listener); }, () => listing);
}

/** The presets of the shipped timed recording that need nothing more, shortest first: what "Record for…" offers. */
export const timedPresets = (presets: Preset[]) =>
	presets.filter((p) => p.procedure === 'timed_recording' && !p.error && p.missing.every((m) => m === 'name') && typeof p.params.duration_s === 'number')
		.sort((a, b) => (a.params.duration_s as number) - (b.params.duration_s as number));

/** A preset's id from its title: snake_case. */
export const presetId = (title: string) => title.toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 80);
