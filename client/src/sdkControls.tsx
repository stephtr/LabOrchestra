import { createContext, useContext, type ComponentProps } from 'react';
import { useOwnProp } from './dock';
import { Flyout, useFlyout, type FlyoutHandle } from './FloatingPanel';

/** The widget instance a runtime widget is rendered for: lets `useWidgetSetting` and `useFlyout` of the SDK find their instance without the widget passing its id. */
export const WidgetInstanceContext = createContext<{ id: string; props: Record<string, unknown> } | null>(null);

/** A setting of this widget instance that the widget changes itself (a step size, a folded panel): saved in the view for every client when the widget is on a
 * dashboard, kept only while shown elsewhere (the picker's preview). Setting the default takes it out of the view. */
export function useWidgetSetting<T>(name: string, fallback: T): [T, (value: T) => void] {
	const instance = useContext(WidgetInstanceContext);
	return useOwnProp(instance?.id, instance?.props ?? {}, name, fallback);
}

/** The SDK's `useFlyout`: the window belongs to the widget instance, so two instances of a widget have their own place and size. `name` only for a widget
 * with more than one window. */
export function useSdkFlyout(name?: string): FlyoutHandle {
	const instance = useContext(WidgetInstanceContext);
	const key = instance ? (name === undefined ? instance.id : `${instance.id}:${name}`) : (name ?? 'flyout');
	return useFlyout(key);
}

/** The SDK's `Flyout`: its content is on the body, outside the widget, so it gets the widget's look of plain form elements (`lo-widget`) again. */
export function SdkFlyout({ children, ...rest }: ComponentProps<typeof Flyout>) {
	return (
		<Flyout {...rest}>
			<div className="lo-widget contents">{children}</div>
		</Flyout>
	);
}
