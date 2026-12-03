'use client';

import { ReactNode, useEffect, useState } from 'react';
import { Button, Tab, Tabs, Tooltip } from '@heroui/react';
import {
	IconArrowDownRight,
	IconArrowRight,
	IconArrowUpRight,
	IconDroplet,
	IconGauge,
	IconRefresh,
	IconTemperature,
	IconWaveSine,
} from '@tabler/icons-react';
import { useControl } from '@/lib/controlHub';
import { SenseChart } from './senseChart';

/** State of the `sense` Python device (SenseDevice.py). */
export interface SenseSensor {
	id: string;
	name: string;
	kind: 'temperature' | 'pressure' | 'humidity' | 'other';
	unit: string;
	value: number | null;
	timestamp: number | null; // unix ms of the latest value
	history: [number, number][]; // [unix ms, value], oldest first
}

export interface SenseState {
	ok: boolean;
	error: string | null;
	lastPoll: number | null;
	sensors: SenseSensor[];
}

const RANGES = [
	{ key: '1h', label: '1 h', ms: 3_600_000 },
	{ key: '6h', label: '6 h', ms: 6 * 3_600_000 },
	{ key: '24h', label: '24 h', ms: 24 * 3_600_000 },
] as const;
type RangeKey = (typeof RANGES)[number]['key'];

// same colours as in the analysis notebooks
const PALETTE = ['#eb6834', '#eda100', '#2a78d6', '#1baf7a', '#9b5de5', '#e0457b'];
const STALE_MS = 5 * 60_000;

const KIND_ICON = {
	temperature: IconTemperature,
	pressure: IconGauge,
	humidity: IconDroplet,
	other: IconWaveSine,
};

const SUPERSCRIPT: Record<string, string> = {
	'-': '⁻', '0': '⁰', '1': '¹', '2': '²', '3': '³', '4': '⁴', '5': '⁵', '6': '⁶', '7': '⁷', '8': '⁸', '9': '⁹',
};

function formatScientific(v: number) {
	const exp = Math.floor(Math.log10(Math.abs(v)));
	const mantissa = v / 10 ** exp;
	const expText = String(exp).split('').map((c) => SUPERSCRIPT[c] ?? c).join('');
	return `${mantissa.toFixed(1)}·10${expText}`;
}

function formatValue(sensor: SenseSensor, v: number | null | undefined): string {
	if (v === null || v === undefined || !Number.isFinite(v)) return '–';
	switch (sensor.kind) {
		case 'temperature':
			return v.toFixed(1);
		case 'humidity':
			return v.toFixed(0);
		case 'pressure':
			return v !== 0 && (Math.abs(v) < 0.01 || Math.abs(v) >= 1e4) ? formatScientific(v) : Number(v.toPrecision(3)).toString();
		default:
			return Number(v.toPrecision(4)).toString();
	}
}

function formatAge(ms: number) {
	const s = Math.max(0, Math.round(ms / 1000));
	if (s < 60) return `vor ${s} s`;
	if (s < 3600) return `vor ${Math.round(s / 60)} min`;
	if (s < 86400) return `vor ${(s / 3600).toFixed(1)} h`;
	return `vor ${Math.round(s / 86400)} d`;
}

function useNow(intervalMs = 5000) {
	const [now, setNow] = useState(() => Date.now());
	useEffect(() => {
		const id = setInterval(() => setNow(Date.now()), intervalMs);
		return () => clearInterval(id);
	}, [intervalMs]);
	return now;
}

/** value about one hour before the latest point (for the trend arrow) */
function valueHourAgo(sensor: SenseSensor) {
	const last = sensor.history.at(-1);
	if (!last) return null;
	const target = last[0] - 3_600_000;
	let best: [number, number] | null = null;
	for (const p of sensor.history) {
		if (p[0] > target) break;
		best = p;
	}
	return best && last[0] - best[0] < 2 * 3_600_000 ? best[1] : null;
}

function Trend({ sensor }: { sensor: SenseSensor }) {
	const before = valueHourAgo(sensor);
	const now = sensor.value;
	if (before === null || now === null) return null;
	let text: string;
	let direction: -1 | 0 | 1;
	if (sensor.kind === 'pressure' && before > 0 && now > 0) {
		const ratio = now / before;
		direction = ratio > 1.05 ? 1 : ratio < 0.95 ? -1 : 0;
		text = `×${ratio.toPrecision(2)} / h`;
	} else {
		const delta = now - before;
		const threshold = sensor.kind === 'temperature' ? 0.1 : Math.abs(before) * 0.01;
		direction = delta > threshold ? 1 : delta < -threshold ? -1 : 0;
		text = `${delta >= 0 ? '+' : '−'}${formatValue(sensor, Math.abs(delta))} ${sensor.unit} / h`;
	}
	const Icon = direction > 0 ? IconArrowUpRight : direction < 0 ? IconArrowDownRight : IconArrowRight;
	return (
		<span className="flex items-center gap-0.5 text-xs text-default-500 tabular-nums">
			<Icon size="1.1em" />
			{text}
		</span>
	);
}

