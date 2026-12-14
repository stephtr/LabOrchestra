// Screenshots for the documentation: node e2e/docs-screenshots.mjs [only,these,names]
// Writes docs/src/assets/screenshots/<name>-light.webp and -dark.webp. Every scene runs on simulated instruments: a fresh, empty workspace
// for the first steps (as a new installation has), the example workspace for the rest. When the interface changes, run it again; never
// edit the pictures. A scene finds things by their data-testid, so keep those when changing the UI.
// Needs: pnpm build (client), dotnet build -c Release (server), python/.venv with the package, and docs/node_modules (sharp).
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { chromium } from 'playwright-core';
import { PASSPHRASE, demoWorkspace, root, startServer } from './shots-lib.mjs';

const sharp = createRequire(path.join(root, 'docs/package.json'))('sharp');
const out = path.join(root, 'docs/src/assets/screenshots');
const only = process.argv[2]?.split(',');
const wanted = (name) => !only || only.includes(name);
fs.mkdirSync(out, { recursive: true });
const dir = fs.realpathSync.native(fs.mkdtempSync(path.join(os.tmpdir(), 'lo-docshots-')));
const data = path.join(dir, 'data'); // shared, so that the Python environment of the first device is made once
const SCHEMES = ['light', 'dark'];
let browser;

async function save(png, name, scheme) {
	await sharp(png).webp({ quality: 82 }).toFile(path.join(out, `${name}-${scheme}.webp`));
	console.log('shot', `${name}-${scheme}`);
}

