import { createContext, type CSSProperties, useContext, useEffect, useRef, useState } from 'react';
import { useOwnProp } from './dock';

/** Controls of the widget SDK that the dashboard has no plain component for (the others are re-exported from ui.tsx by widget-sdk.tsx). */

/** The widget instance a runtime widget is rendered for: lets `useWidgetSetting` save into the view without the widget passing its id. */
export const WidgetInstanceContext = createContext<{ id: string; props: Record<string, unknown> } | null>(null);

/** A setting of this widget instance that the widget changes itself (a step size, a folded panel): saved in the view for every client when the widget is on a
 * dashboard, kept only while shown elsewhere (the picker's preview). Setting the default takes it out of the view. */
export function useWidgetSetting<T>(name: string, fallback: T): [T, (value: T) => void] {
	const instance = useContext(WidgetInstanceContext);
	return useOwnProp(instance?.id, instance?.props ?? {}, name, fallback);
}

/** A checkbox with its label, in the dashboard's look. */
export function Checkbox({ checked, onChange, label, disabled, testId }: { checked: boolean; onChange: (checked: boolean) => void; label: string; disabled?: boolean; testId?: string }) {
	return (
		<label className={`inline-flex items-center gap-2 text-sm ${disabled ? 'opacity-40' : 'cursor-pointer'}`}>
			<input type="checkbox" className="size-4 accent-accent" checked={checked} disabled={disabled} data-testid={testId} onChange={(e) => onChange(e.target.checked)} />
			{label}
		</label>
	);
}

/** A slider in the dashboard's look. `onCommit` is called when it is let go (pointer up, or a key), not at every step: an action per step would flood the
 * device. `onChange` (optional) follows the thumb. While it is dragged, a new `value` from the device does not move it. */
export function Slider({ value, min, max, step = 'any', onCommit, onChange, label, disabled, small, testId }: {
	value: number;
	min: number;
	max: number;
	step?: number | 'any';
	onCommit: (value: number) => void;
	onChange?: (value: number) => void;
	/** for screen readers */
	label: string;
	disabled?: boolean;
	/** a thinner track and thumb */
	small?: boolean;
	testId?: string;
}) {
	const [moving, setMoving] = useState<number | null>(null);
	const latest = useRef<number | null>(null);
	latest.current = moving;
	useEffect(() => () => { if (latest.current !== null && latest.current !== value) onCommit(latest.current); }, []); // eslint-disable-line react-hooks/exhaustive-deps
	const shown = moving ?? value;
	const fill = max > min ? Math.min(100, Math.max(0, ((shown - min) / (max - min)) * 100)) : 0;
	const commit = () => {
		if (moving === null) return;
		setMoving(null);
		if (moving !== value) onCommit(moving);
	};
	return (
		<input
			type="range"
			aria-label={label}
			data-testid={testId}
			min={min}
			max={max}
			step={step}
			value={shown}
			disabled={disabled}
			className={`lo-range ${small ? 'lo-range-small' : ''} w-full disabled:cursor-default disabled:opacity-40`}
			style={{ '--fill': `${fill}%` } as CSSProperties}
			onChange={(e) => {
				const next = Number(e.target.value);
				setMoving(next);
				onChange?.(next);
			}}
			onPointerUp={commit}
			onKeyUp={commit}
			onBlur={commit}
		/>
	);
}

const DOT = { good: 'bg-good', warn: 'bg-warn', bad: 'bg-bad', accent: 'bg-accent', off: 'bg-faint' } as const;

/** A state as a coloured dot, with a short word beside it if given: good (running, ok), warn, bad (error), accent (busy), off. */
export function StatusDot({ tone, label, pulse, testId }: { tone: keyof typeof DOT; label?: string; pulse?: boolean; testId?: string }) {
	return (
		<span className="inline-flex items-center gap-1.5 text-sm" data-testid={testId} data-tone={tone}>
			<span className={`size-2 flex-none rounded-full ${DOT[tone]} ${pulse ? 'animate-pulse' : ''}`} />
			{label}
		</span>
	);
}
