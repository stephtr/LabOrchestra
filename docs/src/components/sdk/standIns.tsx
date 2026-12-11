// Stand-ins for the parts of the widget SDK that need a running device, for the live examples: the same props as the SDK's, the real component
// of the dashboard, and a simulated device instead of the server (no store, no connection). docs/gen/generate.py exports them as
// '@laborchestra/widget' (SDK_STAND_INS).
import { useState } from 'react';
import { StartStop as StartStopButton } from '../../../../client/src/StartStop';

const pretend = (ms = 500) => new Promise((resolve) => setTimeout(resolve, ms));

/** StartStop of the SDK, with a simulated device that starts and stops after a moment and has `record_data`. */
export function StartStop({ device, testId }: { device: string; testId?: string }) {
	const [state, setState] = useState({ running: false, record_data: true });
	const call = async (action: string, ...args: unknown[]) => {
		await pretend();
		if (action === 'start' || action === 'stop') setState((s) => ({ ...s, running: action === 'start' }));
		if (action === 'set_record_data') setState((s) => ({ ...s, record_data: args[0] === true }));
	};
	const id = testId ?? `${device}-start`;
	return <StartStopButton state={state} ready recording={false} call={call} testId={id} recordTestId={`${id}-record`} />;
}
