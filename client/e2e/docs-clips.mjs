// Short screen recordings of the real app for the website: node e2e/docs-clips.mjs <output folder> [only,these,names]
// Writes <name>.mp4 and <name>.webm (silent, looping) and <name>-poster.webp. Like docs-screenshots.mjs it runs on simulated instruments; the
// pointer is drawn into the page (a recording has no system cursor) and moves like a hand: eased, never jumping. Needs ffmpeg on the PATH,
// pnpm build (client), dotnet build -c Release (server), python/.venv with the package, and docs/node_modules (sharp).
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { chromium } from 'playwright-core';
import { PASSPHRASE, demoWorkspace, root, startServer } from './shots-lib.mjs';

const sharp = createRequire(path.join(root, 'docs/package.json'))('sharp');
const out = path.resolve(process.argv[2] ?? 'clips');
const only = process.argv[3]?.split(',');
const wanted = (name) => !only || only.includes(name);
fs.mkdirSync(out, { recursive: true });
const dir = fs.realpathSync.native(fs.mkdtempSync(path.join(os.tmpdir(), 'lo-clips-')));
const SIZE = { width: 1440, height: 860 };

// the pointer: an arrow that the script places itself (window.__pointer), so that it is exactly where the mouse is, also during a native drag,
// when the page gets no mousemove, and when a layout change makes the browser send mouse events of its own
// (one transform and no transition: an animated scale made the browser keep the pointer at an old place while the button was down)
const POINTER = `
(() => {
	// A native drag shows the browser's own picture of what is dragged (setDragImage), which a recording of the page does not contain: the
	// picture is remembered here and drawn as a copy that follows the pointer.
	let image = null, ghost = null, grab = { x: 20, y: 20 }, last = { x: 0, y: 0 };
	const original = DataTransfer.prototype.setDragImage;
	DataTransfer.prototype.setDragImage = function (el, x, y) { image = { el, x, y }; return original.call(this, el, x, y); };
	const place = () => { if (ghost) ghost.style.transform = 'translate(' + (last.x - grab.x) + 'px,' + (last.y - grab.y) + 'px)'; };
	const drop = () => { ghost?.remove(); ghost = null; image = null; };
	addEventListener('dragstart', () => {
		if (!image) return;
		ghost = image.el.cloneNode(true);
		grab = { x: image.x, y: image.y };
		ghost.style.cssText += ';position:fixed;left:0;top:0;right:auto;bottom:auto;margin:0;pointer-events:none;z-index:2147483646;opacity:.9;box-shadow:0 8px 24px rgba(0,0,0,.45);border-radius:8px';
		document.body.appendChild(ghost);
		place();
	});
	for (const type of ['dragend', 'drop']) addEventListener(type, () => setTimeout(drop, 0), true);
	const make = () => {
		const el = document.createElement('div');
		el.style.cssText = 'position:fixed;left:0;top:0;width:22px;height:22px;z-index:2147483647;pointer-events:none;transform:translate(-100px,-100px);transform-origin:3px 2px;filter:drop-shadow(0 1px 2px rgba(0,0,0,.45))';
		el.innerHTML = '<svg viewBox="0 0 24 24" width="22" height="22"><path d="M3 2l7 18 2.6-7.4L20 10z" fill="#fff" stroke="#111" stroke-width="1.6" stroke-linejoin="round"/></svg>';
		document.documentElement.appendChild(el);
		window.__pointer = (x, y, pressed) => { last = { x, y }; el.style.transform = 'translate(' + (x - 3) + 'px,' + (y - 2) + 'px) scale(' + (pressed ? .8 : 1) + ')'; place(); };
	};
	if (document.documentElement) make(); else addEventListener('DOMContentLoaded', make);
})();`;

let browser;

