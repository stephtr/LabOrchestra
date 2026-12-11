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
			<span className="text-lg tabular-nums">{pressure == null ? '–' : pressure.toExponential(2)}<span className="ml-1 text-sm text-faint">mbar</span></span>
		</Tile>
	);
}
```

Rules:

- **`default` export** is the component; props are `{ id, device, info, props }`.
- **`meta`:** `title`; `size` `'main'` (fills a pane), `'S'` (small tile) or `'M'` (wider); `profile` (offer only for devices of that profile; omit for any device); `needsDevice: false` if it belongs to no device; `props`: settings of the instance, a list of `{ name, label, type: 'text'|'number'|'integer'|'boolean'|'select', default, options, min, max, help, unit }` (`unit: 'Hz'` lets the user type "5 MHz"; you get Hz).
- **Import only** from `react`, `react-dom` and `@laborchestra/widget`. The SDK: `useDevice(id)` (status, state, units, `.action(name, ...args)`), `useDevices` (renders at every update of any device: prefer `useDevice`), `callAction`, `useRecording`, `useStream(device, stream, params)`, `StartStop` (`<StartStop device={id} />`: Start/Stop of a device with `start`/`stop` and `running`, with the record switch of oscilloscopes and cameras), `useFlyout` and `Flyout` (a window over the page, opened from the widget: see below), `useWidgetSetting(name, default)` (a value the widget keeps itself, such as a step size: saved in the view for every client; never `localStorage`), `Tile`, `NumberField`, the dashboard's controls `Button` (variant `default`, `primary`, `ghost`, `danger`), `TextInput`, `Select`, `Segmented` (one of a few choices; with a value that is none of them, a row of preset buttons), `Checkbox`, `Slider` (`onCommit` when let go), `StatusDot` (tone `good`, `warn`, `bad`, `accent`, `muted`, `off`) and `ErrorText`, `formatSI`, `formatNumber`, `parseFrequency`, `unitFor`. The file `widgets/laborchestra-widget.d.ts` (the server keeps it there) has the exact types: read it, do not guess. `widgets/laborchestra-devices.d.ts` (written by the server from the running devices) adds each device's state and actions: `useDevice('gauge')` with the id written out is typed, `useDevice(device)` with an id from props is not. `useDevice(id)` is `undefined` while the device does not exist; its `state` is the device's state.
- **How the built-in small widgets look** (do the same): the `Tile`'s label is the channel's or device's name; one line under it with the value in `text-lg tabular-nums` and its unit in `text-sm text-faint` beside it; a state as a dot (`<span className="size-2 rounded-full bg-good" />`, `bg-warn`, `bg-bad`, `bg-faint` for off) with a short word in `text-sm`; at most one or two small controls in the line; everything else (more values, settings, start/stop) in a `Flyout` that a click on the tile opens (the turbo pump and camera window tiles).
- **Size `'S'` and `'M'` widgets look like the built-in ones: the root element is `<Tile label={...} testId="...">`**, and what you show goes inside it. Do not give the widget its own background, border, shadow, rounded corners, padding or height (`h-16`, `h-[60px]`, `bg-white`, `bg-gray-800`, `p-4` on the root): the dashboard gives it a slot of a fixed height (S 60 px, M 128 px; the width follows the content, at least 112 px), stretches its root to that height and cuts off what does not fit. `Tile` draws the card (`bg-panel`, `border-line`, the label in `text-xs text-muted` above) and centres one line of content under the label. An S tile has room for the label and **one line** of about `text-sm`–`text-lg` (an icon and a few values side by side, `gap-2`/`gap-3`, `whitespace-nowrap`, `tabular-nums`); more than that needs `'M'` (about 4 lines) or a `Flyout` opened by a click on the tile. A widget with buttons keeps them small (`h-7`, `text-sm`) inside the tile. Size `'main'` fills a pane and draws its own layout (`h-full`, `bg-panel`).
- **Sizes:** `'S'` is 60 px high, `'M'` 128 px; the width follows the content (at least 112 px). `'main'` fills a pane (resized by the user). Changing `meta.size` between `'S'` and `'M'` applies to widgets already placed as soon as the file is saved; between a small size and `'main'`, remove the placed widget and add it again (small and large widgets live in different places of a view).
- **Sharing code between widgets:** relative imports are bundled (`import { Dot } from './_shared/dot'`). A folder or file whose name starts with `_` (or is not snake_case) is not a widget itself, so put shared code in `widgets/_shared/`. Saving any file in `widgets/` rebuilds every widget. Tailwind sees all code that a widget bundles, shared files included. npm packages: `npm install` in `widgets/`; they are bundled into each widget that imports them.
- **Use the SDK's controls, never copies of the dashboard's classes:** a button, field, slider or status dot built from classes read out of the dashboard drifts from its look with the next update. Only what the SDK lacks is built with Tailwind and the colour tokens.
- **Styling:** Tailwind classes with the lab's theme tokens (`bg-panel`, `bg-field`, `text-muted`, `text-accent`, `border-line`, `text-bad`, ...); no `dark:` variants. The server finds class names as words in each widget's built code (so arbitrary values such as `w-[24rem]` work); class names built from pieces (`` `bg-${c}-500` ``) are not found: write them out.
- A missing value is shown as `–`, never as 0.
- **Colour tokens** (use these with `bg-`, `text-`, `border-`; each has a light and a dark value, so no `dark:`): backgrounds `ground` (the page), `panel` (a card, a tile), `raised` (a control or a block on a card), `hover`, `field` (an input), `plot` (behind a plot); `line` (borders); text `ink` (normal), `muted` (labels), `faint` (units, hints); `accent` (the active thing, links), `good`, `warn`, `bad` (states; with `/10` as a soft background: `bg-bad/10`).
- `Tile`'s `problem` only draws an amber outline and a warning icon: show the text of the error yourself (`useAction`'s `error`). `testId` names the tile for tests: make it unique, such as the widget name.
- `meta.description` (one line) is shown in the picker; keep the `title` short (about 16 characters): a long one is cut off.
- **Actions from a widget:** for a button use `const { run, error } = useAction(device)`: `run('vent', 0.02)` **never rejects**, a failure is kept in `error` (the device's message; null after the next success): show it. `d.action('vent', 0.02)` of `useDevice` returns the result and **rejects** with the device's error: catch it. `d.status` is one of `ready`, `degraded`, `starting`, `reconnecting`, `offline` (instrument unreachable, last values kept, actions refused), `error`, `stopped`, `waiting` (type `DeviceStatus`).
- **A window over the page** (details or a picture behind a small tile, like the camera window and the turbo pump's panel): `const flyout = useFlyout(id)`; put `ref={flyout.opener} onClick={flyout.toggle}` on the tile and render `{flyout.open && <Flyout flyout={flyout} title={device}>…</Flyout>}`. The user can move, fold, resize (`resizable={false}` for a panel of controls) and pin it; the browser keeps that. Render the content only while it is open, so a stream in it costs nothing when closed.
- State is on the server: the component keeps no state that must survive a remount.
- Mistakes show in the widget's place (build errors with the line) and in `get_logs` (source `client`). A widget runs with the dashboard's rights: no `eval`, no loading code from the internet.
- **Getting it onto a dashboard:** dashboard, **Edit layout** (before any view exists; it makes the first view, and the button then reads **Edit**), **Add widget**, click the widget's tile (a widget without `profile` is under "For any device", then it asks for the device, the first one is preselected), **Add**, **Done**. Do not edit `views/*.json` by hand. A widget with `profile` is offered under each device of that profile.
- Start from a template: dashboard, **Edit**, **Add widget**, **New widget…**. Do not overwrite an existing widget file.
