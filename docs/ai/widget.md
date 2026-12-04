---
description: Write a dashboard widget in TypeScript/React in widgets/<name>.tsx; the server builds it on save.
---
# Write a widget

A widget is a React component in `widgets/<name>.tsx` (or `widgets/<name>/index.tsx`). The server builds it with esbuild when the file is saved and the dashboard reloads it by itself. No Node project is needed.

```tsx
import { useDevice, Tile } from '@laborchestra/widget';

export const meta = { title: 'Big pressure', size: 'S', profile: 'pressure_sensor' };

export default function BigPressure({ device }: { device: string }) {
	const d = useDevice(device);
	const pressure = d?.state.channels?.[0]?.pressure;
	return (
		<Tile label={device} testId="big-pressure">
			<span className="text-3xl font-bold text-accent">{pressure == null ? '–' : pressure.toExponential(1)}</span>
		</Tile>
	);
}
```

Rules:

- **`default` export** is the component; props are `{ id, device, info, props }`.
- **`meta`:** `title`; `size` `'main'` (fills a pane), `'S'` (small tile) or `'M'` (wider); `profile` (offer only for devices of that profile; omit for any device); `needsDevice: false` if it belongs to no device; `props`: settings of the instance, a list of `{ name, label, type: 'text'|'number'|'integer'|'boolean'|'select', default, options, min, max, help }`.
- **Import only** from `react`, `react-dom` and `@laborchestra/widget`. The SDK: `useDevice(id)` (status, state, units, `.action(name, ...args)`), `useDevices`, `callAction`, `useRecording`, `useStream(device, stream, params)`, `Tile`, `NumberField`, `formatSI`, `formatNumber`, `parseFrequency`, `unitFor`. The file `laborchestra-widget.d.ts` next to the widgets has the exact types: read it, do not guess.
- **Styling:** Tailwind classes with the lab's theme tokens (`bg-panel`, `bg-field`, `text-muted`, `text-accent`, `border-line`, `text-bad`, ...); no `dark:` variants. Class names built from pieces (`` `bg-${c}-500` ``) are not found: write them out.
- A missing value is shown as `–`, never as 0.
- State is on the server: the component keeps no state that must survive a remount.
- Mistakes show in the widget's place (build errors with the line) and in `get_logs` (source `client`). A widget runs with the dashboard's rights: no `eval`, no loading code from the internet.
- Start from a template: dashboard, **Edit**, **Add widget**, **New widget…**. Do not overwrite an existing widget file.