/** A hand on the mouse: moves with an eased speed, a frame at a time, so that the recording shows a path and not a jump. */
function hand(page) {
	let at = { x: 700, y: 430 };
	let pressed = false;
	const show = () => page.evaluate(([x, y, p]) => window.__pointer?.(x, y, p), [at.x, at.y, pressed]);
	const ease = (t) => (t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2);
	const glide = async (to, ms = 700) => {
		const from = at;
		const steps = Math.max(2, Math.round(ms / 20));
		for (let i = 1; i <= steps; i++) {
			const t = ease(i / steps);
			at = { x: from.x + (to.x - from.x) * t, y: from.y + (to.y - from.y) * t };
			await page.mouse.move(at.x, at.y);
			await show();
			await page.waitForTimeout(16);
		}
	};
	const centre = async (locator) => { const b = await locator.boundingBox(); return { x: b.x + b.width / 2, y: b.y + b.height / 2 }; };
	const press = async () => { pressed = true; await page.mouse.down(); await show(); };
	const release = async () => { pressed = false; await page.mouse.up(); await show(); };
	return {
		glide,
		centre,
		async click(locator, ms = 450) {
			await locator.waitFor();
			await page.waitForTimeout(200); // (a button that is still sliding in has not reached its place)
			await glide(await centre(locator), ms);
			await page.waitForTimeout(150);
			await press();
			await page.waitForTimeout(110);
			await release();
		},
		/** Picks something up, carries it to a place, shows the drop mark for a moment, lets go. */
		async drag(source, to, { pause = 450, ms = 800 } = {}) {
			await glide(await centre(source), 400);
			await page.waitForTimeout(200);
			await press();
			await glide({ x: at.x + 14, y: at.y + 10 }, 200); // the browser starts the drag after a few pixels
			await page.waitForTimeout(350); // ... and the little card that the page shows for it needs a moment to appear
			await glide(to, ms);
			await page.waitForTimeout(pause);
			await release();
			// (headless Chromium paints the page after a native drop only when the mouse moves again)
			for (let i = 0; i < 8; i++) await glide({ x: at.x + 2, y: at.y + 1 }, 60);
		},
	};
}

/** Records what `scene` does. The browser's own screen recording lags behind the page (a drop shows up a second late, the pointer hops), so
 *  the page is photographed instead, over and over, and every picture keeps the time it was taken: the clip is put together from them with
 *  those times, so it runs as the page ran. The time before `begin()` was called is cut off. */
async function record(name, url, scene) {
	if (!wanted(name)) return;
	const context = await browser.newContext({ viewport: SIZE, colorScheme: 'dark', reducedMotion: 'no-preference' });
	await context.addInitScript(POINTER);
	const page = await context.newPage();
	page.setDefaultTimeout(60000);
	await page.goto(`${url}/#token=${PASSPHRASE}`);
	await page.getByTestId('nav-devices').waitFor();
	const frames = [];
	let started = null;
	// the compositor's own frames (as many as the page paints, so a short animation is in the clip), each with the time it was painted
	const cdp = await context.newCDPSession(page);
	cdp.on('Page.screencastFrame', (f) => {
		frames.push({ at: performance.now(), picture: Buffer.from(f.data, 'base64'), kept: started !== null });
		cdp.send('Page.screencastFrameAck', { sessionId: f.sessionId }).catch(() => {});
	});
	await cdp.send('Page.startScreencast', { format: 'jpeg', quality: 85, everyNthFrame: 1 });
	await scene(page, { begin: () => { started = performance.now(); }, hand: hand(page) });
	await cdp.send('Page.stopScreencast');
	const poster = frames.find((f) => f.kept)?.picture ?? frames.at(-1).picture;
	await context.close();

	const shots = frames.filter((f) => f.kept);
	const folder = path.join(dir, `frames-${name}`);
	fs.mkdirSync(folder, { recursive: true });
	const list = [];
	shots.forEach((f, i) => {
		const file = path.join(folder, `${String(i).padStart(5, '0')}.jpg`);
		fs.writeFileSync(file, f.picture);
		const next = shots[i + 1]?.at ?? f.at + 40;
		list.push(`file '${file}'`, `duration ${((next - f.at) / 1000).toFixed(4)}`);
	});
	list.push(`file '${path.join(folder, `${String(shots.length - 1).padStart(5, '0')}.jpg`)}'`); // (the last one is named twice: the concat format ignores the duration of the final entry)
	const listFile = path.join(folder, 'frames.txt');
	fs.writeFileSync(listFile, list.join('\n'));
	const base = path.join(out, name);
	const input = ['-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', listFile, '-an', '-vf', 'fps=25,scale=1280:-2'];
	execFileSync('ffmpeg', [...input, '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', '27', '-preset', 'slow', '-movflags', '+faststart', `${base}.mp4`]);
	execFileSync('ffmpeg', [...input, '-c:v', 'libvpx-vp9', '-b:v', '0', '-crf', '38', '-row-mt', '1', `${base}.webm`]);
	await sharp(poster).webp({ quality: 80 }).toFile(`${base}-poster.webp`);
	const seconds = ((shots.at(-1).at - shots[0].at) / 1000).toFixed(1);
	console.log('clip', name, `${shots.length} pictures, ${seconds} s,`, (fs.statSync(`${base}.mp4`).size / 1024).toFixed(0) + ' KB mp4', (fs.statSync(`${base}.webm`).size / 1024).toFixed(0) + ' KB webm');
}

