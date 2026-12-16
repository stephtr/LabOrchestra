// The steps of a dialog as view transitions: the dialog changes its size smoothly instead of jumping, and one thing that was clicked may
// glide to the place where it stands afterwards (the chosen driver's row becomes the card at the top), so that one sees where it went.
// Without motion (the system's "reduce motion"), or in a browser without view transitions, a step is made at once.
import { flushSync } from 'react-dom';

/** An element that stays through a step and moves: `from` as it is before the step, `to` looked up once the step is made. Both get the
 *  view transition name `name` for the time of the step (its timing is in styles.css). */
export type Glide = { name: string; from?: HTMLElement | null; to?: () => HTMLElement | null };
export type Step = (update: () => void, glide?: Glide) => void;

type Transitions = Document & { startViewTransition?: (update: () => void) => { finished: Promise<unknown> } };
let latest = 0; // the number of the step made last: a step that was cut short by the next one leaves the cleaning up to that one
let running = false;
const named = new Set<HTMLElement>();

function clear(dialog: HTMLElement) {
	for (const element of named) element.style.viewTransitionName = '';
	named.clear();
	delete dialog.dataset.glide;
}

/** Makes `update` (state changes of React) as one step of `dialog`. A dialog is in the top layer, which the picture of the page during a
 *  transition leaves out: the dialog and its backdrop get names of their own for that time (`data-glide`, styles.css), or the dialog
 *  would be gone while something moves. */
export function dialogStep(dialog: HTMLDialogElement | null, update: () => void, glide?: Glide): void {
	const doc = document as Transitions;
	if (!dialog || !doc.startViewTransition || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return update();
	const mine = ++latest;
	clear(dialog);
	const name = (element: HTMLElement | null | undefined) => {
		if (!element || !glide) return;
		element.style.viewTransitionName = glide.name;
		named.add(element);
	};
	name(glide?.from);
	dialog.dataset.glide = '';
	running = true;
	const done = () => {
		if (mine !== latest) return;
		running = false;
		clear(dialog);
	};
	doc.startViewTransition(() => {
		flushSync(update);
		// what moved is gone from the page or stands for something else now; its name goes to the element it became
		if (glide?.from) glide.from.style.viewTransitionName = '';
		name(glide?.to?.());
	}).finished.then(done, done);
}

/** For a change that comes by itself (an answer of the server): a step of its own, unless a step is on its way, in which the change
 *  simply shows (what a transition shows of the new state is live), instead of cutting that step short. */
export function dialogSettle(dialog: HTMLDialogElement | null, update: () => void): void {
	if (running) update();
	else dialogStep(dialog, update);
}
