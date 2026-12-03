'use client';

/**
 * Dritte Seite „Signale & Oszi“ (alles in einer Datei):
 *   LabJack-Drehregler (Python-Device `labjack`, Devices/LabJack.py)
 *   LeCroy zum Speichern von Traces (Python-Device `lecroy`, Devices/LeCroy.py)
 * Einbinden in app/page.tsx:
 *   import { SignalsPage } from '@/components/signalsPage';
 *   { id: 'signale', label: 'Signale & Oszi', content: <SignalsPage /> },
 */
import { ReactNode, useRef, useState } from 'react';
import {
	Button,
	ButtonGroup,
	Checkbox,
	Chip,
	Input,
	InputProps,
	Switch,
	Tab,
	Tabs,
	Textarea,
	Tooltip,
} from '@heroui/react';
import { IconActivityHeartbeat, IconDownload, IconWaveSine } from '@tabler/icons-react';
import { useControl } from '@/lib/controlHub';
import { ReconnectButton } from '@/components/reconnectButton';

// ===================== commitInput =====================
/**
 * Eingabefeld, das erst bei Enter oder beim Verlassen an den Server schickt.
 * Solange man nicht tippt, zeigt es den Wert vom Server (z.B. hochgezählter Dateiname).
 * numeric: Komma geht auch; Escape verwirft die Eingabe.
 */
export function CommitInput({
	value,
	onCommit,
	numeric = false,
	...props
}: Omit<InputProps, 'value' | 'onValueChange' | 'onBlur' | 'onKeyDown'> & {
	value: string | number | null | undefined;
	onCommit: (value: string | number) => void;
	numeric?: boolean;
}) {
	const [text, setText] = useState<string | null>(null);
	const cancelled = useRef(false);
	const shown = text ?? (value === null || value === undefined ? '' : String(value));

	const commit = () => {
		const t = text;
		setText(null);
		if (cancelled.current || t === null) {
			cancelled.current = false;
			return;
		}
		if (numeric) {
			const v = parseFloat(t.replace(',', '.'));
			if (Number.isFinite(v) && v !== Number(value)) onCommit(v);
		} else if (t !== String(value ?? '')) {
			onCommit(t);
		}
	};

	return (
		<Input
			size="sm"
			{...props}
			value={shown}
			onValueChange={setText}
			onBlur={commit}
			onKeyDown={(e) => {
				if (e.key === 'Enter') (e.target as HTMLInputElement).blur();
				if (e.key === 'Escape') {
					cancelled.current = true;
					(e.target as HTMLInputElement).blur();
				}
			}}
		/>
	);
}

// ===================== gauges =====================
/**
 * SVG-Nachbau der Syncfusion-Drehregler aus Cavity-Control (BalancedDualGauge).
 * Achse wie SfRadialGauge: Start 130°, 280° im Uhrzeigersinn.
 */

const START = 130;
const SWEEP = 280;

// diff: Vollausschlag des Zeigers (A − B). Bei 10 V wie im alten Programm ±1 V,
// bei den empfindlicheren Stufen entsprechend kleiner (im alten Programm blieb er bei ±1 V).
export const SENSITIVITIES = [
	{ max: 10, step: 2, digits: 0, label: '10 V', diff: 1, diffLabel: '±1 V' },
	{ max: 1, step: 0.2, digits: 1, label: '1 V', diff: 0.1, diffLabel: '±0,1 V' },
	{ max: 0.1, step: 0.02, digits: 2, label: '0,1 V', diff: 0.01, diffLabel: '±10 mV' },
] as const;

const clamp01 = (x: number) => Math.min(1, Math.max(0, x));

function polar(cx: number, cy: number, r: number, deg: number): [number, number] {
	const a = (deg * Math.PI) / 180;
	return [cx + r * Math.cos(a), cy + r * Math.sin(a)];
}

function arc(cx: number, cy: number, r: number, from: number, to: number) {
	if (!(to - from > 0.05)) return '';
	const [x1, y1] = polar(cx, cy, r, from);
	const [x2, y2] = polar(cx, cy, r, to);
	return `M ${x1.toFixed(2)} ${y1.toFixed(2)} A ${r} ${r} 0 ${to - from > 180 ? 1 : 0} 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`;
}

