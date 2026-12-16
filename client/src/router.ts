import { useSyncExternalStore } from 'react';
import { flushSync } from 'react-dom';
import { isDemo } from './store';

const listeners = new Set<() => void>();
const notify = () => listeners.forEach((listener) => listener());
window.addEventListener('popstate', notify);

/** The demo (demo/) keeps the page in the address' fragment (`/#/devices`), not in its path, so a static host without a fallback to index.html serves it at any address. */
const inFragment = () => isDemo() || new URLSearchParams(location.search).has('demo');
/** The page the address names: `/`, `/devices`, `/settings/data`, `/views/<id>`. */
export const currentPath = (): string => (inFragment() ? location.hash.slice(1) || '/' : location.pathname);
/** What an `href` of a link to `path` is, so that opening it in a new tab works too. */
export const href = (path: string): string => (inFragment() ? `${location.pathname}${location.search}#${path}` : path);

/** Goes to another page of the app without reloading. */
export function navigate(path: string) {
	if (path === currentPath()) return;
	history.pushState(null, '', href(path));
	notify();
}

export function usePath(): string {
	return useSyncExternalStore(
		(listener) => {
			listeners.add(listener);
			return () => listeners.delete(listener);
		},
		currentPath,
	);
}

/** The pages in the order of the navigation bar: going to a later one slides forward, to an earlier one back. All dashboards are one page. */
const PAGES = ['/', '/procedures', '/devices', '/settings'];
const pageIndex = (path: string) => Math.max(0, PAGES.findIndex((p) => p !== '/' && path.startsWith(p)));

/** Goes to another page of the navigation bar (the dashboard, procedures, devices, settings): the content slides in from the side where that page lies in the bar. */
export function navigatePage(path: string) {
	const here = pageIndex(currentPath());
	const there = pageIndex(path);
	if (here === there) return navigate(path);
	navigateSliding(path, there > here ? 'forward' : 'back');
}

/** Goes to another page and slides the content region (`view-transition-name: page-content`, which the content of every page has) in from the side the target lies on.
 * Uses the browser's View Transitions: the old content is a picture, so nothing is rendered twice (streams run once). Without that API, or
 * with reduced motion, it just navigates. */
export function navigateSliding(path: string, direction: 'forward' | 'back') {
	const doc = document as Document & { startViewTransition?: (update: () => void) => { finished: Promise<void> } };
	if (path === currentPath()) return;
	if (!doc.startViewTransition || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return navigate(path);
	const root = document.documentElement;
	root.dataset.slide = direction;
	const clear = () => delete root.dataset.slide;
	try {
		doc.startViewTransition(() => flushSync(() => navigate(path))).finished.then(clear, clear);
	} catch {
		clear();
		navigate(path);
	}
}
