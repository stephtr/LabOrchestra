// The live examples of the widget SDK's components, on the reference page (docs/gen/generate.py shows the source of each function under its example).
// Write them as a widget would: import from '@laborchestra/widget' (in the docs an alias of ./widget.ts, which the generator writes) and nothing else.
// A device's action is stood in for by `pretend`, which settles after a moment; StartStop's device is simulated (./standIns.tsx).
import { useState } from 'react';
import { Button, Checkbox, ErrorText, Flyout, formatSI, NumberField, parseFrequency, Segmented, Select, Slider, StartStop, StatusDot, TextInput, Tile, useFlyout } from '@laborchestra/widget';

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

export function TextInputExample() {
	const [name, setName] = useState('chamber');
	return <TextInput className="w-56" value={name} onChange={(e) => setName(e.target.value)} placeholder="Name" />;
}

export function SelectExample() {
	const [mode, setMode] = useState('remote');
	return (
		<Select className="w-56" value={mode} onChange={(e) => setMode(e.target.value)}>
			<option value="local">Local</option>
			<option value="remote">Remote</option>
			<option value="serial">Serial</option>
		</Select>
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

export function CheckboxExample() {
	const [on, setOn] = useState(true);
	return <Checkbox checked={on} onChange={setOn} label="Normalise power" />;
}

export function SliderExample() {
	const [power, setPower] = useState(-10);
	return (
		<div className="flex w-72 items-center gap-3">
			{/* the value stays where it was let go until the action returns */}
			<Slider label="Power" value={power} min={-40} max={10} step={1} onCommit={async (v) => { await pretend(); setPower(v); }} />
			<span className="w-16 text-right text-sm tabular-nums">{power} dBm</span>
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
		<Tile label="Chamber" testId="chamber">
			<span className="text-lg tabular-nums">{(3.2e-7).toExponential(1)} mbar</span>
		</Tile>
	);
}

export function NumberFieldExample() {
	const [frequency, setFrequency] = useState(1.5e6);
	return (
		<Tile label="Frequency" testId="frequency">
			{/* type "2.5 MHz"; Enter or leaving the field sends it */}
			<NumberField value={frequency} format={(v) => formatSI(v, 'Hz')} parse={parseFrequency} onCommit={setFrequency} testId="frequency-input" label="Frequency" />
		</Tile>
	);
}

export function FlyoutExample() {
	const flyout = useFlyout('docs-example');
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