export function fmt(v: number | null | undefined, digits: number, signed = false) {
	if (v === null || v === undefined || !Number.isFinite(v)) return '–';
	const s = v.toFixed(digits).replace('-', '−');
	return signed && v >= 0 ? `+${s}` : s;
}

/**
 * Zwei Signale eines balancierten Detektors (A = +, B = −):
 * dünne Bögen = A (außen) und B (innen), grüner Bogen = min(A, B),
 * Zeiger = A − B (Vollausschlag siehe SENSITIVITIES.diff), Dreieck oben = Balance.
 */
export function BalancedDualGauge({
	label,
	valueA,
	valueB,
	sensitivity,
}: {
	label: string;
	valueA: number | null | undefined;
	valueB: number | null | undefined;
	sensitivity: number;
}) {
	const s = SENSITIVITIES[sensitivity] ?? SENSITIVITIES[0];
	const cx = 100;
	const cy = 100;
	const R = 78;
	const ok = Number.isFinite(valueA) && Number.isFinite(valueB);
	const A = ok ? (valueA as number) : 0;
	const B = ok ? (valueB as number) : 0;
	const ang = (v: number) => START + SWEEP * clamp01(v / s.max);
	const needle = ang((((A - B) / s.diff + 1) * s.max) / 2);

	const majors = Array.from({ length: Math.round(s.max / s.step) + 1 }, (_, i) => i * s.step);
	const minors = Array.from({ length: Math.round(s.max / (s.step / 4)) + 1 }, (_, i) => (i * s.step) / 4);
	const [nx, ny] = polar(cx, cy, R - 14, needle);
	const [bx1, by1] = polar(cx, cy, 3.5, needle + 90);
	const [bx2, by2] = polar(cx, cy, 3.5, needle - 90);
	const [tx, ty] = polar(cx, cy, R + 7, 270);

	return (
		<svg viewBox="0 6 200 168" className="h-auto w-full max-h-[calc((100dvh_-_13.5rem)/2)]" role="img" aria-label={`${label}: ${fmt(valueA, 3)} / ${fmt(valueB, 3)} V`}>
			{/* Achse */}
			<path d={arc(cx, cy, R, START, START + SWEEP)} className="stroke-default-300" strokeWidth={2} fill="none" />
			{minors.map((v) => {
				const [x1, y1] = polar(cx, cy, R - 3, ang(v));
				const [x2, y2] = polar(cx, cy, R - 7, ang(v));
				return <line key={`m${v}`} x1={x1} y1={y1} x2={x2} y2={y2} className="stroke-default-400" strokeWidth={0.6} />;
			})}
			{majors.map((v) => {
				const [x1, y1] = polar(cx, cy, R - 3, ang(v));
				const [x2, y2] = polar(cx, cy, R - 11, ang(v));
				const [lx, ly] = polar(cx, cy, R - 21, ang(v));
				return (
					<g key={`M${v}`}>
						<line x1={x1} y1={y1} x2={x2} y2={y2} className="stroke-default-500" strokeWidth={1} />
						<text x={lx} y={ly} textAnchor="middle" dominantBaseline="central" fontSize={8} className="fill-default-500">
							{v.toFixed(s.digits)}
						</text>
					</g>
				);
			})}
			{ok && (
				<>
					{/* min(A, B) grün, A außen, B innen */}
					<path d={arc(cx, cy, R, START, ang(Math.min(A, B)))} stroke="#17c964" strokeWidth={4.5} fill="none" />
					<path d={arc(cx, cy, R + 4.5, START, ang(A))} className="stroke-foreground" strokeWidth={1.5} fill="none" />
					<path d={arc(cx, cy, R - 4.5, START, ang(B))} className="stroke-foreground" strokeWidth={1.5} fill="none" />
					{/* Zeiger A − B */}
					<polygon points={`${bx1},${by1} ${nx},${ny} ${bx2},${by2}`} className="fill-primary" />
					<circle cx={cx} cy={cy} r={4.5} className="fill-primary" />
				</>
			)}
			{/* Balance-Markierung oben */}
			<polygon points={`${tx - 5},${ty - 7} ${tx + 5},${ty - 7} ${tx},${ty + 1}`} className="fill-default-500" />
			<text x={cx} y={cy + R * 0.5} textAnchor="middle" dominantBaseline="central" fontSize={15} fontWeight={500} className="fill-default-700">
				{label}
			</text>
		</svg>
	);
}

