'use client';

import { ReactNode, useCallback, useEffect, useRef, useState } from 'react';

export type SnapPage = {
	id: string; // also used as URL hash, e.g. http://…:3000/#sense
	label: string;
	content: ReactNode;
};

/**
 * Full-screen pages stacked vertically: scroll down (or Alt+↓ / Alt+→) to get to the next page,
 * jump directly via the dot navigation on the right. Pages are only mounted when they come into view
 * for the first time and then stay mounted (an iframe does not reload when you jump back and forth).
 */
export function SnapPages({ pages }: { pages: SnapPage[] }) {
	const containerRef = useRef<HTMLDivElement>(null);
	const [active, setActive] = useState(0);
	const [mounted, setMounted] = useState<ReadonlySet<number>>(() => new Set([0]));

	const sectionAt = (i: number) =>
		containerRef.current?.querySelector<HTMLElement>(`section[data-index="${i}"]`) ?? null;

	const jump = useCallback(
		(i: number, behavior: ScrollBehavior = 'smooth') => {
			if (i < 0 || i >= pages.length) return;
			setMounted((m) => (m.has(i) ? m : new Set(m).add(i)));
			sectionAt(i)?.scrollIntoView({ behavior, block: 'start' });
		},
		[pages.length],
	);

	// which page is visible (≥ 60 %) and which pages have started to come into view (→ mount them)
	useEffect(() => {
		const root = containerRef.current;
		if (!root) return;
		const observer = new IntersectionObserver(
			(entries) => {
				for (const entry of entries) {
					const i = Number((entry.target as HTMLElement).dataset.index);
					if (entry.isIntersecting) setMounted((m) => (m.has(i) ? m : new Set(m).add(i)));
					if (entry.intersectionRatio >= 0.6) setActive(i);
				}
			},
			{ root, threshold: [0, 0.6] },
		);
		root.querySelectorAll('section[data-index]').forEach((s) => observer.observe(s));
		return () => observer.disconnect();
	}, [pages.length]);

	// open the page from the URL hash (#sense) on load …
	useEffect(() => {
		const i = pages.findIndex((p) => `#${p.id}` === window.location.hash);
		if (i > 0) jump(i, 'auto');
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, []);

	// … and keep the hash up to date, so a reload or a shared link lands on the same page
	useEffect(() => {
		const hash = active === 0 ? '' : `#${pages[active].id}`;
		if (window.location.hash !== hash) {
			window.history.replaceState(null, '', `${window.location.pathname}${window.location.search}${hash}`);
		}
	}, [active, pages]);

	// Alt+↓/→ next page, Alt+↑/← previous page (Alt so that inputs and the charts keep their arrow keys)
	useEffect(() => {
		const onKeyDown = (e: KeyboardEvent) => {
			if (!e.altKey) return;
			if (e.key === 'ArrowDown' || e.key === 'ArrowRight') {
				e.preventDefault();
				jump(active + 1);
			} else if (e.key === 'ArrowUp' || e.key === 'ArrowLeft') {
				e.preventDefault();
				jump(active - 1);
			}
		};
		window.addEventListener('keydown', onKeyDown);
		return () => window.removeEventListener('keydown', onKeyDown);
	}, [active, jump]);

	return (
		<div className="relative h-dvh w-full">
			<div
				ref={containerRef}
				className="h-full w-full overflow-y-auto overscroll-contain snap-y snap-mandatory [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
			>
				{pages.map((page, i) => (
					<section
						key={page.id}
						data-index={i}
						aria-label={page.label}
						className="relative h-dvh w-full snap-start snap-always overflow-hidden"
					>
						{mounted.has(i) ? page.content : null}
					</section>
				))}
			</div>

			<nav
				aria-label="Pages"
				className="fixed right-2 top-1/2 z-50 flex -translate-y-1/2 flex-col items-end gap-2.5 rounded-full bg-content1/60 px-1.5 py-2.5 shadow-medium backdrop-blur-md opacity-50 transition-opacity duration-300 hover:opacity-100"
			>
				{pages.map((page, i) => (
					<button
						key={page.id}
						type="button"
						onClick={() => jump(i)}
						aria-label={page.label}
						aria-current={i === active ? 'page' : undefined}
						className="group relative flex items-center"
					>
						<span className="pointer-events-none absolute right-5 whitespace-nowrap rounded-md bg-content1 px-2 py-0.5 text-xs font-medium shadow-small opacity-0 translate-x-1 transition-all duration-200 group-hover:opacity-100 group-hover:translate-x-0">
							{page.label}
							<kbd className="ml-1.5 text-[10px] text-default-400">
								Alt+{i > active ? '↓' : i < active ? '↑' : '·'}
							</kbd>
						</span>
						<span
							className={`block w-2 rounded-full transition-all duration-300 ${
								i === active
									? 'h-6 bg-primary'
									: 'h-2 bg-default-400 group-hover:h-3 group-hover:bg-default-600'
							}`}
						/>
					</button>
				))}
			</nav>
		</div>
	);
}