async function main() {
	const workspace = demoWorkspace(dir);
	// the clip adds the chamber pressure tile itself, so the view starts without it
	const viewFile = path.join(workspace, 'views/dashboard.json');
	const view = JSON.parse(fs.readFileSync(viewFile, 'utf8'));
	const strip = (node) => { if (node.kind === 'area') node.widgets = node.widgets.filter((w) => !(w.type === 'pressure' && w.props?.channel === 1)); (node.children ?? []).forEach(strip); };
	strip(view.root);
	fs.writeFileSync(viewFile, JSON.stringify(view, null, '\t'));
	const server = await startServer({ workspace, data: path.join(dir, 'data') });
	const { url, script } = server;
	browser = await chromium.launch();
	try {
		script("for d in ('acq', 'acq2', 'waveplates', 'rf', 'pressure', 'turbo'): getattr(lab, d).wait_ready(120)");
		script("lab.acq.start(); lab.acq2.start(); lab.turbo.start(0); lab.turbo.start(1); time.sleep(10)");

		// Arrange the dashboard: edit, add a widget from the list, move a pane next to the other, resize, done.
		await record('arrange', url, async (page, { begin, hand }) => {
			await page.getByTestId('osc-canvas').first().waitFor();
			await page.waitForTimeout(3000);
			begin();
			await page.waitForTimeout(700);
			await hand.click(page.getByTestId('edit-toggle'));
			await page.waitForTimeout(500);
			await hand.click(page.getByTestId('add-widget'));
			await page.getByTestId('picker').waitFor();
			await page.waitForTimeout(700);
			await hand.click(page.getByTestId('group-pressure'), 500);
			const tile = page.getByTestId('add-pressure-pressure-1');
			await tile.waitFor();
			await page.waitForTimeout(300);
			// next to the fore vacuum tile (the right half of it: the new one goes after it)
			const next = await page.locator('[data-area-item]').filter({ hasText: 'Fore vacuum' }).boundingBox();
			await hand.drag(tile, { x: next.x + next.width * 0.8, y: next.y + next.height / 2 });
			await page.waitForTimeout(900);
			await hand.click(page.getByLabel('Close panel'), 500);
			await page.waitForTimeout(500);
			// the lower oscilloscope next to the upper one
			const panes = page.locator('[data-testid^="pane-"]');
			const upper = await panes.first().boundingBox();
			await hand.drag(page.locator('[data-testid^="handle-"]').nth(1), { x: upper.x + upper.width - 120, y: upper.y + upper.height / 2 }, { pause: 500, ms: 900 });
			await page.waitForTimeout(1000);
			await hand.click(page.getByTestId('edit-toggle'), 600);
			await page.waitForTimeout(2000);
		});
	} finally {
		await browser?.close();
		server.stop();
	}
}

await main();
