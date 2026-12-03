import { Key, useCallback, useEffect } from 'react';
import {
	Button,
	ButtonGroup,
	Popover,
	PopoverContent,
	PopoverTrigger,
	Select,
	SelectItem,
	Tab,
	Tabs,
} from '@heroui/react';
import { IconChevronDown, IconSettingsFilled } from '@tabler/icons-react';
import { useControl } from '@/lib/controlHub';
import { VerticalControlBar } from './verticalControlBar';
import { OscilloscopeChart } from './oscilloscopeChart';
import { StateSlider } from '../stateSlider';
import { ReconnectButton } from '../reconnectButton';
import {
	OscilloscopeState,
	fftAveragingMarksFor,
	fftAveragingTimeInms,
	fftFrequencies,
	fftLengthValues,
	fftWindowFunctions,
	formatAveragingTime,
	formatFrequency,
	datapointsToSaveOptions,
	formatDatapoints,
} from './utils';

export function Oscilloscope({
	topContent,
	sideContent,
	deviceId,
	frequencyOffset = 0,
}: {
	topContent?: React.ReactNode;
	sideContent?: React.ReactNode;
	deviceId: string;
	frequencyOffset?: number;
}) {
	const { isConnected, action, state } =
		useControl<OscilloscopeState>(deviceId);
	// live demodulation (Picoscope 5000a): fields set by the server
	const demodState = state as
		| (OscilloscopeState & {
				supportsDemod?: boolean;
				demodCarrierFrequency?: number;
		  })
		| undefined;
	const displayMode = state?.displayMode as string | undefined;
	const isDemod = displayMode === 'demod';
	// nominal carrier for the demodulation = heterodyne frequency (0 → server takes the strongest peak)
	useEffect(() => {
		if (isConnected && isDemod) action('setDemodCarrier', frequencyOffset);
	}, [isConnected, isDemod, frequencyOffset, action]);
	const selectionChangeHandler = useCallback(
		(mode: Key) => {
			action('setDisplayMode', mode);
		},
		[action],
	);
	const fftAveragingChangeHandler = useCallback(
		(mode: Key) => {
			action('setAveragingMode', mode);
		},
		[action],
	);
	return (
		<div className="h-full grid grid-cols-[10rem_1fr] grid-rows-[3.5rem_1fr] overflow-hidden">
			<VerticalControlBar deviceId={deviceId} className="row-span-2">
				{sideContent}
			</VerticalControlBar>
			<div className="col-start-2 row-start-1 flex items-center mr-1 gap-2">
				<Tabs
					isDisabled={!isConnected}
					selectedKey={state?.displayMode}
					onSelectionChange={selectionChangeHandler}
				>
					{[
						<Tab title="Time trace" key="time" />,
						<Tab title="FFT" key="fft" />,
						...(demodState?.supportsDemod
							? [<Tab title="Demod" key="demod" />]
							: []),
					]}
				</Tabs>
				{(displayMode === 'fft' || isDemod) && (
					<ButtonGroup variant="flat">
						<Button
							className="w-full h-12"
							onPress={() => action('resetFFTStorage')}
							isDisabled={!state}
						>
							FFT
						</Button>
						<Popover placement="bottom">
							<PopoverTrigger>
								<Button
									isIconOnly
									className="h-12"
									isDisabled={!state}
								>
									<IconChevronDown />
								</Button>
							</PopoverTrigger>
							<PopoverContent
								aria-label="FFT settings"
								className="w-[300px] items-start gap-3 py-2 px-3"
							>
								<h2 className="text-xl">FFT Settings</h2>
								<StateSlider
									label="Frequency"
									state={state}
									action={action}
									variableName="fftFrequency"
									actionName="setFFTFrequency"
									values={fftFrequencies}
									marks={[1e3, 1e6]}
									formatter={formatFrequency}
								/>
								<StateSlider
									label="Averaging duration"
									className="mt-2"
									state={state}
									action={action}
									variableName="fftAveragingDurationInMilliseconds"
									actionName="setFFTAveragingDuration"
									values={fftAveragingTimeInms}
									marks={fftAveragingMarksFor}
									formatter={formatAveragingTime}
								/>
								<div className="mt-2 mb-1">Averaging mode</div>
								<Tabs
									isDisabled={!isConnected}
									selectedKey={state?.fftAveragingMode}
									onSelectionChange={
										fftAveragingChangeHandler
									}
								>
									<Tab title="Precision" key="prefer-data" />
									<Tab
										title="Prefer display speed"
										key="prefer-display"
									/>
								</Tabs>
								<StateSlider
									label="Bin count"
									className="mt-2"
									state={state}
									action={action}
									variableName="fftLength"
									actionName="setFFTBinCount"
									values={fftLengthValues}
								/>
								<Select
									label="Window function"
									labelPlacement="outside"
									className="pt-2"
									selectedKeys={
										state ? [state.fftWindowFunction] : []
									}
									onChange={(e) =>
										action(
											'setFFTWindowFunction',
											e.target.value,
										)
									}
								>
									{fftWindowFunctions.map((f) => (
										<SelectItem
											key={f.value}
											value={f.value}
										>
											{f.label}
										</SelectItem>
									))}
								</Select>
							</PopoverContent>
						</Popover>
					</ButtonGroup>
				)}
				{isDemod && !!demodState?.demodCarrierFrequency && (
					<span
						className="text-xs text-default-500 tabular-nums"
						title="Gemessene Trägerfrequenz der Demodulation"
					>
						Träger{' '}
						{(demodState.demodCarrierFrequency / 1e6).toFixed(6)} MHz
						{frequencyOffset > 0 &&
							` (${demodState.demodCarrierFrequency - frequencyOffset >= 0 ? '+' : '−'}${Math.abs(
								demodState.demodCarrierFrequency - frequencyOffset,
							).toFixed(0)} Hz)`}
					</span>
				)}
				<Popover>
					<PopoverTrigger>
						<Button
							isIconOnly
							className="h-12"
							isDisabled={!isConnected}
						>
							<IconSettingsFilled size="1.4em" />
						</Button>
					</PopoverTrigger>
					<PopoverContent
						aria-label="Oscilloscope settings"
						className="w-[300px] items-start py-2 px-3 gap-2"
					>
						<h2 className="text-xl mb-2">Oscilloscope settings</h2>
						<StateSlider
							state={state}
							action={action}
							variableName="datapointsToSnapshot"
							actionName="setDatapointsToSnapshot"
							values={datapointsToSaveOptions}
							label="Datapoints to save"
							marks={[
								10_000, 100_000, 1_000_000, 10_000_000,
								100_000_000,
							]}
							formatter={formatDatapoints}
						/>
						{state && (
							<p className="italic opacity-50 place-self-center">
								this correspond to{' '}
								{(
									state.datapointsToSnapshot /
									(2 * state.fftFrequency)
								).toLocaleString()}{' '}
								s
							</p>
						)}
					</PopoverContent>
				</Popover>
				<ReconnectButton
					action={action}
					isDisabled={!isConnected}
					label="Reconnect oscilloscope"
				/>
				{topContent}
			</div>
			<main className="col-start-2 row-start-2 overflow-hidden">
				<OscilloscopeChart
					state={state}
					deviceId={deviceId}
					frequencyOffset={frequencyOffset}
				/>
			</main>
		</div>
	);
}
