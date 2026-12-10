import { createContext, ReactNode, useContext, useState } from 'react';

/** Lets a widget show the small widgets that the user put into it (its "dock"): the dashboard provides it, the widget calls it with its own
 *  instance id where it has room (the lower left of the oscilloscope) and gets nothing outside a dashboard. */
export type Dock = { render: (instanceId: string) => ReactNode; /** How many small widgets the widget holds (it makes room for them). */ count: (instanceId: string) => number };
export const DockContext = createContext<Dock | null>(null);

/** Lets a widget change its own settings (props of its instance in the view, saved for every client), e.g. the features pinned to the camera's column; null outside a dashboard. */
export const OwnPropsContext = createContext<((instanceId: string, props: Record<string, unknown>) => void) | null>(null);

/** One of a widget's own settings (a prop of its instance, such as a collapsed panel): saved in the view for every client when the widget is on a
 * dashboard, else kept only while it is shown. Setting the default value takes the prop out. */
export function useOwnProp<T>(instanceId: string | undefined, props: Record<string, unknown>, name: string, fallback: T): [T, (value: T) => void] {
	const save = useContext(OwnPropsContext);
	const [local, setLocal] = useState<T>(fallback);
	if (save && instanceId) {
		const value = name in props ? (props[name] as T) : fallback;
		return [value, (next) => {
			const { [name]: _, ...rest } = props;
			save(instanceId, next === fallback ? rest : { ...rest, [name]: next });
		}];
	}
	return [local, setLocal];
}
