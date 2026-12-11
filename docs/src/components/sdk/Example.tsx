// One live example of the widget SDK on the reference page: <Example name="Button" client:visible /> renders ButtonExample from ./examples.tsx
// with the dashboard's own components and colours (../../styles/sdk.css). frame="tile": at the size of a small widget (S) on a dashboard.
import type { ComponentType } from 'react';
import '../../styles/sdk.css';
import * as examples from './examples';

export default function Example({ name, frame }: { name: string; frame?: 'tile' }) {
	const Shown = (examples as Record<string, ComponentType>)[`${name}Example`];
	if (!Shown) throw new Error(`no example ${name}Example in src/components/sdk/examples.tsx`);
	return (
		<div className="lo-demo not-content my-4 rounded-lg border border-line bg-ground p-4">
			{frame === 'tile' ? <div className="h-[60px] w-60"><Shown /></div> : <Shown />}
		</div>
	);
}
