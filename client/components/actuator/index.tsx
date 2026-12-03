import { useControl } from '@/lib/controlHub';
import {
	IconDeviceGamepad2,
	IconPlayerStopFilled,
	IconSettings,
	IconX,
} from '@tabler/icons-react';
import {
	Button,
	Input,
	Popover,
	PopoverContent,
	PopoverTrigger,
	Select,
	SelectItem,
} from '@heroui/react';
import React from 'react';
import { FormattedNumericInput } from '../formattedNumberInput';
import {
	ConnectionToggleButton,
	ReconnectButton,
} from '@/components/reconnectButton';

type ActuatorMode = 'closed-loop' | 'open-loop' | 'scan';

interface ActuatorState {
	connected?: boolean;
	channels: Array<{
		type: 'linear' | 'rotation';
		targetPosition: number;
		actualPosition: number;
		mode: ActuatorMode;
		supportedModes: ActuatorMode[];
		velocity?: number;
	}>;
	gamepad?: {
		available: boolean; // XInput gefunden
		enabled: boolean; // Controller-Steuerung an
		connected: boolean; // Controller angesteckt
		stepSize: number; // µm
		speed: number; // µm/s bei Vollausschlag
	};
}

const umFormatter = new Intl.NumberFormat(undefined, {
	minimumFractionDigits: 3,
	maximumFractionDigits: 3,
});

function formatPosition(position: number) {
	return `${umFormatter.format(position)} µm`;
}

function getUnitForMode(mode: ActuatorMode) {
	switch (mode) {
		case 'closed-loop':
			return ' nm';
		case 'open-loop':
			return ' steps';
		case 'scan':
			return ' mV';
		default:
			return '';
	}
}

function formatSetting(value: number) {
	return String(Number(value.toPrecision(4)));
}

// Zahl, die erst bei Enter oder beim Verlassen des Felds übernommen wird
function SettingInput({
	label,
	unit,
	value,
	isDisabled,
	onCommit,
}: {
	label: string;
	unit: string;
	value: number;
	isDisabled?: boolean;
	onCommit: (value: number) => void;
}) {
	const [text, setText] = React.useState(formatSetting(value));
	const [isEditing, setIsEditing] = React.useState(false);

	React.useEffect(() => {
		if (!isEditing) setText(formatSetting(value));
	}, [value, isEditing]);

	const commit = () => {
		setIsEditing(false);
		const parsed = Number(text.replace(',', '.'));
		if (Number.isFinite(parsed) && parsed > 0) {
			if (parsed !== value) onCommit(parsed);
		} else {
			setText(formatSetting(value));
		}
	};

	return (
		<Input
			size="sm"
			label={label}
			value={text}
			inputMode="decimal"
			isDisabled={isDisabled}
			onValueChange={(next) => {
				setIsEditing(true);
				setText(next);
			}}
			onBlur={commit}
			onKeyDown={(event) => {
				if (event.key === 'Enter') (event.target as HTMLInputElement).blur();
			}}
			endContent={
				<span className="text-small text-default-400 whitespace-nowrap">
					{unit}
				</span>
			}
			className="w-32"
		/>
	);
}