function SensorCard({
	sensor,
	color,
	from,
	to,
	now,
}: {
	sensor: SenseSensor;
	color: string;
	from: number;
	to: number;
	now: number;
}) {
	const Icon = KIND_ICON[sensor.kind] ?? IconWaveSine;
	const isStale = sensor.timestamp === null || now - sensor.timestamp > STALE_MS;
	const inRange = sensor.history.filter(([t]) => t >= from);
	const values = inRange.map(([, v]) => v);
	const min = values.length ? Math.min(...values) : null;
	const max = values.length ? Math.max(...values) : null;

	return (
		<div
			className={`relative flex min-h-0 flex-col overflow-hidden rounded-2xl border border-default-200 bg-content1 p-4 shadow-small transition-opacity ${
				isStale ? 'opacity-60' : ''
			}`}
			style={{
				backgroundImage: `radial-gradient(120% 90% at 100% 0%, ${color}22, transparent 60%)`,
			}}
		>
			<div className="flex items-center justify-between gap-2">
				<div className="flex items-center gap-2">
					<span
						className="grid h-7 w-7 place-items-center rounded-lg"
						style={{ backgroundColor: `${color}26`, color }}
					>
						<Icon size="1.1em" />
					</span>
					<span className="font-medium">{sensor.name}</span>
				</div>
				<span className={`text-xs tabular-nums ${isStale ? 'text-warning' : 'text-default-400'}`}>
					{sensor.timestamp === null ? 'keine Daten' : formatAge(now - sensor.timestamp)}
				</span>
			</div>

			<div className="mt-2 flex flex-wrap items-baseline gap-x-2">
				<span
					className="text-4xl font-semibold leading-none tracking-tight tabular-nums"
					style={{ color }}
				>
					{formatValue(sensor, sensor.value)}
				</span>
				<span className="text-default-500">{sensor.unit}</span>
				<span className="ml-auto">
					<Trend sensor={sensor} />
				</span>
			</div>
			<div className="mt-1 text-xs text-default-400 tabular-nums">
				min {formatValue(sensor, min)} · max {formatValue(sensor, max)} {sensor.unit}
			</div>

			<div className="mt-3 min-h-0 flex-1">
				<SenseChart
					data={sensor.history}
					from={from}
					to={to}
					color={color}
					log={sensor.kind === 'pressure'}
					formatValue={(v): ReactNode => `${formatValue(sensor, v)} ${sensor.unit}`}
				/>
			</div>
		</div>
	);
}

function Placeholder({ children }: { children: ReactNode }) {
	return (
		<div className="grid flex-1 place-items-center p-8 text-center text-default-400">
			<div className="max-w-md">{children}</div>
		</div>
	);
}

/** Native Sense dashboard: live cards with history plots, data from the `sense` device. */
export function SensePanel() {
	const { isConnected, state, action } = useControl<SenseState>('sense');
	const [range, setRange] = useState<RangeKey>('6h');
	const [isPolling, setIsPolling] = useState(false);
	const now = useNow();

	const rangeMs = RANGES.find((r) => r.key === range)!.ms;
	const to = now;
	const from = to - rangeMs;
	const sensors = state?.sensors ?? [];
	const cols = sensors.length <= 1 ? 'grid-cols-1' : sensors.length <= 4 ? 'md:grid-cols-2' : 'md:grid-cols-2 xl:grid-cols-3';

	const isFresh = !!state?.ok && state.lastPoll !== null && now - state.lastPoll < 3 * 60_000;
	const statusColor = !state ? 'bg-default-300' : !state.ok ? 'bg-danger' : isFresh ? 'bg-success' : 'bg-warning';

	const poll = () => {
		setIsPolling(true);
		Promise.resolve(action('poll'))
			.catch((e) => console.error('Sense poll failed', e))
			.finally(() => setIsPolling(false));
	};

	return (
		<div className="flex h-full w-full flex-col bg-background">
			<header className="flex h-14 shrink-0 items-center gap-3 border-b border-default-200 px-4">
				<span className="relative flex h-2.5 w-2.5">
					{isFresh && (
						<span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-success opacity-60" />
					)}
					<span className={`relative inline-flex h-2.5 w-2.5 rounded-full ${statusColor}`} />
				</span>
				<span className="text-xl font-semibold tracking-tight">Sense</span>
				<span className="text-xs text-default-400 tabular-nums">
					{state?.lastPoll ? `aktualisiert ${formatAge(now - state.lastPoll)}` : ''}
				</span>
				{state?.error && (
					<span className="truncate rounded-md bg-danger/10 px-2 py-0.5 text-xs text-danger" title={state.error}>
						{state.error}
					</span>
				)}
				<div className="ml-auto flex items-center gap-2">
					<Tabs
						size="sm"
						aria-label="Zeitraum"
						selectedKey={range}
						onSelectionChange={(k) => setRange(k as RangeKey)}
					>
						{RANGES.map((r) => (
							<Tab key={r.key} title={r.label} />
						))}
					</Tabs>
					<Tooltip content="Jetzt abrufen">
						<Button
							isIconOnly
							size="sm"
							variant="light"
							aria-label="Jetzt abrufen"
							isDisabled={!isConnected || !state}
							isLoading={isPolling}
							onPress={poll}
						>
							<IconRefresh size="1.1em" />
						</Button>
					</Tooltip>
				</div>
			</header>

			{!isConnected ? (
				<Placeholder>Keine Verbindung zum Laborserver.</Placeholder>
			) : !state ? (
				<Placeholder>
					Das Gerät <code>sense</code> läuft nicht. Es muss im Laborserver eingetragen sein (SenseDevice.py).
				</Placeholder>
			) : sensors.length === 0 ? (
				<Placeholder>{state.error ? 'Sense-Server nicht erreichbar.' : 'Noch keine Daten …'}</Placeholder>
			) : (
				<div className={`grid min-h-0 flex-1 auto-rows-fr grid-cols-1 gap-3 p-3 pr-10 ${cols}`}>
					{sensors.map((sensor, i) => (
						<SensorCard
							key={sensor.id}
							sensor={sensor}
							color={PALETTE[i % PALETTE.length]}
							from={from}
							to={to}
							now={now}
						/>
					))}
				</div>
			)}
		</div>
	);
}
