// The walkthrough of the demo: a card that tells one measurement from start to end (watch, control, record, automate, arrange, extend),
// pointing at the part of the page each step is about. The page stays usable under it: the visitor does the things, the tour never clicks
// for them (it only goes to another page on Next). A step whose "try it" was done says so and, when the next step is on the same page, moves
// on by itself after a moment. Opened once by itself (a welcome card), and again from the header ("Tour").
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { getStore } from '../store';
import { currentPath } from '../router';
import { Button, Icon, IconButton } from '../ui';
import { demoHub } from './hub';
import { TOUR_EVENT } from './tourEvent';

const NARROW = 900; // px: below this the dashboard is not usable, and the tour is not offered

type Step = {
	title: string;
	text: ReactNode;
	/** what the visitor can do here */
	try?: ReactNode;
	/** the element the step is about (the first that matches); without one the card is in the middle */
	target?: string;
	/** the page the step is on (default: the dashboard) */
	path?: string;
	/** where the card goes when there is room: below the target (default), beside it, in its lower right corner (a large target), or in a corner of the window (a target in the header whose action opens a panel below it) */
	side?: 'right' | 'inside' | 'corner';
	/** a value that changes when the visitor has done the step's "try it" */
	watch?: () => unknown;
	/** said once it was done */
	done?: string;
	/** how long the "done" note stays at least before the tour moves on, in ms (otherwise: as long as it takes to read it) */
	linger?: number;
};

/** How long a "done" note stays: time to read it (about 14 characters a second, after 2 s to notice it), at least 6 s. */
const lingerOf = (step: Step) => Math.max(step.linger ?? 0, 6000, 2000 + (step.done?.length ?? 0) * 70);

const device = (id: string) => { try { return demoHub().device(id)?.state; } catch { return undefined; } };
const code = (text: string) => <code className="rounded bg-raised px-1 py-0.5 font-mono text-[0.85em]">{text}</code>;