export function ActuatorButton() {
	const { isConnected, state, action } = useControl<ActuatorState>('smaract');
	const [isExtended, setIsExtended] = React.useState(false);
	const scalingFactor = 1000;
	const isDeviceConnected = state?.connected !== false;
	const gamepad = state?.gamepad;
	let gamepadHint: string | null = null;
	if (gamepad && !gamepad.available) gamepadHint = 'XInput nicht verfügbar';
	else if (gamepad?.enabled && !gamepad.connected)
		gamepadHint = 'Kein Controller gefunden – USB prüfen';
	return (
		<Popover
			backdrop="transparent"
			placement="right-end"
			showArrow
			shouldCloseOnBlur={false}
			shouldCloseOnInteractOutside={() => false}
			shouldCloseOnScroll={false}
			isOpen={isExtended}
			onOpenChange={(open) => setIsExtended(open)}
		>
			<PopoverTrigger>
				<Button
					variant="flat"
					color={isDeviceConnected ? 'default' : 'warning'}
					title={isDeviceConnected ? undefined : 'Smaract disconnected'}
					className="w-full min-h-12 h-auto leading-none px-2 py-1 grid grid-cols-[1.5em_1fr] tabular-nums justify-items-end"
				>
					{state &&
						state.channels.map((channel, index) => (
							// eslint-disable-next-line react/no-array-index-key
							<React.Fragment key={index}>
								<span>{index}:</span>
								<span>
									{formatPosition(channel.actualPosition)}
								</span>
							</React.Fragment>
						))}
				</Button>
			</PopoverTrigger>
			<PopoverContent className="grid gap-2 py-2">
				<div className="flex items-center justify-between font-bold">
					<span />
					Actuator Control
					<Button
						onPress={() => setIsExtended(false)}
						variant="light"
						className="px-2 py-2 min-w-0 h-auto"
					>
						<IconX />
					</Button>
				</div>
				{state &&
					state.channels.map((channel, index) => (
						<FormattedNumericInput
							// eslint-disable-next-line react/no-array-index-key
							key={index}
							value={Math.round(
								channel.targetPosition * scalingFactor,
							)}
							label={`Channel ${index}`}
							onChange={(value) =>
								action(
									'move_to',
									index,
									value / scalingFactor,
									channel.mode,
								)
							}
							className="max-w-48"
							endContent={
								<>
									{getUnitForMode(channel.mode)}
									<Popover backdrop="opaque">
										<PopoverTrigger>
											<Button
												isIconOnly
												className="self-center"
												variant="light"
											>
												<IconSettings size="1.4em" />
											</Button>
										</PopoverTrigger>
										<PopoverContent
											aria-label="Channel settings"
											className="grid gap-2 py-2"
										>
											<div className="font-bold">
												Channel {index} settings
											</div>
											{channel.supportedModes.length >
												0 && (
												<Select
													label="Move mode"
													selectedKeys={
														new Set([channel.mode])
													}
													onSelectionChange={(
														selectedKeys,
													) =>
														action(
															'set_mode',
															index,
															Array.from(
																selectedKeys,
															)[0],
														)
													}
												>
													{channel.supportedModes.map(
														(mode) => (
															<SelectItem
																key={mode}
															>
																{mode.replaceAll(
																	'-',
																	' ',
																)}
															</SelectItem>
														),
													)}
												</Select>
											)}
											{channel.velocity !== undefined && (
												<FormattedNumericInput
													label="Velocity"
													value={
														channel.velocity *
														scalingFactor
													}
													onChange={(val) =>
														action(
															'set_velocity',
															index,
															val / scalingFactor,
															channel.mode,
														)
													}
													endContent={`${getUnitForMode(
														channel.mode,
													)}/s`}
													className="max-w-48"
												/>
											)}
										</PopoverContent>
									</Popover>
								</>
							}
						/>
					))}
				{gamepad && (
					<div className="grid gap-1">
						<div className="flex items-center gap-2">
							<Button
								variant="flat"
								color={
									gamepad.enabled
										? gamepad.connected
											? 'success'
											: 'warning'
										: 'default'
								}
								startContent={<IconDeviceGamepad2 />}
								isDisabled={!isConnected || !gamepad.available}
								onPress={() =>
									action(gamepad.enabled ? 'gamepad_off' : 'gamepad_on')
								}
								className="h-12 min-w-36"
							>
								{gamepad.enabled ? 'Controller an' : 'Controller aus'}
							</Button>
							<SettingInput
								label="Schrittweite"
								unit="µm"
								value={gamepad.stepSize}
								isDisabled={!isConnected}
								onCommit={(value) => action('gamepad_set_step', value)}
							/>
							<SettingInput
								label="Geschwindigkeit"
								unit="µm/s"
								value={gamepad.speed}
								isDisabled={!isConnected}
								onCommit={(value) => action('gamepad_set_speed', value)}
							/>
						</div>
						{gamepadHint && (
							<span className="text-tiny text-warning">{gamepadHint}</span>
						)}
					</div>
				)}
				<div className="flex gap-2">
					<Button
						color="danger"
						variant="flat"
						className="flex-1"
						startContent={<IconPlayerStopFilled />}
						isDisabled={!isDeviceConnected}
						onPress={() => action('stop')}
					>
						Stop movement
					</Button>
					<ReconnectButton
						action={action}
						isDisabled={!isConnected}
						label="Reconnect Smaract"
						className="h-10"
					/>
					<ConnectionToggleButton
						action={action}
						isDeviceConnected={isDeviceConnected}
						isDisabled={!isConnected}
						deviceName="Smaract"
						className="h-10"
					/>
				</div>
			</PopoverContent>
		</Popover>
	);
}
