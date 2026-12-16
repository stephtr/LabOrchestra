// Screenshots of the real app for the website: node e2e/screenshots.mjs [outdir]
// (without outdir: <temp>/lo-website-shots; the pictures are png, and go into website/site/img/ as webp after cwebp -q 80 -resize 2000 0)
// (For the documentation: node e2e/docs-screenshots.mjs.) Starts a server on a copy of workspace/ with a few extra services, takes the
// pictures in light and dark, and stops the server again.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { chromium } from 'playwright-core';
import { PASSPHRASE, demoWorkspace, root, startServer } from './shots-lib.mjs';

const out = path.resolve(process.argv[2] ?? path.join(os.tmpdir(), 'lo-website-shots'));
fs.mkdirSync(out, { recursive: true });
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'lo-shots-'));
const server = await startServer({ workspace: demoWorkspace(dir), data: path.join(dir, 'data') });
const { url, script } = server;

let browser;
try {
	script("for d in ('acq', 'acq2', 'waveplates', 'rf', 'pressure', 'turbo', 'particle_name'): getattr(lab, d).wait_ready(90)");
	script("lab.acq.start(); lab.acq2.start(); lab.turbo.start(0); lab.turbo.start(1); time.sleep(12)");
	browser = await chromium.launch();
	for (const scheme of ['light', 'dark']) {
		const context = await browser.newContext({ viewport: { width: 1440, height: 860 }, deviceScaleFactor: 2, colorScheme: scheme });
		const page = await context.newPage();
		page.setDefaultTimeout(30000);
		const shot = async (name, opts = {}) => { await page.waitForTimeout(opts.wait ?? 1500); await page.screenshot({ path: path.join(out, `${name}-${scheme}.png`) }); console.log('shot', `${name}-${scheme}`); };
		await page.goto(`${url}/#token=${PASSPHRASE}`);
		await page.getByTestId('nav-devices').waitFor();
		await shot('dashboard', { wait: 4000 });

		await page.getByTestId('edit-toggle').click();
		await page.getByTestId('add-widget').click();
		await page.getByTestId('picker').waitFor();
		await shot('layout-editor');
		await page.getByLabel('Close panel').click();
		await page.getByTestId('edit-toggle').click();

		await page.getByTestId('nav-devices').click();
		await page.getByTestId('services').waitFor();
		await shot('devices');
		await page.getByTestId('new-service').click();
		await page.getByTestId('new-device-dialog').waitFor();
		await shot('new-service', { wait: 800 });
		await page.keyboard.press('Escape');

		await page.getByTestId('nav-procedures').click();
		await shot('procedures', { wait: 800 });
		await context.close();
	}
	// the picture at the top of laborchestra.com (dark, the size of its frame), as webp
	{
		const sharp = createRequire(path.join(root, 'docs/package.json'))('sharp');
		const context = await browser.newContext({ viewport: { width: 1366, height: 806 }, deviceScaleFactor: 2, colorScheme: 'dark' });
		const page = await context.newPage();
		await page.goto(`${url}/#token=${PASSPHRASE}`);
		await page.getByTestId('nav-devices').waitFor();
		await page.waitForTimeout(4000);
		await sharp(await page.screenshot()).webp({ quality: 85 }).toFile(path.join(out, 'hero.webp'));
		console.log('shot hero');
		await context.close();
	}
	// a run in progress, for the procedures page
	for (const scheme of ['light', 'dark']) {
		script("run = lab.start_procedure('detuning_scan', offsets_khz=[-300, -200, -100, 0, 100, 200, 300], duration_s=4, name='scan_" + scheme + "')\ntime.sleep(8)");
		const context = await browser.newContext({ viewport: { width: 1440, height: 860 }, deviceScaleFactor: 2, colorScheme: scheme });
		const page = await context.newPage();
		await page.goto(`${url}/#token=${PASSPHRASE}`);
		await page.getByTestId('nav-procedures').click();
		await page.waitForTimeout(2000);
		await page.screenshot({ path: path.join(out, `procedures-run-${scheme}.png`) });
		await context.close();
		script("for r in lab.list_runs():\n    if r['status'] in ('running', 'paused'): lab.abort_run(r['id'])\ntime.sleep(3)");
	}
} finally {
	await browser?.close();
	server.stop();
}
