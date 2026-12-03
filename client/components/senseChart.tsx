'use client';

import { ReactNode, useEffect, useId, useMemo, useRef, useState } from 'react';

type Point = [number, number]; // [unix ms, value]

const GAP_MS = 10 * 60_000; // no line across gaps longer than 10 min (sensor offline)

function niceTicks(min: number, max: number, count = 4) {
	const span = max - min;
	if (!(span > 0)) return [min];
	const raw = span / count;
	const mag = 10 ** Math.floor(Math.log10(raw));
	const norm = raw / mag;
	const step = (norm < 1.5 ? 1 : norm < 3 ? 2 : norm < 7 ? 5 : 10) * mag;
	const ticks: number[] = [];
	for (let v = Math.ceil(min / step) * step; v <= max + step * 1e-9; v += step) {
		ticks.push(Number(v.toPrecision(12)));
	}
	return ticks;
}

function timeTickStep(rangeMs: number) {
	const h = 3_600_000;
	if (rangeMs <= 1.5 * h) return 15 * 60_000;
	if (rangeMs <= 8 * h) return h;
	if (rangeMs <= 30 * h) return 4 * h;
	return 24 * h;
}

const timeFormat = new Intl.DateTimeFormat('de-AT', { hour: '2-digit', minute: '2-digit' });

const SUPERSCRIPT: Record<string, string> = {
	'-': '⁻', '0': '⁰', '1': '¹', '2': '²', '3': '³', '4': '⁴', '5': '⁵', '6': '⁶', '7': '⁷', '8': '⁸', '9': '⁹',
};

/** 1e-7 → "10⁻⁷", 2e-7 → "2·10⁻⁷", values between 0.01 and 1e4 plain */
function formatLogTick(v: number) {
	if (v >= 0.01 && v < 1e4) return String(Number(v.toPrecision(3)));
	const exp = Math.floor(Math.log10(v) + 1e-9);
	const mantissa = Number((v / 10 ** exp).toPrecision(2));
	const power = `10${String(exp).split('').map((c) => SUPERSCRIPT[c] ?? c).join('')}`;
	return mantissa === 1 ? power : `${mantissa}·${power}`;
}

