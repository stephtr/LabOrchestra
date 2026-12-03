import { useState } from 'react';
import { Button, Tooltip } from '@heroui/react';
import { IconPlug, IconPlugConnected, IconPlugConnectedX } from '@tabler/icons-react';

/**
 * Calls the device action `reconnect` (Picoscope: Reconnect(), Python devices: reconnect()).
 * Usage: <ReconnectButton action={action} isDisabled={!isConnected} />
 */
export function ReconnectButton({
	action,
	isDisabled,
	label = 'Reconnect device',
	className = 'h-12',
}: {
	action: (name: string) => unknown;
	isDisabled?: boolean;
	label?: string;
	className?: string;
}) {
	const [isReconnecting, setIsReconnecting] = useState(false);

	const reconnect = () => {
		setIsReconnecting(true);
		Promise.resolve(action('reconnect'))
			.catch((e) => console.error('Reconnect failed', e))
			.finally(() => setIsReconnecting(false));
	};

	return (
		<Tooltip content={label}>
			<Button
				isIconOnly
				className={className}
				aria-label={label}
				isDisabled={isDisabled}
				isLoading={isReconnecting}
				onPress={reconnect}
			>
				<IconPlugConnected size="1.4em" />
			</Button>
		</Tooltip>
	);
}

/**
 * Disconnect/Connect toggle for devices with `connect` and `disconnect` actions (Smaract, Elliptec).
 * Usage: <ConnectionToggleButton action={action} isDeviceConnected={state?.connected !== false} isDisabled={!isConnected} deviceName="Smaract" />
 */
export function ConnectionToggleButton({
	action,
	isDeviceConnected,
	isDisabled,
	deviceName = 'device',
	className = 'h-12',
}: {
	action: (name: string) => unknown;
	isDeviceConnected: boolean;
	isDisabled?: boolean;
	deviceName?: string;
	className?: string;
}) {
	const [isBusy, setIsBusy] = useState(false);
	const label = isDeviceConnected
		? `Disconnect ${deviceName}`
		: `Connect ${deviceName}`;

	const toggle = () => {
		setIsBusy(true);
		Promise.resolve(action(isDeviceConnected ? 'disconnect' : 'connect'))
			.catch((e) => console.error(`${label} failed`, e))
			.finally(() => setIsBusy(false));
	};

	return (
		<Tooltip content={label}>
			<Button
				isIconOnly
				className={className}
				color={isDeviceConnected ? 'default' : 'warning'}
				aria-label={label}
				isDisabled={isDisabled}
				isLoading={isBusy}
				onPress={toggle}
			>
				{isDeviceConnected ? (
					<IconPlugConnectedX size="1.4em" />
				) : (
					<IconPlug size="1.4em" />
				)}
			</Button>
		</Tooltip>
	);
}