// ===================== labJack =====================
/** State des Python-Geräts `labjack` (Devices/LabJack.py) */
export interface LabJackState {
	connected: boolean;
	error: string | null;
	rate: number;
	values: Record<string, number | null>;
	channels: Record<string, number>;
	sensitivity: number;
	particleTrapped: boolean | null;
}

function Heading({ children, className = '' }: { children: ReactNode; className?: string }) {
	return <div className={`text-center text-small font-medium text-default-500 ${className}`}>{children}</div>;
}

/** ein Drehregler mit Zahlen darunter (feste Breiten, damit nichts springt) */
function Dial({
	label,
	plus,
	minus,
	sensitivity,
	channels,
}: {
	label: string;
	plus: number | null | undefined;
	minus: number | null | undefined;
	sensitivity: number;
	channels: string;
}) {
	const diff = Number.isFinite(plus) && Number.isFinite(minus) ? (plus as number) - (minus as number) : null;
	return (
		<Tooltip content={`AIN ${channels}`} delay={600}>
			<div className="flex flex-col items-center min-w-0">
				<BalancedDualGauge label={label} valueA={plus} valueB={minus} sensitivity={sensitivity} />
				<div className="-mt-1 flex max-w-full flex-wrap justify-center gap-x-3 text-tiny tabular-nums text-default-500 [&>span]:whitespace-nowrap">
					<span className="inline-block w-[9ch] text-right">
						<span className="text-default-400">U<sub>+</sub> </span>
						{fmt(plus, 3)}
					</span>
					<span className="inline-block w-[9ch] text-right">
						<span className="text-default-400">U<sub>−</sub> </span>
						{fmt(minus, 3)}
					</span>
					<span className="inline-block w-[8.5ch] text-right text-primary">Δ {fmt(diff, 3, true)}</span>
				</div>
			</div>
		</Tooltip>
	);
}

export function LabJackSignals() {
	const { isConnected, state, action } = useControl<LabJackState>('labjack');
	const v = state?.values ?? {};
	const ch = state?.channels ?? {};
	const sens = state?.sensitivity ?? 0;
	const live = isConnected && state?.connected;
	const pair = (a: string, b: string) => `${ch[a] ?? '?'} / ${ch[b] ?? '?'}`;

	const dial = (label: string, plus: string, minus: string) => (
		<Dial label={label} plus={v[plus]} minus={v[minus]} sensitivity={sens} channels={pair(plus, minus)} />
	);

	return (
		<div className="relative flex flex-col gap-3 rounded-large bg-content1 p-4 shadow-small min-w-0">
			<div className="relative z-20 flex items-center gap-2">
				<IconActivityHeartbeat size="1.4em" />
				<h2 className="text-xl">Signale</h2>
				<span className="text-small text-default-400">LabJack U6</span>
				<div className="flex-1" />
				<Chip
					size="sm"
					variant="flat"
					color={state?.particleTrapped ? 'success' : state?.particleTrapped === false ? 'default' : 'default'}
				>
					<span className="tabular-nums">
						Teilchen {state?.particleTrapped ? 'gefangen' : state?.particleTrapped === false ? '–' : '…'} · Backscatter{' '}
						<span className="inline-block w-[5.5ch] text-right">{fmt(v.backscattering, 3)}</span> V
					</span>
				</Chip>
				<span className="inline-block w-[6em] text-right text-tiny text-default-400 tabular-nums">
					{live ? `${fmt(state?.rate, 0)} Hz` : ''}
				</span>
				<ReconnectButton action={action} isDisabled={!isConnected} label="LabJack neu verbinden" className="h-8" />
			</div>

			<div className="grid grid-cols-[1fr_1fr_auto_1fr_1fr] gap-x-6 gap-y-1 items-start">
				<Heading className="col-span-2">Split detection</Heading>
				<div />
				<Heading>Het Cavity</Heading>
				<Heading>Het Back</Heading>

				{dial('X', 'xPlus', 'xMinus')}
				{dial('Y', 'yPlus', 'yMinus')}
				<div className="row-span-2 self-stretch w-px bg-divider my-4" />
				{dial('H', 'cavHPlus', 'cavHMinus')}
				{dial('H', 'backHPlus', 'backHMinus')}
				{dial('Z', 'zPlus', 'zMinus')}
				{dial('φ', 'phiPlus', 'phiMinus')}
				{dial('V', 'cavVPlus', 'cavVMinus')}
				{dial('V', 'backVPlus', 'backVMinus')}
			</div>

			<div className="flex flex-wrap items-center gap-x-6 gap-y-2 text-small">
				<div className="flex items-center gap-2">
					<span className="text-default-500">Vollausschlag</span>
					<Tabs
						size="sm"
						aria-label="Empfindlichkeit"
						selectedKey={String(sens)}
						onSelectionChange={(key) => action('set_sensitivity', Number(key))}
						isDisabled={!isConnected}
					>
						{SENSITIVITIES.map((s, i) => (
							<Tab key={String(i)} title={s.label} />
						))}
					</Tabs>
				</div>
				<span className="text-tiny text-default-400">
					Zeiger = (+) − (−), Vollausschlag {SENSITIVITIES[sens]?.diffLabel ?? '±1 V'} · grün = min(+, −) · Dreieck = Balance
				</span>
			</div>

			{!live && (
				<div className="absolute inset-0 z-10 grid place-items-center rounded-large bg-content1/70 backdrop-blur-[1px]">
					<div className="text-center">
						<div className="font-medium">{isConnected ? 'LabJack nicht verbunden' : 'Server nicht erreichbar'}</div>
						{state?.error && <div className="mt-1 max-w-md text-small text-danger">{state.error}</div>}
					</div>
				</div>
			)}
		</div>
	);
}