// Paths of this computer never go into a picture (they name the person who took it, and temporary folders look odd): shown instead are
// those of an example user.
const HOME = '/Users/anna';
const PATHS = [
	[path.join(dir, 'data', 'recordings'), `${HOME}/LabOrchestra-Recordings`],
	[path.join(dir, 'data-demo', 'recordings'), `${HOME}/LabOrchestra-Recordings`],
	[path.join(dir, 'empty-light'), `${HOME}/Documents/LabOrchestra`],
	[path.join(dir, 'empty-dark'), `${HOME}/Documents/LabOrchestra`],
	[path.join(dir, 'workspace'), `${HOME}/Documents/LabOrchestra`],
	[dir, `${HOME}/LabOrchestra`],
	[os.homedir(), HOME],
].flatMap(([from, to]) => [[from, to], [from.replace(/^\/private\//, '/'), to]]); // macOS shows /var/... and /private/var/... alike

async function tidy(page) {
	await page.evaluate((paths) => {
		const fix = (text) => paths.reduce((t, [from, to]) => t.split(from).join(to), text);
		const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
		for (let node = walker.nextNode(); node; node = walker.nextNode()) if (paths.some(([from]) => node.nodeValue.includes(from))) node.nodeValue = fix(node.nodeValue);
		for (const input of document.querySelectorAll('input, textarea')) if (paths.some(([from]) => input.value.includes(from))) input.value = fix(input.value);
		for (const node of document.querySelectorAll('[data-testid="token-created"] p, [data-testid="ai-created"] p')) if (/Network access is off|only works on this computer|Until laborchestra is published/.test(node.textContent)) node.remove();
		const addr = /https?:\/\/(127\.0\.0\.1|localhost):\d+/g;
		for (const node of document.querySelectorAll('[data-testid="token-created"] *, [data-testid="ai-created"] *, [data-testid="ai-address"]')) {
			for (const t of [...node.childNodes].filter((n) => n.nodeType === 3)) t.nodeValue = t.nodeValue.replace(addr, 'https://lab-pc:5443');
			if (node.tagName === 'INPUT' && addr.test(node.value)) node.value = node.value.replace(addr, 'https://lab-pc:5443');
		}
		document.activeElement?.blur?.(); // no focus ring in the picture
	}, PATHS);
}

/** The page, or the part around some elements (with a margin), as a picture. */
async function shoot(page, name, scheme, { around, pad = 16, wait = 800, height } = {}) {
	if (!wanted(name)) return;
	await page.waitForTimeout(wait);
	await tidy(page);
	if (height) return save(await page.screenshot({ clip: { x: 0, y: 0, width: page.viewportSize().width, height } }), name, scheme);
	if (!around) return save(await page.screenshot(), name, scheme);
	const boxes = [];
	for (const l of [around].flat()) boxes.push(await l.boundingBox());
	const view = page.viewportSize();
	const x = Math.max(0, Math.min(...boxes.map((b) => b.x)) - pad), y = Math.max(0, Math.min(...boxes.map((b) => b.y)) - pad);
	const right = Math.min(view.width, Math.max(...boxes.map((b) => b.x + b.width)) + pad), bottom = Math.min(view.height, Math.max(...boxes.map((b) => b.y + b.height)) + pad);
	return save(await page.screenshot({ clip: { x, y, width: right - x, height: bottom - y } }), name, scheme);
}

async function open(url, scheme, size = { width: 1280, height: 760 }, at = '/') {
	const context = await browser.newContext({ viewport: size, deviceScaleFactor: 2, colorScheme: scheme, reducedMotion: 'reduce' });
	const page = await context.newPage();
	page.setDefaultTimeout(60000);
	await page.goto(`${url}${at}#token=${PASSPHRASE}`);
	await page.getByTestId('nav-devices').waitFor();
	return page;
}

/** A new installation: empty workspace, then the first device, as on the page "Your first device". */
async function firstSteps(scheme) {
	const workspace = path.join(dir, `empty-${scheme}`);
	fs.mkdirSync(workspace);
	const server = await startServer({ workspace, data });
	try {
		const page = await open(server.url, scheme);
		await page.getByTestId('no-devices').waitFor();
		await shoot(page, 'empty-dashboard', scheme, { height: 300 });

		await page.getByTestId('nav-devices').click();
		await page.getByTestId('new-device').click();
		const dialog = page.getByTestId('new-device-dialog');
		await dialog.waitFor();
		await page.getByTestId('template-pressure_sensor').check();
		await page.getByTestId('new-device-name').fill('vacuum_gauge');
		await page.getByTestId('new-device-connection').selectOption('serial');
		await shoot(page, 'new-device', scheme, { around: dialog, pad: 20 });
		await page.getByTestId('create-device').click();
		await page.getByTestId('new-device-done').waitFor({ timeout: 300000 });
		await shoot(page, 'new-device-created', scheme, { around: dialog, pad: 20 });
		await dialog.getByRole('button', { name: 'Done' }).click();
		await page.getByTestId('row-status-vacuum_gauge').filter({ hasText: 'ready' }).waitFor({ timeout: 300000 });
		await shoot(page, 'devices-first', scheme, { wait: 1500 });

		await page.getByTestId('nav-dashboard').click();
		await page.waitForTimeout(3000);
		await shoot(page, 'dashboard-first', scheme, { height: 360 });
		await page.context().close();
	} finally {
		server.stop();
	}
}

/** The example workspace: the tour, layouts, recording, procedures, AI access. */
async function tour() {
	const workspace = demoWorkspace(dir);
	// a second view without a recording widget, so that the header shows the recording controls
	fs.writeFileSync(path.join(workspace, 'views/alignment.json'), JSON.stringify({
		version: 2, title: 'Alignment', order: 1,
		root: { id: 'n_al', kind: 'split', dir: 'column', sizes: [78, 22], children: [
			{ id: 'm_al', kind: 'main', widget: { id: 'w_al_osc', type: 'oscilloscope', device: 'acq' } },
			{ id: 'a_al', kind: 'area', widgets: [{ id: 'w_al_p1', type: 'pressure', device: 'pressure', props: { channel: 1 } }, { id: 'w_al_qwp', type: 'positioner', device: 'waveplates', props: { channel: 0 } }] },
		] },
	}, null, '\t'));
	const server = await startServer({ workspace, data: path.join(dir, 'data-demo') });
	const { url, script } = server;
	try {
		script("lab.set_secret('slack_token', 'xoxb-not-a-real-token')");
		script("for d in ('acq', 'acq2', 'waveplates', 'rf', 'pressure', 'turbo', 'particle_name'): getattr(lab, d).wait_ready(120)");
		script("lab.acq.start(); lab.acq2.start(); lab.turbo[0].start(); lab.turbo[1].start(); time.sleep(12)");
		for (const scheme of SCHEMES) {
			const wide = { width: 1440, height: 860 };
			let page = await open(url, scheme, wide);
			await shoot(page, 'dashboard', scheme, { wait: 4000 });

			await page.getByTestId('edit-toggle').click();
			await page.getByTestId('add-widget').click();
			await page.getByTestId('picker').waitFor();
			await shoot(page, 'edit-mode', scheme, { wait: 1500 });
			if (wanted('new-widget')) {
				await page.getByTestId('new-widget').click();
				const wd = page.getByRole('dialog');
				await wd.waitFor();
				await page.getByTestId('widget-template-device_control').check();
				await page.getByTestId('new-widget-name').fill('big_pressure');
				await shoot(page, 'new-widget', scheme, { around: wd, pad: 20 });
				await page.keyboard.press('Escape');
			}
			await page.getByLabel('Close panel').click();
			await page.getByTestId('edit-toggle').click();

			await page.getByTestId('nav-devices').click();
			await page.getByTestId('services').waitFor();
			await shoot(page, 'devices', scheme, { wait: 1500 });

			if (wanted('new-service')) {
				await page.getByTestId('new-service').click();
				const sd = page.getByRole('dialog');
				await sd.waitFor();
				await page.getByTestId('template-uploader').check();
				await page.getByTestId('new-device-name').fill('pressure_uploader');
				await shoot(page, 'new-service', scheme, { around: sd, pad: 20 });
				await page.keyboard.press('Escape');
			}

			await page.getByTestId('nav-settings').click(); // what is set up once: the tabs of the settings page
			if (['environments', 'secrets', 'remote-workers'].some(wanted)) {
				for (const [id, name, tab] of [['environments', 'environments', 'python'], ['secrets', 'secrets', 'python'], ['remote-workers', 'remote-workers', 'access']]) {
					await page.getByTestId(`settings-tab-${tab}`).click();
					const panel = page.getByTestId(id);
					await panel.scrollIntoViewIfNeeded();
					if (id === 'remote-workers') {
						// a remote device exists only for this picture (in the list of devices it would wait for a worker that never comes)
						script("lab._run(lab._async._hub.invoke('add_device', 'camera_pc', {'remote': True, 'description': 'Camera on the computer next to the cavity'}))");
						await page.getByTestId('token-device').waitFor();
						await page.getByTestId('token-label').fill('lab PC 2');
						await page.getByTestId('token-create').click();
						await page.getByTestId('token-created').waitFor();
					}
					await shoot(page, name, scheme, { around: panel, pad: 12 });
					if (id === 'remote-workers' && wanted(name)) {
						script("hub = lab._async._hub\nfor t in lab._run(hub.invoke('list_tokens')):\n    lab._run(hub.invoke('revoke_token', t['id']))\nlab._run(hub.invoke('remove_device', 'camera_pc'))");
					}
				}
			}

			await page.getByTestId('settings-tab-access').click();
			const ai = page.getByTestId('ai-access');
			await ai.scrollIntoViewIfNeeded();
			await shoot(page, 'ai-access', scheme, { around: ai, pad: 12 });

			if (wanted('ai-access-created')) {
				await page.getByTestId('ai-token-label').fill('Anna’s notebook');
				await page.getByTestId('ai-token-create').click();
				await page.getByTestId('ai-created').waitFor();
				await shoot(page, 'ai-access-created', scheme, { around: ai, pad: 12 });
			}
			await page.getByTestId('settings-tab-data').click();
			await page.getByTestId('change-recording-folder').scrollIntoViewIfNeeded();
			await page.getByTestId('change-recording-folder').click();
			const folder = page.getByTestId('recording-folder-dialog');
			await folder.waitFor();
			await page.getByTestId('recording-folder').fill(path.join(os.homedir(), 'LabOrchestra-Recordings', '{year}', '{date}'));
			await shoot(page, 'recording-folder', scheme, { around: folder, pad: 20, wait: 1200 });
			await page.keyboard.press('Escape');
			await page.context().close();

			page = await open(url, scheme, wide, '/views/alignment');
			const name = page.getByTestId('header-recording-name');
			await name.waitFor();
			await name.fill('alignment');
			await shoot(page, 'recording-bar', scheme, { around: page.getByTestId('header-recording-widget'), pad: 14 });
			await page.context().close();
		}
		for (const scheme of SCHEMES) {
			if (!wanted('procedures') && !wanted('run-dialog')) break;
			const page = await open(url, scheme, { width: 1440, height: 860 });
			await page.getByTestId('nav-procedures').click();
			await page.getByTestId('procedure-detuning_scan').waitFor();
			await shoot(page, 'procedures', scheme, { around: page.getByTestId('procedure-detuning_scan'), pad: 16 });
			await page.getByTestId('run-detuning_scan').click();
			const rd = page.getByRole('dialog');
			await rd.waitFor();
			await shoot(page, 'run-dialog', scheme, { around: rd, pad: 20 });
			await page.context().close();
		}
		if (['camera', 'camera-difference'].some(wanted)) {
			// a view with only the simulated camera, running
			fs.writeFileSync(path.join(workspace, 'views/camera.json'), JSON.stringify({ version: 2, title: 'Camera', order: 2, root: { id: 'm_cam', kind: 'main', widget: { id: 'w_cam', type: 'camera', device: 'camera' } } }, null, '\t'));
			script("lab.camera.wait_ready(120); lab.camera.start(); time.sleep(2)");
			for (const scheme of SCHEMES) {
				const page = await open(url, scheme, { width: 1280, height: 760 }, '/views/camera');
				await page.getByTestId('camera-canvas').waitFor();
				await shoot(page, 'camera', scheme, { wait: 2500 });
				if (wanted('camera-difference')) {
					await page.getByTestId('camera-view-differential').click();
					await page.getByTestId('camera-processing-settings').click();
					await page.getByTestId('camera-processing').waitFor();
					await shoot(page, 'camera-difference', scheme, { wait: 2500 });
				}
				await page.context().close();
			}
			script("lab.camera.set_processing('none'); lab.camera.stop()");
		}
		for (const scheme of SCHEMES) {
			if (!wanted('procedures-run')) break;
			script("run = lab.start_procedure('detuning_scan', offsets_khz=[-300, -200, -100, 0, 100, 200, 300], duration_s=4, name='scan')\ntime.sleep(8)");
			const page = await open(url, scheme, { width: 1440, height: 860 });
			await page.getByTestId('nav-procedures').click();
			await shoot(page, 'procedures-run', scheme, { wait: 2000 });
			await page.context().close();
			script("for r in lab.list_runs():\n    if r['status'] in ('running', 'paused'): lab.abort_run(r['id'])\ntime.sleep(3)");
		}
	} finally {
		server.stop();
	}
}

/** The tray app's own window: it renders itself (`--ui-check`, the release test), in both colour schemes, with example folders. */
async function trayWindows() {
	const program = path.join(root, `desktop/LabOrchestra.Tray/bin/Release/net11.0/LabOrchestra${process.platform === 'win32' ? '.exe' : ''}`);
	if (!fs.existsSync(program)) throw new Error('the tray app is not built: dotnet build -c Release desktop/LabOrchestra.Tray');
	for (const scheme of SCHEMES) {
		const folder = path.join(dir, `tray-${scheme}`);
		const done = spawnSync(program, ['--ui-check', folder, '--config', path.join(dir, `tray-${scheme}.json`)], {
			env: { ...process.env, LABORCHESTRA_UI_THEME: scheme, LABORCHESTRA_UI_EXAMPLE_HOME: '/Users/anna', LABORCHESTRA_UI_EXAMPLE_HOST: 'lab-pc' }, encoding: 'utf8', timeout: 120000,
		});
		if (done.status !== 0) throw new Error(`the tray app's ui check failed: ${done.stderr}`);
		for (const [file, name] of [['setup', 'tray-setup'], ['network', 'tray-network'], ['update', 'tray-update'], ['install_ready', 'tray-update-ready']]) if (wanted(name)) await save(path.join(folder, `${file}.png`), name, scheme);
	}
}

try {
	browser = await chromium.launch();
	if (['tray-setup', 'tray-network', 'tray-update', 'tray-update-ready'].some(wanted)) await trayWindows();
	if (['empty-dashboard', 'new-device', 'new-device-created', 'devices-first', 'dashboard-first'].some(wanted)) for (const scheme of SCHEMES) await firstSteps(scheme);
	if (['dashboard', 'edit-mode', 'devices', 'ai-access', 'recording-folder', 'recording-bar', 'procedures-run', 'procedures', 'run-dialog', 'new-widget', 'new-service', 'environments', 'secrets', 'remote-workers', 'ai-access-created', 'camera', 'camera-difference'].some(wanted)) await tour();
} finally {
	await browser?.close();
	fs.rmSync(dir, { recursive: true, force: true });
}
