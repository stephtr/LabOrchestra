import { createContext, useContext } from 'react';
import { useOwnProp } from './dock';

/** The widget instance a runtime widget is rendered for: lets `useWidgetSetting` save into the view without the widget passing its id. */
export const WidgetInstanceContext = createContext<{ id: string; props: Record<string, unknown> } | null>(null);

/** A setting of this widget instance that the widget changes itself (a step size, a folded panel): saved in the view for every client when the widget is on a
 * dashboard, kept only while shown elsewhere (the picker's preview). Setting the default takes it out of the view. */
export function useWidgetSetting<T>(name: string, fallback: T): [T, (value: T) => void] {
	const instance = useContext(WidgetInstanceContext);
	return useOwnProp(instance?.id, instance?.props ?? {}, name, fallback);
}