// ===================== leCroy =====================
/** State des Python-Geräts `lecroy` (Devices/LeCroy.py) */
export interface LeCroyState {
	connected: boolean;
	ip: string;
	model: string;
	error: string | null;
	busy: boolean;
	step: string;
	message: string;
	messageError: boolean;
	triggerMode: string;
	autoDownload: boolean;
	savePath: string;
	filename: string;
	notes: string;
	saveAsNpz: boolean;
	fsr: number;
	channels: { name: string; enabled: boolean; description: string }[];
	lastFile: string;
	lastSaved: number | null;
	downloads: number;
}

const TRIGGER_MODES = [
	{ key: 'single', label: 'Single' },
	{ key: 'normal', label: 'Normal' },
	{ key: 'auto', label: 'Auto' },
	{ key: 'stop', label: 'Stop' },
];
const CHANNEL_COLORS = ['text-warning', 'text-secondary', 'text-primary', 'text-success'];

function NotesInput({ value, onCommit, isDisabled }: { value: string; onCommit: (v: string) => void; isDisabled?: boolean }) {
	const [text, setText] = useState<string | null>(null);
	return (
		<Textarea
			size="sm"
			label="Notizen"
			labelPlacement="outside"
			placeholder="landen in der .yaml"
			minRows={2}
			maxRows={5}
			value={text ?? value}
			onValueChange={setText}
			onBlur={() => {
				if (text !== null && text !== value) onCommit(text);
				setText(null);
			}}
			isDisabled={isDisabled}
		/>
	);
}

