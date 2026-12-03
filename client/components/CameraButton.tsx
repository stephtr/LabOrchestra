import { useControl } from '@/lib/controlHub';
import { useStableFrame } from '@/lib/useStableFrame';
import {
	IconCamera,
	IconDeviceFloppy,
	IconLock,
	IconLockOpen,
	IconPlayerRecordFilled,
	IconPlayerStopFilled,
	IconX,
	IconZoomReset,
} from '@tabler/icons-react';
import {
	Button,
	Input,
	Popover,
	PopoverContent,
	PopoverTrigger,
	Slider,
} from '@heroui/react';
import React from 'react';
import { ReconnectButton } from '@/components/reconnectButton';

interface CameraState {
	connected: boolean;
	streaming: boolean;
	exposureUs: number;
	exposureMin: number;
	exposureMax: number;
	maxCount: number;
	saturation: number;
	score: number;
	scoreThreshold: number;
	fps: number;
	fpsLimit: number;
	average: number;
	autoLevels: boolean;
	levels: number[];
	roi: number[] | null;
	sensor: number[];
	recording: boolean;
	videoSeconds: number;
	videoFile: string;
	frameId: number;
	frame: string | null;
	model: string;
}

interface DragState {
	x0: number;
	y0: number;
	x1: number;
	y1: number;
}

const EXP_SLIDER_MIN_US = 10; // Schieberegler-Bereich (wird auf die Kamera-Grenzen beschnitten)
const EXP_SLIDER_MAX_US = 1_000_000;

function formatExposure(us: number) {
	if (us < 1000) return `${us.toFixed(0)} µs`;
	if (us < 1_000_000) return `${(us / 1000).toFixed(us < 10_000 ? 2 : 1)} ms`;
	return `${(us / 1e6).toFixed(2)} s`;
}

/** Text mit fester Breite, damit sich wechselnde Zahlen nicht auf das Layout auswirken */
function Fixed({ w, children, className = '' }: { w: string; children: React.ReactNode; className?: string }) {
	return (
		<span className={`inline-block shrink-0 whitespace-nowrap ${className}`} style={{ width: w }}>
			{children}
		</span>
	);
}

/** Slider, der beim Ziehen lokal mitlaeuft und erst beim Loslassen an den Server schickt */
function LiveSlider({
	value,
	onCommit,
	format,
	...props
}: {
	label: string;
	minValue: number;
	maxValue: number;
	step: number;
	value: number;
	onCommit: (value: number) => void;
	format?: (value: number) => string;
	className?: string;
	isDisabled?: boolean;
}) {
	const [local, setLocal] = React.useState<number | null>(null);
	React.useEffect(() => setLocal(null), [value]); // Serverwert angekommen
	const shown = local ?? value;
	const one = (v: number | number[]) => (Array.isArray(v) ? v[0] : v);
	return (
		<Slider
			size="sm"
			{...props}
			value={shown}
			getValue={format ? () => format(shown) : undefined}
			onChange={(v) => setLocal(one(v))}
			onChangeEnd={(v) => onCommit(one(v))}
		/>
	);
}

/** Zahleneingabe, uebernimmt bei Enter oder beim Verlassen des Felds (Komma geht auch) */
function CommitInput({
	value,
	onCommit,
	unit,
	className,
	isDisabled,
}: {
	value: number | undefined;
	onCommit: (value: number) => void;
	unit: string;
	className?: string;
	isDisabled?: boolean;
}) {
	const [text, setText] = React.useState<string | null>(null);
	const shown = text ?? (value === undefined ? '' : String(Number(value.toPrecision(4))));
	const commit = () => {
		if (text === null) return;
		const v = parseFloat(text.replace(',', '.'));
		setText(null);
		if (Number.isFinite(v) && v > 0) onCommit(v);
	};
	return (
		<Input
			size="sm"
			aria-label={unit}
			className={className}
			value={shown}
			onValueChange={setText}
			onBlur={commit}
			onKeyDown={(e) => {
				if (e.key === 'Enter') commit();
			}}
			endContent={<span className="text-tiny text-default-400">{unit}</span>}
			isDisabled={isDisabled}
		/>
	);
}

