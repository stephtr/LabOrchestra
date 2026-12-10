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
- **`meta`:** `title`; `size` `'main'` (fills a pane), `'S'` (small tile) or `'M'` (wider); `profile` (offer only for devices of that profile; omit for any device); `needsDevice: false` if it belongs to no device; `props`: settings of the instance, a list of `{ name, label, type: 'text'|'number'|'integer'|'boolean'|'select', default, options, min, max, help, unit }` (`unit: 'Hz'` lets the user type "5 MHz"; you get Hz).
- **Import only** from `react`, `react-dom` and `@laborchestra/widget`. The SDK: `useDevice(id)` (status, state, units, `.action(name, ...args)`), `useDevices` (renders at every update of any device: prefer `useDevice`), `callAction`, `useRecording`, `useStream(device, stream, params)`, `StartStop` (`<StartStop device={id} />`: Start/Stop of a device with `start`/`stop` and `running`, with the record switch of oscilloscopes and cameras), `Tile`, `NumberField`, `formatSI`, `formatNumber`, `parseFrequency`, `unitFor`. The file `widgets/laborchestra-widget.d.ts` (the server keeps it there) has the exact types: read it, do not guess. `widgets/laborchestra-devices.d.ts` (written by the server from the running devices) adds each device's state and actions: `useDevice('gauge')` with the id written out is typed, `useDevice(device)` with an id from props is not. `useDevice(id)` is `undefined` while the device does not exist; its `state` is the device's state.
- **Styling:** Tailwind classes with the lab's theme tokens (`bg-panel`, `bg-field`, `text-muted`, `text-accent`, `border-line`, `text-bad`, ...); no `dark:` variants. Class names built from pieces (`` `bg-${c}-500` ``) are not found: write them out.
- A missing value is shown as `–`, never as 0.
- **Colour tokens** (use these with `bg-`, `text-`, `border-`): `ground`, `panel`, `raised`, `hover`, `field`, `plot`, `line`, `ink`, `muted`, `faint`, `accent`, `good`, `warn`, `bad`.
- `Tile`'s `problem` only draws an amber outline and a warning icon: show the text of the error yourself (`useAction`'s `error`). `testId` names the tile for tests: make it unique, such as the widget name.
- `meta.description` (one line) is shown in the picker; keep the `title` short (about 16 characters): a long one is cut off.
- **Actions from a widget:** `d.action('vent', 0.02)` returns a promise that rejects with the device's error message; catch it and show it. For a button use `const { run, error } = useAction(device)` and show `error`. Never leave the promise unhandled.
- State is on the server: the component keeps no state that must survive a remount.
- Mistakes show in the widget's place (build errors with the line) and in `get_logs` (source `client`). A widget runs with the dashboard's rights: no `eval`, no loading code from the internet.
- **Getting it onto a dashboard:** dashboard, **Edit layout** (before any view exists; it makes the first view, and the button then reads **Edit**), **Add widget**, click the widget's tile (a widget without `profile` is under "For any device", then it asks for the device, the first one is preselected), **Add**, **Done**. Do not edit `views/*.json` by hand. A widget with `profile` is offered under each device of that profile.
- Start from a template: dashboard, **Edit**, **Add widget**, **New widget…**. Do not overwrite an existing widget file.