export function LeCroyPanel() {
	const { isConnected, state, action } = useControl<LeCroyState>('lecroy');
	const live = isConnected && state?.connected;
	const channels = state?.channels ?? [];
	const last = state?.lastSaved ? new Date(state.lastSaved).toLocaleTimeString('de-AT') : '';

	return (
		<div className="flex flex-col gap-3 rounded-large bg-content1 p-4 shadow-small">
			<div className="flex items-center gap-2">
				<IconWaveSine size="1.4em" />
				<h2 className="text-xl">Oszilloskop</h2>
				<Tooltip content={state?.error ?? (live ? state?.ip : 'nicht verbunden')}>
					<span className={`h-2.5 w-2.5 shrink-0 rounded-full ${live ? 'bg-success' : 'bg-danger'}`} />
				</Tooltip>
				<span className="truncate text-small text-default-400">{state?.model || state?.ip || 'LeCroy'}</span>
				<div className="flex-1" />
				<ReconnectButton action={action} isDisabled={!isConnected} label="Oszilloskop neu verbinden" className="h-8" />
			</div>

			<div className="flex items-center gap-2 text-small">
				<span className="text-default-500 w-14">Trigger</span>
				<ButtonGroup size="sm" isDisabled={!live}>
					{TRIGGER_MODES.map((m) => (
						<Button
							key={m.key}
							className="w-16"
							color={state?.triggerMode === m.key ? 'primary' : 'default'}
							variant={state?.triggerMode === m.key ? 'solid' : 'flat'}
							onPress={() => action('set_trigger_mode', m.key)}
						>
							{m.label}
						</Button>
					))}
				</ButtonGroup>
			</div>

			<CommitInput
				label="Datenordner"
				labelPlacement="outside"
				placeholder={'z.B. \\\\share\\…\\Data\\{year}\\{date} Cavity'}
				description="{year} und {date} werden ersetzt (Datum − 4 h)"
				value={state?.savePath}
				onCommit={(x) => action('set_save_path', x)}
				isDisabled={!isConnected}
			/>
			<CommitInput
				label="Dateiname"
				labelPlacement="outside"
				placeholder="Cavity scan"
				description="führende Nummer wird nach jedem Speichern hochgezählt"
				value={state?.filename}
				onCommit={(x) => action('set_filename', x)}
				isDisabled={!isConnected}
			/>

			<div className="flex flex-col gap-1.5">
				<span className="text-small">Kanäle</span>
				{channels.map((c, i) => (
					<div key={c.name} className="flex items-center gap-2">
						<Checkbox
							size="sm"
							className="w-16 shrink-0"
							isSelected={c.enabled}
							onValueChange={(on) => action('set_channel', i, on)}
							isDisabled={!isConnected}
						>
							<span className={`font-medium ${CHANNEL_COLORS[i]}`}>{c.name}</span>
						</Checkbox>
						<CommitInput
							aria-label={`Beschreibung ${c.name}`}
							placeholder="Kanalname"
							value={c.description}
							onCommit={(x) => action('set_description', i, x)}
							isDisabled={!isConnected || !c.enabled}
						/>
					</div>
				))}
			</div>

			<NotesInput value={state?.notes ?? ''} onCommit={(x) => action('set_notes', x)} isDisabled={!isConnected} />

			<Button
				color="primary"
				startContent={state?.busy ? null : <IconDownload size="1.2em" />}
				isLoading={state?.busy}
				isDisabled={!live || state?.autoDownload}
				onPress={() => action('download')}
			>
				{state?.busy ? state.step || 'Lade …' : 'Download'}
			</Button>
			<Switch
				size="sm"
				isSelected={state?.autoDownload ?? false}
				onValueChange={(on) => action('set_auto_download', on)}
				isDisabled={!live}
			>
				<span className="text-small">Automatisch speichern bei jedem Trigger</span>
			</Switch>

			<div className="flex items-end gap-3">
				<Switch
					size="sm"
					isSelected={state?.saveAsNpz ?? true}
					onValueChange={(on) => action('set_save_as_npz', on)}
					isDisabled={!isConnected}
				>
					<span className="text-small">.npz (sonst .dat)</span>
				</Switch>
				<div className="flex-1" />
				<CommitInput
					numeric
					label="FSR"
					labelPlacement="outside-left"
					className="w-36"
					endContent={<span className="text-tiny text-default-400">GHz</span>}
					value={state?.fsr ?? 0}
					onCommit={(x) => action('set_fsr', x)}
					isDisabled={!isConnected}
				/>
			</div>

			<div className="min-h-[2.5rem] text-tiny">
				{state?.message && (
					<div className={state.messageError ? 'text-danger' : 'text-success'}>{state.message}</div>
				)}
				{state?.lastFile && (
					<Tooltip content={state.lastFile}>
						<div className="truncate text-default-400">
							{last} · {state.downloads}× gespeichert · {state.lastFile}
						</div>
					</Tooltip>
				)}
			</div>
		</div>
	);
}

// ===================== index =====================
/** Dritte Seite: LabJack-Drehregler (Signale) + LeCroy zum Speichern von Traces */
export function SignalsPage() {
	return (
		<div className="h-full w-full overflow-auto p-4 pr-12">
			<div className="flex items-start gap-4">
				<div className="min-w-0 flex-1">
					<LabJackSignals />
				</div>
				<div className="w-[400px] shrink-0">
					<LeCroyPanel />
				</div>
			</div>
		</div>
	);
}