export function CameraButton() {
	const { isConnected, state, action } = useControl<CameraState>('baumer');
	const [isOpen, setIsOpen] = React.useState(false);
	const [drag, setDrag] = React.useState<DragState | null>(null);
	const imgRef = React.useRef<HTMLDivElement>(null);

	// Stream an, solange das Panel offen ist (+ Keepalive alle 30 s)
	React.useEffect(() => {
		if (!isOpen || !isConnected) return;
		action('start_stream');
		const keepalive = setInterval(() => action('start_stream'), 30_000);
		return () => {
			clearInterval(keepalive);
			action('stop_stream');
		};
	}, [isOpen, isConnected]);

	// neues Frame erst zeigen, wenn es dekodiert ist; Schliessen des Panels verwirft es
	const src = useStableFrame(state?.frame, isOpen);

	// --- ROI per Maus -----------------------------------------------------
	const relPos = (event: React.MouseEvent) => {
		const rect = imgRef.current!.getBoundingClientRect();
		return {
			x: Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width)),
			y: Math.min(1, Math.max(0, (event.clientY - rect.top) / rect.height)),
		};
	};

	const onMouseDown = (event: React.MouseEvent) => {
		if (!src) return;
		const { x, y } = relPos(event);
		setDrag({ x0: x, y0: y, x1: x, y1: y });
	};
	const onMouseMove = (event: React.MouseEvent) => {
		if (!drag) return;
		const { x, y } = relPos(event);
		setDrag({ ...drag, x1: x, y1: y });
	};
	const onMouseUp = () => {
		if (!drag) return;
		const w = Math.abs(drag.x1 - drag.x0);
		const h = Math.abs(drag.y1 - drag.y0);
		if (w > 0.02 && h > 0.02) {
			action('set_roi', drag.x0, drag.y0, drag.x1, drag.y1);
		}
		setDrag(null);
	};

	const saturated = (state?.maxCount ?? 0) >= (state?.saturation ?? 4095);
	const canUse = isConnected && state?.connected;
	const levels = state?.levels ?? [0, 0];

	// Belichtung: Schieberegler logarithmisch (log10 us)
	const expUs = state?.exposureUs ?? 10000;
	const expLo = Math.max(state?.exposureMin ?? EXP_SLIDER_MIN_US, EXP_SLIDER_MIN_US);
	const expHi = Math.min(state?.exposureMax ?? EXP_SLIDER_MAX_US, EXP_SLIDER_MAX_US);
	const expLog = Math.log10(Math.min(Math.max(expUs, expLo), expHi));

	return (
		<Popover
			backdrop="transparent"
			placement="right-end"
			showArrow
			isOpen={isOpen}
			onOpenChange={setIsOpen}
		>
			<PopoverTrigger>
				<Button
					variant="flat"
					color={state?.connected ? 'default' : 'warning'}
					startContent={<IconCamera />}
					className="w-full min-h-12"
				>
					Kamera
				</Button>
			</PopoverTrigger>
			<PopoverContent className="grid gap-2 py-2 w-[960px] max-w-[95vw] overflow-hidden">
				<div className="flex items-center justify-between font-bold">
					<span className="text-small text-default-400 font-normal">
						{state?.model}
					</span>
					Baumer Live
					<Button
						onPress={() => setIsOpen(false)}
						variant="light"
						className="px-2 py-2 min-w-0 h-auto"
					>
						<IconX />
					</Button>
				</div>

				{/* Bild mit ROI-Auswahl per Maus */}
				<div
					ref={imgRef}
					className="relative select-none cursor-crosshair"
					onMouseDown={onMouseDown}
					onMouseMove={onMouseMove}
					onMouseUp={onMouseUp}
					onMouseLeave={() => setDrag(null)}
				>
					{src ? (
						<img
							src={src}
							alt="Kamerabild"
							className="w-full rounded-md pointer-events-none"
							draggable={false}
						/>
					) : (
						<div className="h-64 grid place-items-center text-default-400">
							{state?.connected
								? 'Warte auf Bild…'
								: 'Kamera nicht verbunden'}
						</div>
					)}
					{drag && (
						<div
							className="absolute border-2 border-green-400 bg-green-400/10 pointer-events-none"
							style={{
								left: `${Math.min(drag.x0, drag.x1) * 100}%`,
								top: `${Math.min(drag.y0, drag.y1) * 100}%`,
								width: `${Math.abs(drag.x1 - drag.x0) * 100}%`,
								height: `${Math.abs(drag.y1 - drag.y0) * 100}%`,
							}}
						/>
					)}
					{state?.recording && (
						<div className="absolute top-2 left-2 flex items-center gap-1 bg-black/50 text-red-500 rounded px-2 py-0.5 text-small font-bold">
							<IconPlayerRecordFilled size="1em" /> REC{' '}
							{state.videoSeconds.toFixed(0)} s
						</div>
					)}
				</div>

				{/* Zeile 1: Belichtung (Schieberegler log, Feinschritte, exakte Eingabe), ROI */}
				<div className="flex items-center gap-3 tabular-nums text-small">
					<LiveSlider
						label="Belichtung"
						minValue={Math.log10(expLo)}
						maxValue={Math.log10(expHi)}
						step={0.005}
						value={expLog}
						format={(v) => formatExposure(10 ** v)}
						onCommit={(v) => action('set_exposure', 10 ** v)}
						className="w-80 shrink-0"
						isDisabled={!canUse}
					/>
					<Button
						size="sm"
						isIconOnly
						className="shrink-0"
						title="−10 %"
						isDisabled={!canUse}
						onPress={() => action('set_exposure', expUs / 1.1)}
					>
						−
					</Button>
					<Button
						size="sm"
						isIconOnly
						className="shrink-0"
						title="+10 %"
						isDisabled={!canUse}
						onPress={() => action('set_exposure', expUs * 1.1)}
					>
						+
					</Button>
					<CommitInput
						value={expUs / 1000}
						unit="ms"
						className="w-28 shrink-0"
						isDisabled={!canUse}
						onCommit={(ms) => action('set_exposure', ms * 1000)}
					/>
					<div className="flex-1 min-w-0" />
					<Fixed w="12.5rem" className="text-default-400 text-tiny text-right">
						ROI: Rechteck ins Bild ziehen
					</Fixed>
					<Button
						size="sm"
						className="shrink-0"
						startContent={<IconZoomReset size="1.2em" />}
						isDisabled={!canUse || !state?.roi}
						onPress={() => action('roi_reset')}
					>
						ROI aus
					</Button>
				</div>

				{/* Zeile 2: fps, Mittelung, Kontrast */}
				<div className="flex items-center gap-3 tabular-nums text-small">
					<LiveSlider
						label="fps"
						minValue={1}
						maxValue={25}
						step={1}
						value={state?.fpsLimit ?? 8}
						onCommit={(v) => action('set_fps', v)}
						className="w-40 shrink-0"
						isDisabled={!canUse}
					/>
					<Fixed w="7.5em" className="text-default-400 text-right">
						ist {(state?.fps ?? 0).toFixed(1)} fps
					</Fixed>
					<LiveSlider
						label="Mittelung (Frames)"
						minValue={1}
						maxValue={16}
						step={1}
						value={state?.average ?? 1}
						onCommit={(v) => action('set_average', v)}
						className="w-44 shrink-0"
						isDisabled={!canUse}
					/>
					<div className="flex-1 min-w-0" />
					<Fixed w="15.5em" className="text-default-400 text-right">
						Kontrast {levels[0]}–{levels[1]} Counts
						{state?.autoLevels === false ? ' (fix)' : ' (auto)'}
					</Fixed>
					{state?.autoLevels === false ? (
						<Button
							size="sm"
							className="w-40 shrink-0"
							startContent={<IconLockOpen size="1.2em" />}
							isDisabled={!canUse}
							onPress={() => action('auto_levels')}
						>
							Auto-Kontrast
						</Button>
					) : (
						<Button
							size="sm"
							className="w-40 shrink-0"
							startContent={<IconLock size="1.2em" />}
							isDisabled={!canUse || levels[1] <= levels[0]}
							onPress={() => action('set_levels', levels[0], levels[1])}
						>
							Kontrast fixieren
						</Button>
					)}
				</div>

				{/* Zeile 3: Status, Marker, Video, PNG */}
				<div className="flex items-center gap-3 tabular-nums text-small">
					<Fixed w="8.5em">max {state?.maxCount ?? 0} Counts</Fixed>
					<Fixed w="6.5em" className={`text-danger font-bold ${saturated ? '' : 'invisible'}`}>
						SÄTTIGUNG
					</Fixed>
					<Fixed w="6.5em">score {(state?.score ?? 0).toFixed(1)}</Fixed>
					<LiveSlider
						label="Marker ab score (σ)"
						minValue={0}
						maxValue={30}
						step={0.5}
						value={state?.scoreThreshold ?? 8}
						onCommit={(v) => action('set_threshold', v)}
						className="w-44 shrink-0"
						isDisabled={!canUse}
					/>
					<div className="flex-1 min-w-0" />
					{state?.recording ? (
						<Button
							size="sm"
							color="danger"
							className="w-48 shrink-0"
							startContent={<IconPlayerStopFilled size="1.2em" />}
							onPress={() => action('stop_video')}
						>
							Video stoppen ({state.videoSeconds.toFixed(0)} s)
						</Button>
					) : (
						<Button
							size="sm"
							className="w-48 shrink-0"
							startContent={<IconPlayerRecordFilled size="1.2em" />}
							isDisabled={!canUse || !state?.streaming}
							onPress={() => action('start_video')}
						>
							Video aufnehmen
						</Button>
					)}
					<Button
						size="sm"
						className="shrink-0"
						startContent={<IconDeviceFloppy size="1.2em" />}
						isDisabled={!canUse}
						onPress={() => action('save_png')}
					>
						PNG (voll)
					</Button>
					<ReconnectButton
						action={action}
						isDisabled={!isConnected}
						label="Reconnect"
						className="h-8 shrink-0"
					/>
				</div>
			</PopoverContent>
		</Popover>
	);
}
