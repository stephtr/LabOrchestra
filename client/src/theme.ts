import { useSyncExternalStore } from 'react';

export type Theme = 'system' | 'light' | 'dark';
const KEY = 'laborchestra.theme';
const EVENT = 'lo-theme';

export function getTheme(): Theme {
	try {
		const value = localStorage.getItem(KEY);
		return value === 'light' || value === 'dark' ? value : 'system';
	} catch {
		return 'system';
	}
}

/** The colours are `light-dark(...)`, so the page's `color-scheme` decides: `light dark` follows the system, one of them forces it. `data-theme` is for
 * Tailwind's `dark:` (tokens.css): without it, `dark:` follows the system. */
export function applyTheme(theme: Theme = getTheme()) {
	document.documentElement.style.colorScheme = theme === 'system' ? 'light dark' : theme;
	if (theme === 'system') delete document.documentElement.dataset.theme;
	else document.documentElement.dataset.theme = theme;
	window.dispatchEvent(new Event(EVENT)); // what is drawn on a canvas must be painted again
}

export function setTheme(theme: Theme) {
	try {
		if (theme === 'system') localStorage.removeItem(KEY);
		else localStorage.setItem(KEY, theme);
	} catch {
		// storage is blocked: the choice holds until the page is closed
	}
	applyTheme(theme);
}

/** The chosen theme (per browser, not per server: a screen in a dark lab is not a setting of the lab). */
export function useTheme(): Theme {
	return useSyncExternalStore((callback) => {
		window.addEventListener(EVENT, callback);
		return () => window.removeEventListener(EVENT, callback);
	}, getTheme);
}

export const THEME_EVENT = EVENT;