/** Responsive SVG line chart with gradient fill, log-scale option and hover readout. */
export function SenseChart({
	data,
	from,
	to,
	color,
	log = false,
	formatValue,
}: {
	data: Point[];
	from: number;
	to: number;
	color: string;
	log?: boolean;
	formatValue: (v: number) => ReactNode;
}) {
	const containerRef = useRef<HTMLDivElement>(null);
	const [size, setSize] = useState({ w: 0, h: 0 });
	const [hoverIndex, setHoverIndex] = useState<number | null>(null);
	const gradientId = `sense-grad-${useId().replace(/[^a-zA-Z0-9-]/g, '')}`;

	useEffect(() => {
		const el = containerRef.current;
		if (!el) return;
		const observer = new ResizeObserver(([entry]) =>
			setSize({ w: entry.contentRect.width, h: entry.contentRect.height }),
		);
		observer.observe(el);
		return () => observer.disconnect();
	}, []);

	const points = useMemo(
		() =>
			data.filter(
				([t, v]) => t >= from && t <= to && Number.isFinite(v) && (!log || v > 0),
			),
		[data, from, to, log],
	);

	const pad = { l: 46, r: 10, t: 8, b: 20 };
	const iw = Math.max(0, size.w - pad.l - pad.r);
	const ih = Math.max(0, size.h - pad.t - pad.b);
	const tf = (v: number) => (log ? Math.log10(v) : v);

	let y0 = Infinity;
	let y1 = -Infinity;
	for (const [, v] of points) {
		y0 = Math.min(y0, tf(v));
		y1 = Math.max(y1, tf(v));
	}
	if (!Number.isFinite(y0)) {
		y0 = 0;
		y1 = 1;
	} else if (y1 - y0 < (log ? 0.05 : 1e-9)) {
		const m = log ? 0.25 : Math.max(Math.abs(y0) * 0.01, 0.5);
		y0 -= m;
		y1 += m;
	} else {
		const m = (y1 - y0) * 0.12;
		y0 -= m;
		y1 += m;
	}

	const x = (t: number) => pad.l + ((t - from) / (to - from)) * iw;
	const yOfTf = (u: number) => pad.t + (1 - (u - y0) / (y1 - y0)) * ih;
	const y = (v: number) => yOfTf(tf(v));

	// line / area paths, split at gaps
	const segments: Point[][] = [];
	for (const p of points) {
		const last = segments.at(-1);
		if (!last || p[0] - last[last.length - 1][0] > GAP_MS) segments.push([p]);
		else last.push(p);
	}
	const linePath = segments
		.map((seg) => seg.map(([t, v], i) => `${i ? 'L' : 'M'}${x(t).toFixed(1)},${y(v).toFixed(1)}`).join(''))
		.join('');
	const areaPath = segments
		.filter((seg) => seg.length > 1)
		.map((seg) => {
			const line = seg.map(([t, v], i) => `${i ? 'L' : 'M'}${x(t).toFixed(1)},${y(v).toFixed(1)}`).join('');
			return `${line}L${x(seg[seg.length - 1][0]).toFixed(1)},${pad.t + ih}L${x(seg[0][0]).toFixed(1)},${pad.t + ih}Z`;
		})
		.join('');

	// y ticks: decades for log scale, 1-2-5 steps if the range spans less than two decades
	let yTicks: { u: number; v: number }[];
	if (log) {
		const within = (v: number) => Math.log10(v) >= y0 && Math.log10(v) <= y1;
		let values: number[] = [];
		for (let d = Math.floor(y0); d <= Math.ceil(y1); d++) values.push(10 ** d);
		values = values.filter(within);
		if (values.length < 2) {
			values = [];
			for (let d = Math.floor(y0); d <= Math.ceil(y1); d++)
				for (const m of [1, 2, 5]) values.push(m * 10 ** d);
			values = values.filter(within);
		}
		if (values.length < 2) values = niceTicks(10 ** y0, 10 ** y1, 3).filter((v) => v > 0);
		yTicks = values.map((v) => ({ u: Math.log10(v), v }));
	} else {
		yTicks = niceTicks(y0, y1, 4).map((u) => ({ u, v: u }));
	}

	// x ticks aligned to local wall-clock time
	const step = timeTickStep(to - from);
	const tz = -new Date(from).getTimezoneOffset() * 60_000;
	const xTicks: number[] = [];
	for (let t = Math.ceil((from + tz) / step) * step - tz; t <= to; t += step) xTicks.push(t);

	const onPointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
		if (!points.length) return;
		const rect = e.currentTarget.getBoundingClientRect();
		const t = from + ((e.clientX - rect.left - pad.l) / iw) * (to - from);
		let lo = 0;
		let hi = points.length - 1;
		while (hi - lo > 1) {
			const mid = (lo + hi) >> 1;
			if (points[mid][0] < t) lo = mid;
			else hi = mid;
		}
		setHoverIndex(Math.abs(points[lo][0] - t) < Math.abs(points[hi][0] - t) ? lo : hi);
	};

	const hover = hoverIndex !== null ? points[hoverIndex] : undefined;
	const last = points.at(-1);

	return (
		<div ref={containerRef} className="relative h-full w-full select-none">
			{size.w > 0 && size.h > 0 && (
				<svg
					width={size.w}
					height={size.h}
					className="block overflow-visible"
					onPointerMove={onPointerMove}
					onPointerLeave={() => setHoverIndex(null)}
				>
					<defs>
						<linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
							<stop offset="0%" stopColor={color} stopOpacity={0.35} />
							<stop offset="100%" stopColor={color} stopOpacity={0} />
						</linearGradient>
					</defs>

					{yTicks.map(({ u, v }) => (
						<g key={u}>
							<line
								x1={pad.l}
								x2={pad.l + iw}
								y1={yOfTf(u)}
								y2={yOfTf(u)}
								className="stroke-default-200"
								strokeDasharray="2 4"
							/>
							<text
								x={pad.l - 6}
								y={yOfTf(u)}
								textAnchor="end"
								dominantBaseline="middle"
								className="fill-default-400 text-[10px] tabular-nums"
							>
								{log ? formatLogTick(v) : Number(v.toPrecision(4))}
							</text>
						</g>
					))}

					{xTicks.map((t) => (
						<text
							key={t}
							x={x(t)}
							y={pad.t + ih + 14}
							textAnchor="middle"
							className="fill-default-400 text-[10px] tabular-nums"
						>
							{timeFormat.format(t)}
						</text>
					))}

					<path d={areaPath} fill={`url(#${gradientId})`} />
					<path
						d={linePath}
						fill="none"
						stroke={color}
						strokeWidth={2}
						strokeLinejoin="round"
						strokeLinecap="round"
					/>

					{last && !hover && (
						<g>
							<circle cx={x(last[0])} cy={y(last[1])} r={7} fill={color} opacity={0.25}>
								<animate attributeName="r" values="4;9;4" dur="2s" repeatCount="indefinite" />
							</circle>
							<circle cx={x(last[0])} cy={y(last[1])} r={3.5} fill={color} />
						</g>
					)}

					{hover && (
						<g>
							<line
								x1={x(hover[0])}
								x2={x(hover[0])}
								y1={pad.t}
								y2={pad.t + ih}
								stroke={color}
								strokeOpacity={0.5}
							/>
							<circle cx={x(hover[0])} cy={y(hover[1])} r={4} fill={color} className="stroke-background" strokeWidth={2} />
						</g>
					)}
				</svg>
			)}

			{hover && (
				<div
					className="pointer-events-none absolute top-1 rounded-lg bg-content1/90 px-2 py-1 text-xs shadow-medium backdrop-blur"
					style={{
						left: Math.min(Math.max(x(hover[0]) - 60, 0), Math.max(size.w - 120, 0)),
					}}
				>
					<div className="font-semibold tabular-nums">{formatValue(hover[1])}</div>
					<div className="text-default-400 tabular-nums">{timeFormat.format(hover[0])}</div>
				</div>
			)}

			{points.length === 0 && size.w > 0 && (
				<div className="absolute inset-0 grid place-items-center text-xs text-default-400">
					Keine Daten in diesem Zeitraum
				</div>
			)}
		</div>
	);
}
