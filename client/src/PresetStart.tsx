import { useState } from 'react';
import { api, Preset } from './api';
import { Procedure } from './procedureForm';
import { RunDialog } from './RunDialog';
import type { RunInfo } from './store';

/** Starting a preset with one click: at once if it says everything the procedure needs, else the run form (filled with the preset) asks for the rest.
 *  `dialog` has to be rendered by the caller. */
export function usePresetStart(onStarted?: (run: RunInfo) => void) {
	const [asking, setAsking] = useState<{ preset?: Preset; procedure: Procedure } | null>(null);
	const [error, setError] = useState<string | null>(null);

	async function start(preset: Preset) {
		setError(null);
		try {
			if (preset.missing.length === 0) {
				const run = await api.startPreset(preset.id, {});
				onStarted?.(run);
				return;
			}
			const procedure = (await api.listProcedures()).find((p): p is Procedure => p.name === preset.procedure);
			if (!procedure) throw new Error(`There is no procedure '${preset.procedure}'`);
			setAsking({ preset, procedure });
		} catch (e) {
			setError((e as Error).message);
		}
	}

	/** The run form of a procedure, filled with a preset if one is given (to change parameters before the run). */
	async function ask(procedureName: string, preset?: Preset) {
		setError(null);
		try {
			const procedure = (await api.listProcedures()).find((p): p is Procedure => p.name === procedureName);
			if (!procedure) throw new Error(`There is no procedure '${procedureName}'`);
			setAsking({ preset, procedure });
		} catch (e) {
			setError((e as Error).message);
		}
	}

	const dialog = asking && <RunDialog procedure={asking.procedure} preset={asking.preset} busy={null} onStarted={(run) => onStarted?.(run)} onClose={() => setAsking(null)} />;
	return { start, ask, dialog, error };
}