const STEPS: Step[] = [
	{
		title: 'A lab in your browser',
		text: <>This is LabOrchestra on a simulated optics lab: an oscilloscope, vacuum gauges and pumps, an RF generator, stages and a camera. Everything is computed in this tab. Nothing is installed, and nothing is sent anywhere.</>,
	},
	{
		title: 'Watch your signals',
		text: <>The live spectrum of an oscilloscope. In the lab the server computes the FFT of the whole data stream and sends the browser only what it draws, so the plot stays smooth at any sample rate.</>,
		try: <>Scroll over an axis to zoom, or switch to <b>Time trace</b>.</>,
		target: 'canvas[data-mode]',
		side: 'inside',
		watch: () => ['acq', 'acq2'].map((id) => device(id)?.display_mode).join(),
		done: 'The plot follows the instrument’s state, like every widget here.',
	},
	{
		title: 'Control your instruments',
		text: <>Every tile shows one channel of an instrument and controls it. This one is a turbo pump.</>,
		try: <>Click the tile and press <b>Stop</b>, then watch the pressure in the traces on the right.</>,
		target: '[data-testid^="turbo-turbo-"]',
		side: 'right',
		watch: () => (device('turbo')?.channels as { is_running: boolean }[] | undefined)?.map((c) => c.is_running).join(),
		done: 'The gauges follow the pump. Start it again whenever you like.',
		linger: 12_000, // time to see the pressure rise in the traces
	},
	{
		title: 'Record everything',
		text: <>A recording takes the oscilloscopes’ data and, with a timestamp, every change of every instrument: what was set, when, and by whom. Tags (<b>#</b>) say what the measurement was.</>,
		try: <>Press <b>Record</b>, and stop it again.</>,
		target: '[data-testid$="recording-widget"]',
		watch: () => getStore().recording?.active === true,
		done: 'In the lab this is now a folder of open files: .npy, YAML and JSON Lines.',
	},
	{
		title: 'Automate a measurement',
		text: <>A procedure is a Python function. Its parameters become a form, and a run shows its progress, can be paused or aborted, and puts the instruments back when it ends.</>,
		try: <>Press <b>Run</b> with offsets such as {code('-500, 0, 500')}: the scan steps the RF generator and records at each offset.</>,
		target: '[data-testid^="procedure-widget-"]',
		watch: () => Object.keys(getStore().runs).length,
		done: 'It runs. The Procedures page has its log and the history of all runs.',
	},
	{
		title: 'Add an instrument',
		text: <>LabOrchestra comes with drivers for stages, gauges, lasers, power supplies, cameras and more. A driver of your own is a short Python class.</>,
		try: <>Press <b>Add device…</b> and pick one. Here it runs simulated.</>,
		target: '[data-testid="add-device"]',
		path: '/devices',
		watch: () => Object.keys(getStore().devices).length,
		done: 'It is running. Next: put it on the dashboard.',
	},
	{
		title: 'Make it yours',
		text: <>A dashboard is built from widgets in panes. Views are the tabs on the left, and everybody in the lab sees the same ones.</>,
		try: <>Press <b>Edit</b>, then <b>Add widget</b> and pick one for the instrument you just added. Every widget can also be dragged to another place.</>,
		target: '[data-testid="edit-toggle"], [data-testid="add-widget"]', // both are framed once Add widget is there
		watch: () => JSON.stringify(getStore().views), // a widget added or moved changes the views
		done: 'Done. Every widget is its own handle in edit mode; a reload of the page starts the demo again.',
	},
	{
		title: 'That was the tour',
		text: <>What a browser cannot show: your own hardware, control from Python scripts and Jupyter ({code('lab.rf.set_frequency(1.5e6)')}), and AI assistants that read and operate the lab through MCP. We are looking for labs to try it and would like to hear from you.</>,
	},
];
const LAST = STEPS.length - 1;
const pathOf = (step: Step) => step.path ?? '/';
const navLink = (path: string) => `[data-testid="nav-${path === '/' ? 'dashboard' : path.slice(1)}"]`;
const pageName = (path: string) => (path === '/' ? 'Dashboard' : path.slice(1).replace(/^./, (c) => c.toUpperCase()));
const onPage = (path: string) => (path === '/' ? !['/devices', '/procedures', '/settings'].some((p) => currentPath().startsWith(p)) : currentPath().startsWith(path));

/** Where the card goes for a target at `rect` (null: the middle of the window): the first of the places around the target where it covers neither
 *  the target nor anything else the visitor has open (a window, a panel), else the one that covers least. */
function place(rect: DOMRect | null, w: number, h: number, side: Step['side'], avoid: DOMRect[]): { left: number; top: number } {
	const vw = window.innerWidth, vh = window.innerHeight, m = 12, gap = 14;
	const x = (v: number) => Math.max(m, Math.min(vw - w - m, v)), y = (v: number) => Math.max(m, Math.min(vh - h - m, v));
	if (!rect) return { left: x((vw - w) / 2), top: y((vh - h) / 2) };
	const cx = x(rect.left + rect.width / 2 - w / 2), cy = y(rect.top + rect.height / 2 - h / 2);
	const around = [
		{ left: rect.right + gap, top: cy }, // beside it, on the right
		{ left: cx, top: rect.bottom + gap }, // below
		{ left: cx, top: rect.top - gap - h }, // above
		{ left: rect.left - gap - w, top: cy }, // on the left
	];
	const corners = [{ left: vw - w - m, top: vh - h - m }, { left: m, top: vh - h - m }, { left: vw - w - m, top: m }, { left: m, top: m }];
	const inside = { left: x(rect.right - w - 16), top: y(rect.bottom - h - 16) };
	const overlap = (p: { left: number; top: number }, r: DOMRect) => Math.max(0, Math.min(p.left + w, r.right) - Math.max(p.left, r.left)) * Math.max(0, Math.min(p.top + h, r.bottom) - Math.max(p.top, r.top));
	// below the target, but beside a panel that stands there (the picker that Edit opens): the card stays by its target and glides out of the way
	const belowAside = { left: x(avoid.reduce((l, r) => (overlap({ left: cx, top: rect.bottom + gap }, r) > 0 ? Math.min(l, r.left - gap - w) : l), cx)), top: rect.bottom + gap };
	// beside the target on the right, but past a panel that stands there (a pump's panel opened above its tile)
	const rightAside = { left: x(avoid.reduce((l, r) => (overlap(around[0]!, r) > 0 ? Math.max(l, r.right + gap) : l), rect.right + gap)), top: cy };
	const order = side === 'corner' ? [corners[1]!, corners[0]!, corners[3]!, corners[2]!] : side === 'inside' ? [inside, ...corners] : side === 'right' ? [around[0]!, rightAside, ...around.slice(1), ...corners] : [around[1]!, belowAside, around[2]!, around[0]!, around[3]!, ...corners];
	const fits = (p: { left: number; top: number }) => p.left >= m - 1 && p.top >= m - 1 && p.left + w <= vw - m + 1 && p.top + h <= vh - m + 1;
	const covered = (p: { left: number; top: number }) => [rect, ...avoid].reduce((sum, r) => sum + overlap(p, r), 0);
	if (side === 'inside') { // a large target (a plot): inside it is fine, but not over a window that stands there
		const best = order.find((p) => fits(p) && avoid.every((r) => overlap(p, r) === 0));
		if (best) return best;
	}
	let best = order[0]!, least = Infinity;
	for (const p of order) {
		const clamped = { left: x(p.left), top: y(p.top) };
		const c = covered(clamped) + (fits(p) ? 0 : 1e9); // a place that does not fit is only clamped, and counts as worse
		if (c < least) { least = c; best = clamped; }
		if (c === 0) break;
	}
	return best;
}

function resetDemo() {
	location.assign(location.pathname + location.search); // the first page, without the fragment
}

export default function DemoTour() {
	const [step, setStep] = useState<number | null>(null);
	const [done, setDone] = useState(false);
	const [missing, setMissing] = useState(false);
	const [away, setAway] = useState(false); // the step belongs on another page than the visitor is on
	const [narrow, setNarrow] = useState(false);
	const card = useRef<HTMLDivElement>(null);
	const spot = useRef<HTMLDivElement>(null);
	const layer = useRef<HTMLDivElement>(null);

	const close = () => {
		setStep(null);
		setNarrow(false);
	};
	const go = (to: number) => {
		const next = STEPS[to];
		if (!next) return close();
		setDone(false);
		setMissing(false);
		setStep(to);
	};

	// the first visit opens the welcome card (a narrow screen: a note that this is for a desktop); the header's button opens the tour again
	useEffect(() => {
		const open = () => go(0);
		window.addEventListener(TOUR_EVENT, open);
		const seen = new URLSearchParams(location.search).has('notour'); // for tests and links; otherwise every load starts with the welcome, as the demo itself starts again
		if (!seen) {
			if (window.innerWidth < NARROW) setNarrow(true);
			else setStep(0);
		}
		return () => window.removeEventListener(TOUR_EVENT, open);
	}, []); // eslint-disable-line react-hooks/exhaustive-deps

	// follows the target while the step is shown (it moves with the layout), and looks whether the visitor did what the step suggests
	const current = step === null ? null : STEPS[step]!;
	useLayoutEffect(() => {
		if (!current || step === null) return;
		let awayNow = !onPage(pathOf(current)), frame = 0, last = '', since = performance.now(), looked = 0, cardAt = { left: card.current?.offsetLeft ?? 0, top: card.current?.offsetTop ?? 0 };
		setAway(awayNow);
		const before = current.watch?.();
		let finished = false;
		let timer: ReturnType<typeof setTimeout> | undefined;
		const smooth = !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
		const loop = () => {
			frame = requestAnimationFrame(loop);
			const now = performance.now();
			const box = card.current, ring = spot.current, all = layer.current;
			if (!box || !ring || !all) return;
			// a modal dialog is above everything and makes the rest inert: the tour waits behind it
			all.hidden = document.querySelector('dialog:modal') !== null;
			// on another page than the step's, the tour points at the header's link to it: the visitor changes pages, never the tour
			const here = onPage(pathOf(current));
			if (here === awayNow) { awayNow = !here; setAway(!here); }
			const selector = here ? current.target : navLink(pathOf(current));
			const found = selector ? Array.from(document.querySelectorAll(selector)).map((e) => e.getBoundingClientRect()).filter((r) => r.width > 0 && r.height > 0) : [];
			const left = Math.min(...found.map((r) => r.left)), top = Math.min(...found.map((r) => r.top));
			const rect = found.length ? new DOMRect(left, top, Math.max(...found.map((r) => r.right)) - left, Math.max(...found.map((r) => r.bottom)) - top) : null;
			const shown = rect && rect.width > 0 && rect.height > 0 ? rect : null;
			if (selector && !shown && now - since > 1500) setMissing(true);
			if (shown) { since = now; setMissing(false); }
			const avoid = Array.from(document.querySelectorAll<HTMLElement>('[role="dialog"], dialog[open], aside[data-testid="picker"], [data-testid="tags-panel"], [role="menu"]')).filter((d) => d !== box && !all.contains(d)).map((d) => d.getBoundingClientRect()).filter((r) => r.width > 0 && r.height > 0);
			const at = place(shown, box.offsetWidth, box.offsetHeight, current.side, avoid);
			const key = `${avoid.map((r) => [r.left, r.top, r.width, r.height].map(Math.round).join()).join(';')}|${shown ? [shown.left, shown.top, shown.width, shown.height].map(Math.round).join() : 'none'}|${Math.round(at.left)},${Math.round(at.top)}`;
			if (key !== last) {
				const arriving = smooth && now - started < 400; // glide from the step before, then follow the layout at once
				// the card itself glides whenever it has to move far (a window opened where it stood), small shifts of the layout follow at once
				const far = smooth && Math.hypot(at.left - cardAt.left, at.top - cardAt.top) > 40;
				const glide = 'left .3s ease, top .3s ease, width .25s ease, height .25s ease';
				const first = box.style.left === ''; // the card appears where it belongs, at once: it only glides from one place to another
				box.style.transition = !first && (arriving || far) ? glide : 'none';
				ring.style.transition = arriving ? glide : 'none';
				cardAt = at;
				box.style.left = `${at.left}px`;
				box.style.top = `${at.top}px`;
				box.style.visibility = 'visible';
				if (shown) {
					const pad = 6;
					Object.assign(ring.style, { left: `${shown.left - pad}px`, top: `${shown.top - pad}px`, width: `${shown.width + 2 * pad}px`, height: `${shown.height + 2 * pad}px`, opacity: '1' });
				} else {
					ring.style.opacity = '0';
				}
				last = key;
			}
			if (current.watch && here && !finished && now - looked > 300) {
				looked = now;
				if (current.watch() !== before) {
					finished = true;
					setDone(true);
					// on by itself only where that does not take the visitor away from what they are doing: the next step on the same page
					const next = STEPS[step + 1];
					// not while the visitor is reading the card (the pointer on it, or the focus in it): then a second later again
					const advance = () => {
						const box = card.current;
						if (box && (box.matches(':hover') || box.contains(document.activeElement))) timer = setTimeout(advance, 1000);
						else go(step + 1);
					};
					if (next && next.target && pathOf(next) === pathOf(current)) timer = setTimeout(advance, lingerOf(current));
				}
			}
		};
		const started = performance.now();
		loop();
		return () => { cancelAnimationFrame(frame); clearTimeout(timer); };
	}, [step]); // eslint-disable-line react-hooks/exhaustive-deps

	// Escape ends the tour, unless something else is being typed or a dialog is open (which has its own Escape)
	useEffect(() => {
		if (step === null) return;
		const key = (e: KeyboardEvent) => {
			if (e.key !== 'Escape' || e.defaultPrevented || document.querySelector('dialog:modal')) return;
			const t = e.target as HTMLElement | null;
			if (t && (t.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName))) return;
			close();
		};
		window.addEventListener('keydown', key);
		return () => window.removeEventListener('keydown', key);
	}, [step]); // eslint-disable-line react-hooks/exhaustive-deps

	if (narrow) {
		return (
			<div className="fixed inset-0 z-[70] grid place-items-center bg-black/40 p-4">
				<div role="dialog" aria-label="About this demo" data-testid="tour-narrow" className="flex w-full max-w-sm flex-col gap-3 rounded-xl border border-line bg-panel p-5 shadow-xl">
					<h2 className="text-base font-semibold">Best on a desktop</h2>
					<p className="text-sm text-muted">This demo is a lab dashboard with live plots, on simulated instruments in your browser. It needs a larger screen: open it on a computer, where a short tour shows you around.</p>
					<div className="flex flex-wrap justify-end gap-2 pt-1">
						<Button onClick={close}>Look around anyway</Button>
						<a className="inline-flex h-8 items-center rounded-md bg-accent px-3 text-sm font-medium text-white hover:opacity-90" href="https://laborchestra.com">laborchestra.com</a>
					</div>
				</div>
			</div>
		);
	}
	if (!current || step === null) return null;
	const welcome = step === 0, end = step === LAST;
	return (
		<div ref={layer}>
			{/* a frame round the target: nothing is darkened, and nothing of it takes a click */}
			<div ref={spot} aria-hidden className="pointer-events-none fixed z-[60] rounded-xl opacity-0 ring-2 ring-accent" style={{ boxShadow: '0 0 0 5px color-mix(in srgb, var(--color-accent) 22%, transparent)' }} />
			<div
				ref={card}
				role="dialog"
				aria-label={`Tour: ${current.title}`}
				data-testid="tour-card"
				data-step={step}
				className="fixed z-[70] flex w-[22rem] max-w-[calc(100vw-1.5rem)] flex-col gap-2.5 rounded-xl border border-line bg-panel p-4 text-ink shadow-xl"
				style={{ visibility: 'hidden' }}
				onKeyDown={(e) => {
					if (e.key === 'ArrowRight') go(step + 1);
					if (e.key === 'ArrowLeft' && step > 0) go(step - 1);
				}}
			>
				<div className="flex items-start gap-2">
					<h2 className="min-w-0 flex-1 text-base font-semibold leading-6">{current.title}</h2>
					{!welcome && !end && <span className="pt-0.5 text-xs tabular-nums text-faint" data-testid="tour-count">{step} / {LAST - 1}</span>}
					<IconButton small icon="close" label="End the tour" data-testid="tour-close" onClick={close} />
				</div>
				<p className="text-sm leading-relaxed text-muted" aria-live="polite">{current.text}</p>
				{missing && (
					<p className="rounded-md bg-warn/10 px-2.5 py-2 text-sm text-warn" data-testid="tour-missing">
						This part is not on the page any more. <button type="button" className="underline" onClick={resetDemo}>Reset the demo</button> to get the example layout back.
					</p>
				)}
				{away && !missing && (
						<p className="flex gap-2 rounded-md bg-accent/10 px-2.5 py-2 text-sm text-ink" data-testid="tour-go">
							<span className="mt-0.5 flex-none text-accent"><Icon name="play" size={12} /></span>
							<span>Open the <b>{pageName(pathOf(current))}</b> page in the header.</span>
						</p>
					)}
					{current.try && !away && !done && !missing && (
					<p className="flex gap-2 rounded-md bg-accent/10 px-2.5 py-2 text-sm text-ink" data-testid="tour-try">
						<span className="mt-0.5 flex-none text-accent"><Icon name="play" size={12} /></span>
						<span>{current.try}</span>
					</p>
				)}
				{done && current.done && (
					<p className="flex gap-2 rounded-md bg-good/10 px-2.5 py-2 text-sm text-ink" data-testid="tour-done">
						<span className="mt-0.5 flex-none text-good"><Icon name="check" size={13} /></span>
						<span>{current.done}</span>
					</p>
				)}
				<div className="flex items-center gap-2 pt-1">
					{welcome ? (
						<>
							<span className="flex-1 text-xs text-faint">About a minute</span>
							<Button data-testid="tour-skip" onClick={close}>Explore on my own</Button>
							<Button variant="primary" data-testid="tour-start" autoFocus onClick={() => go(1)}>Take the tour</Button>
						</>
					) : end ? (
						<>
							<span className="flex-1" />
							<a className="inline-flex h-8 items-center whitespace-nowrap rounded-md border border-line px-3 text-sm hover:bg-hover" href="https://laborchestra.com/docs/" target="_blank" rel="noreferrer">Read the docs</a>
							<a className="inline-flex h-8 items-center whitespace-nowrap rounded-md bg-accent px-3 text-sm font-medium text-white hover:opacity-90" href="https://laborchestra.com/#start" target="_blank" rel="noreferrer" data-testid="tour-get">Try it in your lab</a>
						</>
					) : (
						<>
							{step > 1 && <Button variant="ghost" data-testid="tour-back" onClick={() => go(step - 1)}>Back</Button>}
							<span className="flex-1" />
							<Button variant="primary" data-testid="tour-next" onClick={() => go(step + 1)}>Next</Button>
						</>
					)}
				</div>
				{end && (
					<div className="flex items-center gap-3 text-xs text-faint">
						<button type="button" className="hover:text-ink" data-testid="tour-back" onClick={() => go(step - 1)}>Back</button>
						<button type="button" className="hover:text-ink" data-testid="tour-finish" onClick={close}>Keep exploring the demo</button>
					</div>
				)}
			</div>
		</div>
	);
}
