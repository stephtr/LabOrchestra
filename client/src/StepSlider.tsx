import { useEffect, useRef, useState } from 'react';

/** A slider over a list of values (steps, not a continuous range): the label and the chosen value above, some marks below.
 * The value is sent a moment after the slider has come to rest, not at every step on the way: a step may restart the hardware. */
export function StepSlider({ label, values, value, format, markFormat = format, marks = [], onCommit, disabled, testId }: {
	label: string;
	values: number[];
	value: number;
	format: (v: number) => string;
	/** Values (from `values`) that get a caption under the slider. */
	marks?: number[];
	/** How a mark is written (default: like the value). */
	markFormat?: (v: number) => string;
	onCommit: (v: number) => void;
	disabled?: boolean;
	testId?: string;
}) {
	// a value the server has that is not one of the steps: the nearest step
	const nearest = (v: number) => values.reduce((best, x, i) => (Math.abs(x - v) < Math.abs(values[best]! - v) ? i : best), values.indexOf(v) >= 0 ? values.indexOf(v) : 0);
	const [index, setIndex] = useState(() => nearest(value));
	const moving = useRef(false);
	useEffect(() => {
		if (!moving.current) setIndex(nearest(value));
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [value]);
	useEffect(() => {
		if (!moving.current) return;
		const timer = setTimeout(() => {
			moving.current = false;
			if (values[index] !== value) onCommit(values[index]!);
		}, 300);
		return () => clearTimeout(timer);
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [index]);
	// closed (the panel goes) while a change is still waiting: it is sent now, not lost
	const pending = useRef<() => void>(() => undefined);
	pending.current = () => {
		if (moving.current && values[index] !== value) onCommit(values[index]!);
		moving.current = false;
	};
	useEffect(() => () => pending.current(), []);
	const at = (i: number) => (values.length > 1 ? (i / (values.length - 1)) * 100 : 0);
	return (
		<label className="flex flex-col gap-1 text-sm">
			<span className="flex items-baseline justify-between">
				<span>{label}</span>
				<span className="tabular-nums text-ink" data-testid={testId && `${testId}-value`}>{format(values[index]!)}</span>
			</span>
			<input
				type="range"
				data-testid={testId}
				aria-label={label}
				aria-valuetext={format(values[index]!)}
				min={0}
				max={values.length - 1}
				step={1}
				value={index}
				disabled={disabled}
				className="lo-range w-full disabled:cursor-default disabled:opacity-40"
				style={{ '--fill': `${at(index)}%` } as React.CSSProperties}
				onChange={(e) => {
					moving.current = true;
					setIndex(Number(e.target.value));
				}}
			/>
			{/* a tick for every step, a longer one with a caption for the marks; inset by half the thumb (9 px), so they sit under its centre */}
			<span className="relative mx-[9px] h-1.5" aria-hidden>
				{values.map((v, i) => (
					<span key={i} className={`absolute top-0 w-px -translate-x-1/2 ${marks.includes(v) ? 'h-1.5 bg-muted' : 'h-1 bg-line'}`} style={{ left: `${at(i)}%` }} />
				))}
			</span>
			{marks.length > 0 && (
				<span className="relative mx-[9px] h-4 text-xs text-faint" aria-hidden>
					{marks.map((m) => {
						const i = values.indexOf(m);
						return i < 0 ? null : (
							<span key={m} className="absolute top-0 -translate-x-1/2 whitespace-nowrap tabular-nums" style={{ left: `${at(i)}%` }}>
								{markFormat(m)}
							</span>
						);
					})}
				</span>
			)}
		</label>
	);
}
