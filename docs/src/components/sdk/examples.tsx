// The live examples of the widget SDK's components, on the reference page (docs/gen/generate.py shows the source of each function under its example).
// Write them as a widget would: import from '@laborchestra/widget' (in the docs an alias of ./widget.ts, which the generator writes) and nothing else.
// A device's action is stood in for by `pretend`, which settles after a moment; StartStop's device is simulated (./standIns.tsx).
import { useState } from 'react';
import { Button, ErrorText, Flyout, NumberField, Segmented, Slider, StartStop, StatusDot, Tile, useFlyout } from '@laborchestra/widget';

const pretend = (ms = 600) => new Promise((resolve) => setTimeout(resolve, ms));

export function ButtonExample() {
	return (
		<div className="flex flex-wrap gap-2">
			<Button>Default</Button>
			<Button variant="primary">Primary</Button>
			<Button variant="ghost">Ghost</Button>
			<Button variant="danger">Danger</Button>
			<Button disabled>Disabled</Button>
		</div>
	);
}

export function SegmentedExample() {
	const [view, setView] = useState('trace');
	const [step, setStep] = useState('2.5');
	return (
		<div className="flex flex-col items-start gap-3">
			<Segmented label="View" value={view} onChange={setView} options={[{ value: 'trace', label: 'Time trace' }, { value: 'fft', label: 'FFT' }]} />
			{/* a value that is none of the options: a row of presets */}
			<Segmented label="Step" value={step} onChange={setStep} options={[{ value: '1', label: '1' }, { value: '10', label: '10' }, { value: '100', label: '100' }]} />
		</div>
	);
}

export function SliderExample() {
	const [power, setPower] = useState(-10);
	const [range, setRange] = useState(1000);
	const volts = (mV: number) => (mV < 1000 ? `${mV} mV` : `${mV / 1000} V`);
	return (
		<div className="flex w-72 flex-col gap-5">
			<div className="flex items-center gap-3">
				{/* the value stays where it was let go until the action returns */}
				<Slider label="Power" value={power} min={-40} max={10} step={1} onCommit={async (v) => { await pretend(); setPower(v); }} />
				<span className="flex-none whitespace-nowrap text-right text-sm tabular-nums">{power} dBm</span>
			</div>
			{/* steps instead of a range, with captions under some of them */}
			<Slider label="Range" showLabel values={[50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]} value={range} format={(mV) => `± ${volts(mV)}`}
				marks={[100, 1000, 10000]} markFormat={volts} onCommit={async (mV) => { await pretend(); setRange(mV); }} />
		</div>
	);
}

export function StatusDotExample() {
	return (
		<div className="flex flex-wrap gap-4">
			<StatusDot tone="good" label="running" />
			<StatusDot tone="busy" label="ramping up" pulse />
			<StatusDot tone="warn" label="standby" />
			<StatusDot tone="bad" label="error" />
			<StatusDot tone="muted" label="stopped" />
			<StatusDot tone="off" label="off" />
		</div>
	);
}

export function ErrorTextExample() {
	return <ErrorText>The power must be between -40 and 10 dBm.</ErrorText>;
}

export function TileExample() {
	return (
		<Tile label="Chamber">
			<span className="text-lg tabular-nums">{(3.2e-7).toExponential(1)} mbar</span>
		</Tile>
	);
}

export function NumberFieldExample() {
	const [frequency, setFrequency] = useState(1.5e6);
	return (
		<Tile label="Frequency">
			{/* type "2.5" (in the prefix shown) or "2.5 GHz"; Enter or leaving the field sends it. Arrow up and down change the digit left of the caret */}
			<NumberField value={frequency} unit="Hz" onCommit={setFrequency} label="Frequency" className="w-36 rounded-md" />
		</Tile>
	);
}

export function FlyoutExample() {
	const flyout = useFlyout(); // the window of this widget instance
	return (
		<>
			<Button ref={flyout.opener} onClick={flyout.toggle}>Pump details…</Button>
			{flyout.open && (
				<Flyout flyout={flyout} title="Turbo pump" extra={<StatusDot tone="good" label="running" small />} resizable={false} width={320}>
					<div className="space-y-1 p-3 text-sm">
						<p>Speed: 1500 Hz</p>
						<p className="text-muted">Move it by its title, fold it, pin it. Not pinned, a click outside or Escape closes it.</p>
					</div>
				</Flyout>
			)}
		</>
	);
}

export function StartStopExample() {
	// it fills its width: here a column as wide as the oscilloscope's
	return (
		<div className="w-40">
			<StartStop device="camera" />
		</div>
	);
}

// the colours of client/src/tokens.css, light and dark side by side (the generator checks that every token is here; class names written out, so
// that Tailwind finds them)
const COLOURS: { group: string; tokens: [string, string][] }[] = [
	{ group: 'Backgrounds', tokens: [['bg-ground', 'the page'], ['bg-panel', 'a card, a tile'], ['bg-raised', 'a control or block on a card'], ['bg-hover', 'under the pointer'], ['bg-field', 'an input'], ['bg-plot', 'behind a plot']] },
	{ group: 'Lines and text', tokens: [['bg-line', 'borders: border-line'], ['bg-ink', 'text: text-ink'], ['bg-muted', 'labels: text-muted'], ['bg-faint', 'units, hints: text-faint']] },
	{ group: 'States', tokens: [['bg-accent', 'the active thing, links'], ['bg-good', 'running, ok'], ['bg-warn', 'needs a look'], ['bg-bad', 'an error'], ['bg-busy', 'under way']] },
	{ group: 'Brand', tokens: [['bg-brand', 'the primary button'], ['bg-gold', 'highlights of the logo']] },
];

export function ColoursExample() {
	return (
		<div className="grid gap-4 sm:grid-cols-2">
			{(['lo-light', 'lo-dark'] as const).map((scheme) => (
				<div key={scheme} className={`${scheme} flex flex-col gap-3 rounded-lg border border-line bg-ground p-3 text-ink`}>
					<div className="text-xs font-semibold text-muted">{scheme === 'lo-light' ? 'Light' : 'Dark'}</div>
					{COLOURS.map(({ group, tokens }) => (
						<div key={group} className="flex flex-col gap-1">
							<div className="text-xs text-faint">{group}</div>
							{tokens.map(([cls, use]) => (
								<div key={cls} className="flex items-center gap-2 text-sm">
									<span className={`${cls} size-5 flex-none rounded border border-line`} />
									<code className="w-20 flex-none text-xs">{cls.slice(3)}</code>
									<span className="truncate text-xs text-muted">{use}</span>
								</div>
							))}
						</div>
					))}
				</div>
			))}
		</div>
	);
}
