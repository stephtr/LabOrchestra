// Browser, script and device against the real server. Needs: pnpm build (client), dotnet build -c Release (server),
// and the python package installed in the interpreter given by LABORCHESTRA_PYTHON.
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const win = process.platform === 'win32';
const python =
	process.env.LABORCHESTRA_PYTHON ?? path.join(root, 'python/.venv', win ? 'Scripts/python.exe' : 'bin/python');
const dll = path.join(root, 'server/LabOrchestra.Server/bin/Release/net11.0/LabOrchestra.Server.dll');
const PASSPHRASE = 'e2e-passphrase';

const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'lo-e2e-'));
// exact recording names for most of the test; numbering is switched on in the browser where it is tested
fs.mkdirSync(path.join(dir, 'data'), { recursive: true });
fs.writeFileSync(path.join(dir, 'data', 'recordings.json'), '{"recording_numbering": "false"}');
fs.mkdirSync(path.join(dir, 'workspace/devices'), { recursive: true });
fs.copyFileSync(path.join(root, 'python/tests/devices/demo_pressure.py'), path.join(dir, 'workspace/devices/demo_pressure.py'));
fs.writeFileSync(
	path.join(dir, 'workspace/devices.json'),
	JSON.stringify({ devices: { pressure: { file: 'devices/demo_pressure.py', config: { noise: 0 } } } }),
);
const freePort = () => new Promise((resolve) => {
	const s = net.createServer().listen(0, '127.0.0.1', () => {
		const p = s.address().port;
		s.close(() => resolve(p));
	});
});
const port = await freePort();
const url = `http://127.0.0.1:${port}`;
const networkPort = await freePort();
const networkUrl = `https://localhost:${networkPort}`; // what another computer would use

// "Open in editor" starts a program on the server's computer: a stand-in that writes down what it was asked to open
const editorLog = path.join(dir, 'editor.log');
const editor = path.join(dir, win ? 'editor.cmd' : 'editor.sh');
fs.writeFileSync(editor, win ? `@echo %* > "${editorLog}"\r\n` : `#!/bin/sh\necho "$@" > "${editorLog}"\n`);
fs.chmodSync(editor, 0o755);

const servers = []; // every server this test started, for the logs of a failure
function startServer() {
	const process_ = spawn('dotnet', [dll, '--urls', url], {
		env: {
			...process.env,
			LABORCHESTRA_WORKSPACE: path.join(dir, 'workspace'),
			LABORCHESTRA_PYTHON: python,
			LABORCHESTRA_PASSPHRASE: PASSPHRASE,
			LABORCHESTRA_DATA_DIR: path.join(dir, 'data'),
			LABORCHESTRA_EDITOR: editor,
			LABORCHESTRA_CLAUDE_DESKTOP_CONFIG: path.join(dir, 'claude_desktop_config.json'), // "Set up Claude Desktop" writes here, not into the real settings
			LABORCHESTRA_CLAUDE: editor, // and a stand-in for the `claude` program
			LABORCHESTRA_HISTORY_INTERVAL_S: '0.3', // the history widgets have something to show within a test
			LABORCHESTRA_NETWORK: 'true',
			LABORCHESTRA_NETWORK_NAMES: 'localhost',
			LABORCHESTRA_NETWORK_PORT: String(networkPort),
		},
		stdio: ['ignore', 'pipe', 'pipe'],
	});
	let log = '';
	const add = (d) => (log += `[${new Date().toISOString().slice(11, 23)}] ${String(d).replace(/\n$/, '').replace(/\n/g, '\n               ')}\n`);
	process_.stdout.on('data', add);
	process_.stderr.on('data', add);
	process_.log = () => log;
	servers.push(process_);
	return process_;
}
/** Chooses a driver in the device dialog by its search (the tiles are tested once); `words` is what a person would type, else the driver's value. */
/** After "Add device": a device with several channels asks for their labels once it runs; skipped here. */
async function skipNaming(dialog) {
	const skip = dialog.getByTestId('channel-naming-skip');
	await Promise.race([dialog.waitFor({ state: 'detached' }).catch(() => {}), skip.click({ timeout: 30000 }).catch(() => {})]);
	await dialog.waitFor({ state: 'detached' });
}

async function chooseDriver(dialog, value, words = value) {
	await dialog.getByTestId('device-search').fill(words);
	await dialog.getByTestId(`device-option-${value}`).click();
	await dialog.getByTestId('field-device').waitFor();
}

async function waitForServer() {
	for (let i = 0; ; i++) {
		try {
			await fetch(url);
			return;
		} catch {
			if (i > 150) throw new Error('server did not start');
			await new Promise((r) => setTimeout(r, 200));
		}
	}
}
const script = (code) =>
	execFileSync(python, ['-c', `import laborchestra, time\nlab = laborchestra.connect()\n${code}`], {
		env: { ...process.env, LABORCHESTRA_URL: url, LABORCHESTRA_TOKEN: PASSPHRASE },
		encoding: 'utf8',
	}).trim();
const ok = (m) => console.log('ok  ', m);

// a device package for the "Python package" kind: installed (editable) into the interpreter the e2e server uses, which is named explicitly
const packageDir = path.join(root, 'python/tests/packages/lab_test_pkg');
try {
	execFileSync(python, ['-c', 'import lab_test_pkg'], { stdio: 'ignore' });
} catch {
	try {
		execFileSync('uv', ['pip', 'install', '--quiet', '--python', python, '--editable', packageDir], { stdio: 'inherit' });
	} catch {
		execFileSync(python, ['-m', 'pip', 'install', '--quiet', '--editable', packageDir], { stdio: 'inherit' });
	}
}

let server = startServer();
let browser;
let failed = true;
let failurePage;
try {
	await waitForServer();
	browser = await chromium.launch(process.env.CI ? { channel: 'chrome' } : {});
	const page = await browser.newPage();
	failurePage = page;
	// A drag by hand, with pauses: the page changes its layout once the browser has started a drag (the dragged widget is dimmed, a stand-in goes
	// away), so the target is measured again after the start; Playwright's dragTo moves in one go and in real Chrome on Linux dropped beside it.
	const drag = async (source, target, { targetPosition } = {}) => {
		await target.scrollIntoViewIfNeeded();
		await source.scrollIntoViewIfNeeded();
		const from = await source.boundingBox();
		await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2);
		await page.mouse.down();
		await page.mouse.move(from.x + from.width / 2 - 10, from.y + from.height / 2 + 10, { steps: 4 });
		await page.waitForTimeout(400);
		const to = await target.boundingBox();
		const x = to.x + (targetPosition?.x ?? to.width / 2), y = to.y + (targetPosition?.y ?? to.height / 2);
		await page.mouse.move(x, y, { steps: 12 });
		await page.mouse.move(x + 2, y + 1, { steps: 4 }); // a drag over a place that was just reached is only reported with more movement
		await page.waitForTimeout(150);
		await page.mouse.up();
	};
	// Without motion by default (what a person who asked for less of it gets): nothing in the tests depends on the timing of an animation. The tests
	// of the animations themselves switch it on again.
	await page.emulateMedia({ reducedMotion: 'reduce' });
	// pictures of the page at some points, for looking at them (E2E_SHOTS=<folder>)
	const shot = async (name) => { if (process.env.E2E_SHOTS) await page.screenshot({ path: path.join(process.env.E2E_SHOTS, `${name}.png`) }); };
	page.setDefaultTimeout(15000);
	const pageErrors = [];
	page.on('pageerror', (e) => {
		pageErrors.push(e.message);
		console.log('  pageerror', e.message);
	});
	// the less common actions of a device row are in its menu (the dots)
const rowMenu = async (device, action) => {
	await page.getByTestId(`more-${device}`).click();
	await page.getByTestId(action).click();
};
const text = (testId) => page.getByTestId(testId).textContent();
/** The number of a reading as the widgets show it: "1.23 × 10⁻⁵" (the exponent as superscript text, so "10−5" in the text), "12 300", "−0.5". */
const readingValue = (t) => {
	const plain = t.replace(/[\u2009 ]/g, '').replace(/\u2212/g, '-').replace(/[⁰¹²³⁴⁵⁶⁷⁸⁹⁻]/g, (c) => '0123456789-'['⁰¹²³⁴⁵⁶⁷⁸⁹⁻'.indexOf(c)]);
	const m = /^(-?[\d.]+)(?:×10(-?\d+))?/.exec(plain);
	return m ? Number(m[1]) * 10 ** Number(m[2] ?? 0) : NaN;
};
	const waitText = (testId, expected) =>
		page.waitForFunction(
			([id, exp]) => document.querySelector(`[data-testid="${id}"]`)?.textContent === exp,
			[testId, expected],
		);
	// adds a widget from the panel: the panel is closed again, because its previews are real widgets with the same test ids
	const GENERIC = ['summary', 'device_card', 'ws:status_tile', 'pkg:lab-test-pkg/packaged_tile'];
	// closing takes a moment (the panel fades away), and its previews have the test ids of the widgets themselves: wait until it is gone
	const closePicker = async () => {
		await page.getByLabel('Close panel').click();
		await page.getByTestId('picker').waitFor({ state: 'detached' });
	};
	const openPicker = async () => {
		// (the button knows: a panel that has just been closed is still in the page for a moment, while it fades away)
		if ((await page.getByTestId('add-widget').getAttribute('aria-expanded')) !== 'true') await page.getByTestId('add-widget').click();
		await page.waitForFunction(() => document.querySelector('[data-testid=picker]')?.closest('[data-reveal]')?.dataset.reveal === 'settled'); // it has stopped moving
	};
	// the groups of the panel (a device, "server", "presets") are closed until they are opened
	const openGroup = async (id) => {
		await openPicker();
		const group = page.getByTestId(`group-${id}`);
		if ((await group.getAttribute('aria-expanded')) !== 'true') await group.click();
	};
	const addWidget = async (type, device, channel) => {
		await openPicker();
		if (GENERIC.includes(type)) {
			await page.getByTestId(`add-${type}`).click();
			await page.getByTestId('pick-device').selectOption(device);
			await page.getByTestId('pick-add').click();
		} else {
			if (device !== undefined) await openGroup(device);
			await page.getByTestId(['add', type, device, channel].filter((x) => x !== undefined).join('-')).click();
		}
		await closePicker();
	};
	const run = async (action, values) => {
		const form = page.getByTestId(`action-pressure-${action}`);
		for (const [name, value] of Object.entries(values)) await form.getByLabel(name).fill(String(value));
		await form.getByRole('button', { name: 'Run' }).click();
	};

	await page.goto(`${url}/#token=wrong`);
	await page.getByRole('alert').waitFor();
	assert.match(await page.getByRole('alert').textContent(), /not accepted/);
	ok('wrong token shows the login form');

	// the tray app opens the dashboard with a one-time code instead of the passphrase
	const { code } = await (await fetch(`${url}/api/login-code`, { method: 'POST', headers: { Authorization: `Bearer ${PASSPHRASE}` } })).json();
	const fresh = await (await browser.newContext()).newPage();
	await fresh.goto(`${url}/#login=${code}`);
	await fresh.waitForFunction(() => document.querySelector('[data-testid="connection"]')?.textContent === 'connected');
	assert.ok(!fresh.url().includes('login'), 'the code is removed from the address');
	await fresh.context().close();
	const used = await (await browser.newContext()).newPage();
	await used.goto(`${url}/#login=${code}`); // once only: now the page asks for the passphrase
	await used.getByRole('button', { name: /sign in|log in|connect/i }).waitFor();
	await used.context().close();
	ok('a one-time login link signs in once');

	// the dashboard can be installed as an app: the browser itself checks the manifest and its icons
	const devtools = await page.context().newCDPSession(page);
	await page.goto(`${url}/#token=wrong`);
	const manifest = await devtools.send('Page.getAppManifest');
	assert.ok(manifest.url.endsWith('/manifest.webmanifest'), manifest.url);
	assert.deepEqual(manifest.errors, []);
	assert.equal(JSON.parse(manifest.data).name, 'LabOrchestra');
	const { installabilityErrors } = await devtools.send('Page.getInstallabilityErrors');
	assert.deepEqual(installabilityErrors.map((e) => e.errorId).filter((id) => id !== 'in-incognito'), []); // a test browser's window is like a private one
	const served = await fetch(`${url}/manifest.webmanifest`);
	assert.match(served.headers.get('content-type'), /manifest\+json/);
	for (const icon of [...JSON.parse(manifest.data).icons.map((i) => i.src), '/apple-touch-icon.png']) assert.equal((await fetch(url + icon)).headers.get('content-type'), 'image/png', icon);
	ok('the dashboard can be installed as an app');

	await page.goto(`${url}/#token=${PASSPHRASE}`);
	await waitText('status-pressure', 'ready');
	assert.equal(await text('connection'), 'connected');
	assert.equal(await text('state-pressure-channels.0.pressure'), '0.037');
	assert.ok(!page.url().includes('token'), 'token is removed from the address');
	ok('device card with status and state; token removed from the address');
	assert.equal(await text('unit-pressure-channels.0.pressure'), 'mbar'); // the unit comes from the profile
	assert.equal(await text('profile-pressure-pressure_sensor'), 'pressure_sensor');
	ok('units and profiles from the schema are shown');

	await run('set_pressure', { channel: 0, pressure: 0.0123 });
	await waitText('result-pressure-set_pressure', 'done');
	await waitText('state-pressure-channels.0.pressure', '0.0123');
	ok('action from the browser changes the state');

	await run('set_pressure', { channel: 0, pressure: -1 }); // refused by the driver
	await page.waitForFunction(() => document.querySelector('[data-testid="result-pressure-set_pressure"]')?.textContent !== 'done');
	assert.match(await text('result-pressure-set_pressure'), /ValueError: A pressure is not negative: -1/);
	ok('error with its type reaches the browser');

	await page.getByTestId('device-pressure').getByText('Log', { exact: true }).click();
	const logs = page.getByTestId('logs-device:pressure');
	await logs.getByText('Demo gauge ready').waitFor();
	await logs.getByText(/Action set_pressure refused: A pressure is not negative/).waitFor();
	ok('log of the device is shown, live');

	assert.equal(script("print(lab.pressure.state['channels'][0]['pressure'])"), '0.0123');
	script('lab.pressure.fore_vacuum.set_pressure(0.0456)');
	await waitText('state-pressure-channels.0.pressure', '0.0456');
	ok('script and browser see the same state, both directions');

	// branding
	assert.equal(await page.locator('link[rel=icon]').getAttribute('href'), '/favicon.svg');
	assert.equal((await fetch(`${url}/favicon.svg`)).status, 200);
	assert.equal(await page.getByAltText('LabOrchestra').count(), 2); // the light and the dark logo; CSS shows one
	ok('logo and favicon');

	// an error in the page reaches the server's log
	const readLogs = () => {
		const folder = path.join(dir, 'data', 'logs');
		return fs.existsSync(folder) ? fs.readdirSync(folder, { recursive: true }).map((f) => { try { return fs.readFileSync(path.join(folder, String(f)), 'utf8'); } catch { return ''; } }).join('\n') : '';
	};
	const waitUntil = async (condition, what, seconds = 15) => {
		for (let i = 0; i < seconds * 10; i++) { if (condition()) return; await page.waitForTimeout(100); }
		throw new Error(`Timed out waiting for ${what}`);
	};
	await page.evaluate(() => setTimeout(() => { throw new Error('boom from the e2e test'); }, 0));
	await waitUntil(() => readLogs().includes('boom from the e2e test'), 'the page error in the server log');
	ok('errors of the page are reported to the server');

	// device management
	const devicesFile = () => JSON.parse(fs.readFileSync(path.join(dir, 'workspace/devices.json'), 'utf8')).devices;
	await page.getByTestId('nav-devices').click();
	await page.getByTestId('row-pressure').waitFor();
	assert.match(page.url(), /\/devices$/);
	await page.getByTestId('add-device').click();
	const dialog = page.getByTestId('device-dialog');
	// first the instrument: the search has the focus, the id is asked for once a driver is chosen
	await dialog.getByTestId('device-search').waitFor();
	assert.equal(await page.evaluate(() => document.activeElement?.dataset.testid), 'device-search', 'the focus is in the first field');
	assert.equal(await dialog.getByTestId('field-id').count(), 0);
	// a driver is chosen in two steps: the kind of instrument (a tile), then the driver
	const pickerHeight = async () => (await dialog.getByTestId('device-picker').boundingBox()).height;
	await dialog.getByTestId('device-category-motion').waitFor(); // the drivers come from the server
	const gridHeight = await pickerHeight();
	await dialog.getByTestId('device-category-motion').click();
	await dialog.getByTestId('device-option-driver:thorlabs_elliptec').waitFor();
	assert.equal(await pickerHeight(), gridHeight, 'the list of a kind takes the height of the tiles, so the dialog does not jump');
	await dialog.getByTestId('device-back').click();
	await dialog.getByTestId('device-category-workspace').click();
	await dialog.getByTestId('device-option-file:devices/demo_pressure.py').click();
	assert.equal(await dialog.getByTestId('field-device').getAttribute('data-value'), 'file:devices/demo_pressure.py');
	await dialog.getByTestId('option-noise').waitFor(); // the form comes from the options of the file
	// an id is suggested from the file and selected, so that typing replaces it
	assert.equal(await dialog.getByTestId('field-id').inputValue(), 'demo_pressure');
	assert.equal(await page.evaluate(() => document.activeElement?.dataset.testid), 'field-id');
	// "Change…" and the same driver again: its options are still there
	await dialog.getByTestId('device-change').click();
	await chooseDriver(dialog, 'file:devices/demo_pressure.py', 'demo_pressure');
	await dialog.getByTestId('option-noise').waitFor();
	await dialog.getByTestId('field-id').fill('second_gauge');
	// the Python of a Python device is under "Advanced" (closed), not in the way
	assert.equal(await dialog.locator('#device-python').isVisible(), false);
	await dialog.getByTestId('advanced').locator('summary').click();
	await dialog.locator('#device-python').waitFor();
	await dialog.locator('#opt-noise').fill('0');
	await dialog.getByTestId('save-device').click();
	// once it runs, the dialog asks for the labels of its channels, with what each one reads
	const label0 = dialog.getByTestId('channel-label-input-channels-0');
	await label0.waitFor();
	assert.equal(await label0.getAttribute('placeholder'), 'Fore vacuum'); // the driver's own label
	await label0.fill('Chamber');
	await dialog.getByTestId('channel-label-problem').waitFor(); // its name would be chamber, like the other channel's
	await label0.fill('Turbo side');
	await dialog.getByText('lab.second_gauge.turbo_side').waitFor();
	await dialog.getByTestId('channel-naming-save').click();
	await dialog.waitFor({ state: 'detached' });
	await waitText('row-status-second_gauge', 'ready');
	assert.deepEqual(devicesFile().second_gauge, { file: 'devices/demo_pressure.py', config: { noise: 0, channel_names: ['Turbo side', 'Chamber'] } });
	ok('device added through the dialog: starts, its channels are labelled once it runs, and devices.json has it');

	await page.getByTestId('add-device').click();
	await chooseDriver(dialog, 'file:devices/demo_pressure.py');
	await dialog.getByTestId('option-noise').waitFor();
	await dialog.getByTestId('field-id').fill('second_gauge');
	await dialog.getByTestId('save-device').click();
	await dialog.getByTestId('dialog-error').waitFor();
	assert.match(await dialog.getByTestId('dialog-error').textContent(), /already a device/);
	await dialog.getByTestId('field-id').fill('Bad-Id');
	await dialog.getByTestId('save-device').click();
	// said under the id, with the cursor put there (in a long dialog an error at its end was out of sight)
	await dialog.getByText(/must be snake_case/).waitFor();
	assert.equal(await page.evaluate(() => document.activeElement?.dataset.testid), 'field-id');
	await dialog.getByRole('button', { name: 'Cancel' }).click();
	await dialog.waitFor({ state: 'detached' });
	ok('mistakes are explained in the dialog');

	// stop and start by hand: a stopped device stays stopped (also after a restart is asked for: it is disabled), until it is started
	await page.getByTestId('stop-second_gauge').click();
	await page.waitForFunction(() => document.querySelector('[data-testid="row-status-second_gauge"]')?.textContent?.includes('stopped'));
	assert.equal(await page.getByTestId('restart-second_gauge').isDisabled(), true);
	await page.getByTestId('start-second_gauge').click();
	await page.waitForFunction(() => document.querySelector('[data-testid="row-status-second_gauge"]')?.textContent?.includes('ready'));
	await page.getByTestId('stop-second_gauge').waitFor();
	ok('a device can be stopped and started again by hand');

	await rowMenu('second_gauge', 'edit-second_gauge');
	await dialog.locator('#opt-noise').waitFor();
	assert.equal(await dialog.locator('#opt-noise').inputValue(), '0'); // shows what devices.json has
	await dialog.locator('#opt-noise').fill('0.25');
	await dialog.getByLabel('Description (optional)').fill('second one');
	await dialog.getByTestId('tab-channels').click(); // the channels have a tab of their own
	await dialog.getByTestId('channel-label-input-channels-0').fill('Fore vacuum'); // a new label changes the name in scripts: said before it is saved
	await dialog.getByTestId('channel-label-renamed').getByText('lab.second_gauge.turbo_side becomes lab.second_gauge.fore_vacuum').waitFor();
	await dialog.getByTestId('save-device').click();
	await dialog.waitFor({ state: 'detached' });
	assert.deepEqual(devicesFile().second_gauge, { file: 'devices/demo_pressure.py', config: { noise: 0.25, channel_names: ['Fore vacuum', 'Chamber'] }, description: 'second one' });
	await waitText('row-status-second_gauge', 'ready');
	ok('device changed through the dialog');

	// Duplicate: the dialog is filled in from the original under a free id, and adds the copy only when saved
	await rowMenu('second_gauge', 'duplicate-second_gauge');
	await dialog.locator('#opt-noise').waitFor();
	assert.equal(await dialog.getByTestId('field-id').inputValue(), 'second_gauge_2');
	assert.equal(await dialog.locator('#opt-noise').inputValue(), '0.25');
	assert.ok(!('second_gauge_2' in devicesFile()), 'nothing is added before Add');
	await dialog.getByTestId('field-id').fill('third_gauge');
	await dialog.getByTestId('save-device').click();
	await dialog.waitFor({ state: 'detached' });
	assert.deepEqual(devicesFile().third_gauge, devicesFile().second_gauge);
	await waitText('row-status-third_gauge', 'ready');
	page.once('dialog', (d) => d.accept());
	await rowMenu('third_gauge', 'remove-third_gauge');
	await page.getByTestId('row-third_gauge').waitFor({ state: 'detached' });
	ok('a device is duplicated through the dialog, under a free id');

	await page.getByTestId('nav-settings').click();
	await page.getByTestId('settings-tab-python').click();
	await page.getByLabel('Secret name').fill('demo_key');
	await page.getByLabel('Secret value').fill('hunter2');
	await page.getByRole('button', { name: 'Save secret' }).click();
	await page.getByTestId('secret-demo_key').waitFor();
	assert.ok(!(await page.content()).includes('hunter2'), 'the value of a secret is never shown');
	await page.getByTestId('secret-demo_key').getByRole('button', { name: 'Delete' }).click();
	await page.getByTestId('secret-demo_key').waitFor({ state: 'detached' });
	ok('secrets: set (value not shown) and deleted');
	await page.getByTestId('nav-devices').click();

	page.once('dialog', (d) => d.accept());
	await rowMenu('second_gauge', 'remove-second_gauge');
	await page.getByTestId('row-second_gauge').waitFor({ state: 'detached' });
	assert.ok(!('second_gauge' in devicesFile()) && 'pressure' in devicesFile());
	ok('device removed');

	// a device that runs in an editor ("laborchestra dev", which a debugger starts): the page says so, and ending it brings the server's worker back
	const editor = spawn(python, ['-m', 'laborchestra.dev', '--id', 'pressure', '--url', url, '--token', PASSPHRASE], { stdio: 'ignore' });
	const editorEnded = new Promise((resolve) => editor.once('exit', resolve));
	await page.getByTestId('row-in-editor-pressure').waitFor({ timeout: 60_000 });
	await waitText('row-status-pressure', 'ready');
	script("lab._run(lab._async._hub.invoke('end_editor_session', 'pressure'))"); // "Stop editing"
	await editorEnded;
	await page.getByTestId('row-in-editor-pressure').waitFor({ state: 'detached' });
	await waitText('row-status-pressure', 'ready');
	ok('a device that runs in an editor is marked, and the server takes it back when that ends');

	// "New device": a file from a template, registered, running simulated
	await page.getByTestId('new-device').click();
	await page.getByTestId('template-frequency_generator').check();
	await page.getByTestId('new-device-name').fill('Bad Name');
	await page.getByTestId('create-device').click();
	assert.match(await text('dialog-error'), /snake_case/);
	await page.getByTestId('new-device-name').fill('gen_one');
	await page.getByTestId('new-device-connection').selectOption('tcp');
	await page.getByTestId('create-device').click();
	await page.getByTestId('new-device-done').waitFor();
	assert.match(await text('new-device-path'), /gen_one\.py$/);
	const made = path.join(dir, 'workspace/devices/gen_one.py');
	assert.ok(fs.existsSync(made) && fs.readFileSync(made, 'utf8').includes('class GenOne(Device)') && fs.readFileSync(made, 'utf8').includes('tcp_port'));
	assert.equal(devicesFile().gen_one.file, 'devices/gen_one.py');
	await page.getByTestId('new-device-done').getByTestId('open-editor-devices/gen_one.py').click();
	for (let i = 0; i < 50 && !(fs.existsSync(editorLog) && fs.readFileSync(editorLog, 'utf8').includes('gen_one.py')); i++) await new Promise((r) => setTimeout(r, 100));
	assert.ok(fs.readFileSync(editorLog, 'utf8').includes('gen_one.py'), 'the editor was asked to open the new file');
	ok('"Open in editor" starts the configured editor with the new file');
	await page.getByRole('button', { name: 'Done' }).click();
	await waitText('row-status-gen_one', 'ready');
	ok('new device from a template: file written, registered, running simulated');
	page.once('dialog', (d) => d.accept());
	await rowMenu('gen_one', 'remove-gen_one');
	await page.getByTestId('row-gen_one').waitFor({ state: 'detached' });

	// "New plugin": a C# project in plugin_src, with what to do next; the Plugins section lists what is built
	await page.getByTestId('new-plugin').click();
	await page.getByTestId('new-plugin-name').fill('bad name');
	await page.getByTestId('create-plugin').click();
	assert.match(await text('dialog-error'), /like a C# class/);
	await page.getByTestId('new-plugin-name').fill('BrowserProbe');
	await page.getByTestId('create-plugin').click();
	await page.getByTestId('new-plugin-done').waitFor();
	assert.match(await text('new-plugin-command'), /BrowserProbe.*dotnet build/);
	assert.ok(fs.existsSync(path.join(dir, 'workspace/plugin_src/BrowserProbe/BrowserProbe.csproj')) && fs.existsSync(path.join(dir, 'workspace/plugin_src/BrowserProbe/BrowserProbeDevice.cs')));
	await page.getByTestId('new-plugin-done').getByTestId('open-editor-plugin_src/BrowserProbe/BrowserProbeDevice.cs').click();
	for (let i = 0; i < 50 && !(fs.existsSync(editorLog) && fs.readFileSync(editorLog, 'utf8').includes('BrowserProbeDevice.cs')); i++) await new Promise((r) => setTimeout(r, 100));
	assert.ok(fs.readFileSync(editorLog, 'utf8').includes('BrowserProbeDevice.cs'), 'the editor was asked to open the plugin source');
	await page.getByTestId('new-plugin-dialog').getByRole('button', { name: 'Done' }).click();
	await page.getByTestId('plugins').waitFor();
	ok('new C# plugin from the Devices page: project written, next steps shown, source opens in the editor');

	// a device that runs on another machine: added without a file, a token for its worker
	await page.getByTestId('add-device').click();
	const remoteDialog = page.getByTestId('device-dialog');
	await remoteDialog.getByTestId('kind-remote').click();
	await remoteDialog.getByTestId('field-id').fill('far_gauge');
	await remoteDialog.getByTestId('save-device').click();
	await remoteDialog.waitFor({ state: 'detached' });
	assert.equal(devicesFile().far_gauge.remote, true);
	await waitText('row-status-far_gauge', 'waiting');
	await page.getByTestId('nav-settings').click(); // the tokens are made in the settings (tab Access)
	await page.getByTestId('settings-tab-access').click();
	await page.getByTestId('token-label').fill('lab PC 2');
	await page.getByTestId('token-create').click();
	const command = await text('token-command');
	assert.match(command, /--id far_gauge .*--token lo_/);
	assert.ok(command.includes(`--url ${networkUrl} `), command); // the address that works from the other machine, not the local one
	assert.ok((await text('token-trust')).includes(`laborchestra trust --url ${networkUrl} --fingerprint `));
	assert.ok(!fs.readFileSync(path.join(dir, 'data', 'tokens.json'), 'utf8').includes(command.split('--token ')[1].trim())); // only a hash is kept
	const tokenRow = page.locator('[data-testid^="token-"]', { hasText: 'lab PC 2' }).first();
	await tokenRow.waitFor();
	page.once('dialog', (d) => d.accept());
	await tokenRow.getByRole('button', { name: 'Revoke' }).click();
	await tokenRow.waitFor({ state: 'detached' });
	ok('remote worker: device without file, token shown once (hashed on disk), revoked');
	await page.getByTestId('nav-devices').click();
	page.once('dialog', (d) => d.accept());
	await rowMenu('far_gauge', 'remove-far_gauge');
	await page.getByTestId('row-far_gauge').waitFor({ state: 'detached' });

	await page.getByTestId('nav-settings').click();
	await page.getByTestId('settings-tab-python').click();
	await page.getByTestId('environments').waitFor();
	assert.ok(await page.getByTestId('env-cleanup').isVisible());
	await page.getByTestId('nav-devices').click();
	ok('environments are listed with their clean-up');

	// the simulated oscilloscope: a C# driver, added through the dialog, shown with its own widget
	await page.getByTestId('add-device').click();
	await chooseDriver(dialog, 'driver:simulated_oscilloscope', 'simulated oscilloscope'); // Python files and drivers are found by one search
	await dialog.getByTestId('field-id').fill('scope');
	await dialog.getByTestId('option-noise').waitFor(); // the options of the driver
	await dialog.getByTestId('save-device').click();
	await skipNaming(dialog);
	assert.deepEqual(devicesFile().scope, { driver: 'simulated_oscilloscope' });
	// an option that is picked from a list the driver finds (the connected units): a drop-down, refreshed on request, the choice goes into devices.json
	await page.getByTestId('add-device').click();
	await chooseDriver(dialog, 'driver:demo_counter');
	await dialog.getByTestId('choice-unit').locator('option', { hasText: 'Demo unit 2' }).waitFor({ state: 'attached' });
	assert.equal(await dialog.getByTestId('choice-unit').inputValue(), ''); // empty: the driver's default
	await dialog.getByTestId('choice-refresh-unit').click();
	await dialog.getByTestId('choice-unit').locator('option', { hasText: 'Demo unit 1' }).waitFor({ state: 'attached' });
	await dialog.getByTestId('choice-unit').selectOption('demo-2');
	await dialog.getByTestId('field-id').fill('picked_unit');
	await dialog.getByTestId('save-device').click();
	await skipNaming(dialog);
	assert.deepEqual(devicesFile().picked_unit, { driver: 'demo_counter', config: { unit: 'demo-2' } });
	await page.getByTestId('row-picked_unit').waitFor();
	page.once('dialog', (d) => d.accept());
	await rowMenu('picked_unit', 'remove-picked_unit');
	await page.getByTestId('row-picked_unit').waitFor({ state: 'detached' });
	ok('device dialog: an option picked from the units the driver finds');
	// the serial port of a serial driver: a list of the ports of this computer, or a text field to type one when there is none
	await page.getByTestId('add-device').click();
	await chooseDriver(dialog, 'driver:thorlabs_elliptec', 'elliptec');
	await dialog.getByTestId('choice-port').waitFor();
	assert.ok(['select', 'input'].includes(await dialog.getByTestId('choice-port').evaluate((el) => el.tagName.toLowerCase())));
	await dialog.getByTestId('choice-refresh-port').waitFor();
	await dialog.getByRole('button', { name: 'Cancel' }).click();
	await dialog.waitFor({ state: 'detached' });
	ok('device dialog: the serial port is picked from the ports of the computer');
	await page.getByTestId('nav-dashboard').click();
	const canvas = page.getByTestId('osc-canvas');
	await canvas.waitFor();
	const frameCount = async () => Number(await page.getByTestId('osc-frames').textContent());
	await page.waitForFunction(() => Number(document.querySelector('[data-testid="osc-frames"]')?.textContent) >= 5);
	assert.equal(await canvas.getAttribute('data-mode'), 'fft');
	assert.equal(await canvas.getAttribute('data-channels'), '0,1');
	const blue = () => canvas.evaluate((el) => {
		// the traces are on the WebGL canvas below the axes: both pictures together
		const both = document.createElement('canvas');
		both.width = el.width;
		both.height = el.height;
		const context = both.getContext('2d');
		const glCanvas = document.querySelector('[data-testid="osc-gl"]');
		if (glCanvas.width) context.drawImage(glCanvas, 0, 0);
		context.drawImage(el, 0, 0);
		const d = context.getImageData(0, 0, both.width, both.height).data;
		let n = 0;
		for (let i = 0; i < d.length; i += 4) if (d[i + 2] > 150 && d[i] < 100) n++; // the colour of channel 1
		return n;
	});
	assert.ok((await blue()) > 200, 'the trace of channel 1 is drawn');
	const before = await frameCount();
	await page.waitForTimeout(2500); // more than the frames that may be on their way unacknowledged: they keep coming
	const arrived = (await frameCount()) - before;
	assert.ok(arrived >= 8, `frames keep arriving (${arrived} in 2.5 s; a stalled stream would deliver a handful at most)`); // a slow CI runner draws slower than a laptop
	ok('oscilloscope: added through the dialog, spectrum is drawn and keeps updating');
	// the level meter of a channel that is on shows how much of its range the signal uses (the simulated signal is well inside it)
	await page.waitForFunction(() => parseFloat(document.querySelector('[data-testid="osc-meter-0"] .lo-meter')?.style.width ?? '0') > 0);
	assert.match(await page.getByTestId('osc-meter-0').getAttribute('title'), /^Peak \d+ % of the range/);
	// the simulated tone is 316 mV peak (0 dBm into 50 ohm), the range of channel 1 is 1 V: the bar is about a third long, linear
	const meter = await page.evaluate(() => {
		const track = document.querySelector('[data-testid="osc-meter-0"]');
		return { share: track.querySelector('.lo-meter').getBoundingClientRect().width / track.getBoundingClientRect().width, title: track.getAttribute('title') };
	});
	assert.ok(meter.share > 0.28 && meter.share < 0.36, `the meter shows the peak against the range: ${JSON.stringify(meter)}`);
	ok('level meter: the peak of a channel against its range');

	await page.getByTestId('osc-mode-time').click();
	await page.waitForFunction(() => document.querySelector('[data-testid="osc-canvas"]')?.dataset.mode === 'time');
	await page.getByTestId('osc-mode-fft').click();
	await page.waitForFunction(() => document.querySelector('[data-testid="osc-canvas"]')?.dataset.mode === 'fft');
	await page.getByTestId('osc-mode-fft').click(); // FFT once more: the averaging starts anew (no error, the spectrum stays)
	await page.getByTestId('osc-settings').click(); // the FFT settings: sliders for the steps
	await page.getByTestId('osc-fft-length').fill('1'); // 1024 (512, 1024, ...)
	await page.waitForFunction(() => document.querySelector('[data-testid="osc-canvas"]')?.dataset.fftLength === '1024');
	await page.getByTestId('osc-fft-length').fill('4'); // 8192
	await page.keyboard.press('Escape');
	await page.getByTestId('osc-fft-settings').waitFor({ state: 'detached' });
	await page.getByTestId('osc-channel-2').click();
	await page.waitForFunction(() => document.querySelector('[data-testid="osc-canvas"]')?.dataset.channels === '0,1,2');
	await page.getByTestId('osc-channel-2').click();
	await page.waitForFunction(() => document.querySelector('[data-testid="osc-canvas"]')?.dataset.channels === '0,1');
	await page.getByRole('button', { name: 'Settings of channel 1' }).click(); // the panel beside the channel's button
	await page.getByTestId('osc-range-0').fill('5'); // ± 2 V (50 mV, 100 mV, 200 mV, 500 mV, 1 V, 2 V, ...)
	await page.getByTestId('osc-coupling-0-dc').click();
	await page.getByRole('button', { name: 'Settings of channel 2' }).click(); // the panel moves to the next channel (the range of channel 1 is sent on the way)
	await page.getByTestId('osc-channel-settings-1').waitFor();
	assert.equal(await page.getByTestId('osc-channel-settings-0').count(), 0);
	await page.keyboard.press('Escape'); // closed before the slider has sent: sent on closing
	await page.getByTestId('osc-channel-settings-1').waitFor({ state: 'detached' });
	for (let i = 0; i < 50 && script("print(lab.scope.state['channels'][0]['coupling'])") !== 'DC'; i++) await new Promise((r) => setTimeout(r, 100));
	assert.equal(script("print(lab.scope.state['channels'][0]['coupling'])"), 'DC');
	await page.getByTestId('osc-settings').click();
	await page.getByTestId('osc-fft-settings').getByLabel('Window function').selectOption('hann');
	for (let i = 0; i < 50 && script("print(lab.scope.state['channels'][0]['range'], lab.scope.state['fft_window_function'])") !== '2000 hann'; i++) await new Promise((r) => setTimeout(r, 100));
	assert.equal(script("print(lab.scope.state['channels'][0]['range'], lab.scope.state['fft_window_function'])"), '2000 hann');
	ok('channel range (under the arrow) and FFT settings (the arrow next to FFT)');
	ok('oscilloscope controls: time trace / FFT, FFT length, channels');

	await page.waitForFunction(() => document.querySelector('[data-testid="osc-canvas"]')?.dataset.fftLength === '8192');
	const full = await page.getByTestId('osc-range').textContent();
	await canvas.hover();
	await page.mouse.wheel(0, -400);
	await page.waitForFunction((r) => document.querySelector('[data-testid="osc-range"]')?.textContent !== r, full);
	const zoomed = await page.getByTestId('osc-range').textContent();
	const length = Number(await canvas.getAttribute('data-length'));
	assert.ok(zoomed !== full && length > 0);
	await canvas.dblclick();
	await page.waitForFunction((r) => document.querySelector('[data-testid="osc-range"]')?.textContent === r, full);
	ok(`zoom asks the server for the range (${zoomed}) and double click goes back (${full})`);

	// the wheel over a vertical axis zooms that axis (not the time axis), a double click on it goes back
	const plotBox = await canvas.boundingBox();
	await page.mouse.move(plotBox.x + 30, plotBox.y + plotBox.height / 2);
	await page.mouse.wheel(0, -300);
	await page.waitForFunction(() => document.querySelector('[data-testid="osc-canvas"]')?.dataset.yZoomed !== '' && document.querySelector('[data-testid="osc-canvas"]')?.dataset.yZoomed !== undefined);
	assert.equal(await page.getByTestId('osc-range').textContent(), full, 'the other axis is untouched');
	await page.mouse.dblclick(plotBox.x + 30, plotBox.y + plotBox.height / 2);
	await page.waitForFunction(() => document.querySelector('[data-testid="osc-canvas"]')?.dataset.yZoomed === '');
	ok('the wheel over the vertical axis zooms it, a double click on the axis resets it');

	// dragging moves the traces up and down, without a limit (as in the old version); on one axis it moves just that axis
	const yZoomed = () => page.evaluate(() => document.querySelector('[data-testid="osc-canvas"]').dataset.yZoomed);
	let scopeBox = await canvas.boundingBox(); // measured again: the page may have moved since plotBox
	const centre = () => ({ x: scopeBox.x + scopeBox.width / 2, y: scopeBox.y + scopeBox.height / 2 });
	let { x: centreX, y: centreY } = centre();
	await page.mouse.move(centreX, centreY);
	await page.mouse.down();
	await page.mouse.move(centreX, centreY + 120, { steps: 6 });
	await page.mouse.up();
	await page.waitForFunction(() => document.querySelector('[data-testid="osc-canvas"]').dataset.yZoomed !== '');
	assert.ok((await yZoomed()).length > 0, 'a drag in the plot moves the vertical axes (the spectrum has one)');
	assert.equal(await page.getByTestId('osc-range').textContent(), full, 'and does not touch the time axis when that is not zoomed');
	await page.mouse.move(centreX, centreY);
	await page.mouse.down();
	await page.mouse.move(centreX, centreY - 900, { steps: 6 }); // far beyond the range: it is not stopped
	await page.mouse.up();
	await page.getByRole('button', { name: 'Reset zoom' }).click();
	await page.waitForFunction(() => document.querySelector('[data-testid="osc-canvas"]').dataset.yZoomed === '');
	await page.mouse.move(scopeBox.x + 30, centreY);
	await page.mouse.down();
	await page.mouse.move(scopeBox.x + 30, centreY + 80, { steps: 4 });
	await page.mouse.up();
	await page.waitForFunction(() => document.querySelector('[data-testid="osc-canvas"]').dataset.yZoomed !== '');
	assert.equal((await yZoomed()), 'fft', 'a drag on the axis moves that axis');
	await page.mouse.dblclick(centreX, centreY);
	await page.waitForFunction(() => document.querySelector('[data-testid="osc-canvas"]').dataset.yZoomed === '');
	// a double click on the frequency axis (along the bottom) resets only the horizontal zoom, not the vertical one
	await page.mouse.move(centreX, centreY);
	await page.mouse.down();
	await page.mouse.move(centreX, centreY + 60, { steps: 4 });
	await page.mouse.up();
	await page.waitForFunction(() => document.querySelector('[data-testid="osc-canvas"]').dataset.yZoomed !== '');
	scopeBox = await canvas.boundingBox();
	await page.mouse.dblclick(centreX, scopeBox.y + scopeBox.height - 8);
	await page.waitForTimeout(300);
	assert.ok((await yZoomed()).length > 0, 'a double click on the frequency axis leaves the vertical zoom alone');
	await page.mouse.dblclick(centreX, centreY);
	await page.waitForFunction(() => document.querySelector('[data-testid="osc-canvas"]').dataset.yZoomed === '');
	ok('dragging the plot or an axis moves the traces up and down, a double click puts them back (on the frequency axis: only the horizontal zoom)');

	await page.getByTestId('osc-run').click();
	await page.getByRole('button', { name: 'Start' }).waitFor();
	await page.waitForTimeout(700);
	const framesWhenStopped = await frameCount();
	await page.waitForTimeout(1000);
	assert.ok((await frameCount()) - framesWhenStopped <= 1, 'no frames while stopped');
	// stopped: a new size must repaint the last frame at the new resolution, not stretch the old bitmap
	const size = await page.viewportSize();
	const sharp = () => canvas.evaluate((el) => {
		const ratio = window.devicePixelRatio || 1;
		return el.width === Math.round(el.clientWidth * ratio) && el.height === Math.round(el.clientHeight * ratio);
	});
	await page.setViewportSize({ width: size.width - 260, height: size.height - 120 });
	await page.waitForFunction(() => {
		const el = document.querySelector('[data-testid="osc-canvas"]');
		const ratio = window.devicePixelRatio || 1;
		return el.width === Math.round(el.clientWidth * ratio) && el.height === Math.round(el.clientHeight * ratio);
	});
	assert.ok(await sharp() && (await blue()) > 100, 'resized while stopped: the trace is drawn again at the new size');
	await page.setViewportSize(size);
	await page.waitForFunction(() => {
		const el = document.querySelector('[data-testid="osc-canvas"]');
		return el.width === Math.round(el.clientWidth * (window.devicePixelRatio || 1));
	});
	ok('stopped: resizing repaints the last frame');
	await page.getByTestId('osc-run').click();
	await page.getByRole('button', { name: 'Stop' }).waitFor();
	await page.waitForFunction((n) => Number(document.querySelector('[data-testid="osc-frames"]')?.textContent) > n + 10, framesWhenStopped);
	ok('stop and start');

	await page.getByTestId('device-pressure').waitFor();

	const pid = Number(await text('state-pressure-process_id'));
	process.kill(pid, 'SIGKILL');
	await page.waitForFunction(() => document.querySelector('[data-testid="status-pressure"]')?.textContent !== 'ready');
	await waitText('status-pressure', 'ready');
	assert.notEqual(Number(await text('state-pressure-process_id')), pid);
	ok('killed worker: status leaves "ready" and returns with a new process');

	const stopped = new Promise((resolve) => server.once('exit', resolve));
	server.kill('SIGTERM');
	await page.waitForFunction(() => document.querySelector('[data-testid="connection"]')?.textContent === 'reconnecting');
	await stopped; // the new server needs the port
	server = startServer();
	page.setDefaultTimeout(60000); // a slow machine needs time to start a server
	await waitText('connection', 'connected');
	await waitText('status-pressure', 'ready');
	assert.equal(await text('state-pressure-channels.0.pressure'), '0.037'); // fresh state from the new server
	const afterRestart = await frameCount();
	await page.waitForFunction((n) => Number(document.querySelector('[data-testid="osc-frames"]')?.textContent) > n + 20, afterRestart);
	ok('oscilloscope: the stream is subscribed again after the server restarted');
	ok('server restart: the page reconnects and shows the new state');

	// the Devices page while the server restarts: it reconnects, loads again, and shows no error
	await page.getByTestId('nav-devices').click();
	await page.getByTestId('row-pressure').waitFor();
	const stoppedAgain = new Promise((resolve) => server.once('exit', resolve));
	server.kill('SIGTERM');
	await page.waitForFunction(() => document.querySelector('[data-testid="connection"]')?.textContent === 'reconnecting');
	await page.getByRole('button', { name: 'Remove pressure' }).click({ trial: true }).catch(() => undefined); // asking things now must not break the page
	await stoppedAgain;
	server = startServer();
	await waitText('connection', 'connected');
	await waitText('row-status-pressure', 'ready');
	await page.waitForTimeout(500);
	assert.equal(await page.getByRole('alert').count(), 0, 'the Devices page shows no error after the server came back');
	ok('devices page: survives a server restart without an error');
	await page.getByTestId('nav-dashboard').click();

	// views: the first view is made from the devices, then edited
	const viewFile = path.join(dir, 'workspace/views/dashboard.json');
	// version 2 has areas in the tree; `strip` is all their widgets in reading order (not written back), `panes` the main widgets
	const flatten = (v) => {
		const strip = [], panes = [];
		const walk = (n) => { if (!n) return; if (n.kind === 'area') strip.push(...n.widgets); else if (n.kind === 'main') panes.push(n.widget); else n.children.forEach(walk); };
		walk(v.root);
		Object.defineProperty(v, 'strip', { value: strip, enumerable: false });
		Object.defineProperty(v, 'panes', { value: panes, enumerable: false });
		return v;
	};
	const firstArea = (v) => { let found; const walk = (n) => { if (!n || found) return; if (n.kind === 'area') found = n; else if (n.kind === 'split') n.children.forEach(walk); }; walk(v.root); return found; };
	// what the user drags (sizes, a fixed area) is not in the view file but in the data folder, by node id
	const withSizes = (view, id) => {
		let geometry = {};
		try { geometry = JSON.parse(fs.readFileSync(path.join(dir, 'data', 'view-sizes', `${id}.json`), 'utf8')); } catch { /* none yet */ }
		const walk = (n) => { if (!n) return; if (geometry[n.id]?.sizes) n.sizes = geometry[n.id].sizes; if (geometry[n.id]?.fixed) n.fixed = true; (n.children ?? []).forEach(walk); };
		walk(view.root);
		return view;
	};
	const readView = () => flatten(withSizes(JSON.parse(fs.readFileSync(viewFile, 'utf8')), 'dashboard'));
	const waitView = async (check, what) => {
		for (let i = 0; i < 100; i++) {
			try {
				if (check(readView())) return readView();
			} catch {
				/* not written yet */
			}
			await new Promise((r) => setTimeout(r, 100));
		}
		throw new Error(`view file never showed: ${what}\n${fs.existsSync(viewFile) ? fs.readFileSync(viewFile, 'utf8') : '(no file)'}`);
	};
	await page.getByTestId('edit-toggle').click(); // "Edit layout": creates the view from the devices
	await page.getByTestId('area').waitFor();
	let view = await waitView((v) => v.panes.length === 1 && v.strip.length === 1, 'oscilloscope pane and one summary');
	assert.equal(view.panes[0].type, 'oscilloscope');
	assert.equal(view.strip[0].type, 'summary');
	await page.getByTestId('summary-pressure').waitFor();
	await page.getByTestId('osc-canvas').waitFor();
	ok('first view is created from the devices: oscilloscope pane, summary in the strip');

	await addWidget('device_card', 'pressure');
	view = await waitView((v) => v.panes.length === 2, 'a second pane');
	assert.equal(view.root.dir, 'column');
	await page.getByTestId('device-pressure').waitFor();
	ok('a widget picked from the list becomes a second pane');

	// the gutter moves with the mouse and the size is stored
	const sizeBefore = readView().root.sizes[0];
	const gutter = page.getByRole('separator').first();
	// the gutter moves while the layout settles (the area below measures its content, the picker closes): drag it only once it has stood still
	let box = await gutter.boundingBox();
	for (let still = 0; still < 4; ) {
		await page.waitForTimeout(100);
		const now = await gutter.boundingBox();
		still = now && box && now.x === box.x && now.y === box.y && now.width === box.width && now.height === box.height ? still + 1 : 0;
		box = now;
	}
	await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
	await page.mouse.down();
	await page.mouse.move(box.x + box.width / 2, box.y - 150, { steps: 8 });
	await page.mouse.up();
	view = await waitView((v) => Math.abs(v.root.sizes[0] - sizeBefore) > 5, `resized panes (the gutter was at ${JSON.stringify(box)}, the upper pane had ${sizeBefore} %)`);
	assert.ok(view.root.sizes[0] < sizeBefore, `the upper pane got smaller: ${view.root.sizes}`);
	assert.ok(Math.abs(view.root.sizes.reduce((a, b) => a + b, 0) - 100) < 0.01);
	assert.ok(!('sizes' in JSON.parse(fs.readFileSync(viewFile, 'utf8')).root), 'the file of the view has no sizes: they are not for version control');
	ok('the gutter can be dragged; the sizes are stored (in the data folder, not in the view file)');

	// drag one pane to the side of the other: a row
	const handles = page.locator('[data-testid^="handle-"]');
	const target = page.locator('[data-testid^="pane-"]').first();
	const targetBox = await target.boundingBox();
	await drag(handles.nth(1), target, { targetPosition: { x: targetBox.width - 90, y: targetBox.height / 2 } });
	view = await waitView((v) => v.root?.kind === 'split' && v.root.children[0].kind === 'split' && v.root.children[0].dir === 'row', 'panes side by side');
	assert.equal(view.root.children[0].children.length, 2);
	ok('dropping on the right edge of a pane puts the dragged one next to it');

	// reorder in the strip
	await addWidget('summary', 'scope');
	view = await waitView((v) => v.strip.length === 2, 'two summaries');
	const order = view.strip.map((w) => w.device);
	const strip = page.locator('[data-testid^="area-"]');
	await drag(strip.nth(1), strip.nth(0), { targetPosition: { x: 30, y: 10 } });
	view = await waitView((v) => v.strip[0].device === order[1], 'strip reordered');
	ok('summaries can be reordered in the strip');

	await page.getByTestId('edit-toggle').click(); // Done
	await page.reload();
	await page.getByTestId('summary-pressure').waitFor();
	await page.getByTestId('device-pressure').waitFor();
	assert.equal(await page.locator('[data-testid^="pane-"]').count(), 2);
	assert.equal(await page.getByRole('separator').count(), 2);
	ok('the layout survives a reload');

	// an area cannot be dragged larger than its content, nor smaller than one row of its widgets
	const areaBox = async () => page.getByTestId('area').first().evaluate((el) => {
		const items = [...el.querySelectorAll('[data-area-item]')];
		return { height: el.getBoundingClientRect().height, top: el.getBoundingClientRect().top, content: el.querySelector(':scope > .flex-wrap').getBoundingClientRect().height + 1, row: Math.max(...items.map((i) => i.getBoundingClientRect().height)) };
	});
	const separatorAbove = async (y) => {
		for (const handle of await page.getByRole('separator').all()) {
			const b = await handle.boundingBox();
			if (b && Math.abs(b.y + b.height - y) < 3 && b.width > b.height) return b;
		}
		throw new Error('no gutter above the area');
	};
	let a = await areaBox();
	let g = await separatorAbove(a.top);
	// one row: its size is what its widgets need, so the boundary above it is a plain line, not a gutter
	assert.equal(await page.evaluate((y) => [...document.querySelectorAll('[role=separator]')].find((e) => Math.abs(e.getBoundingClientRect().bottom - y) < 3)?.className.includes('cursor-row-resize'), a.top), false);
	await page.mouse.move(g.x + g.width / 2, g.y + g.height / 2);
	await page.mouse.down();
	await page.mouse.move(g.x + g.width / 2, g.y - 300, { steps: 10 }); // up: the area would get taller
	await page.mouse.up();
	await page.waitForTimeout(300);
	a = await areaBox();
	assert.ok(a.height <= a.content + 3, `the area is not taller than its content: ${JSON.stringify(a)}`);
	g = await separatorAbove(a.top);
	await page.mouse.move(g.x + g.width / 2, g.y + g.height / 2);
	await page.mouse.down();
	await page.mouse.move(g.x + g.width / 2, g.y + 400, { steps: 10 }); // down: the area would get flatter than its widgets
	await page.mouse.up();
	await page.waitForTimeout(300);
	a = await areaBox();
	assert.ok(a.height >= a.row + 12, `the area keeps one row of its widgets: ${JSON.stringify(a)}`);
	ok('an area is never larger than its content nor smaller than its widgets');

	// compact widgets: a pressure readout (labelled), the recording bar
	await page.getByTestId('edit-toggle').click();
	await addWidget('pressure', 'pressure', 0);
	await addWidget('recording');
	await page.getByTestId('pressure-value-pressure-0').waitFor();
	{ // the tile shows a reading with three digits ("1.23 × 10⁻⁵"), the state view the whole number
		const [tile, state] = [readingValue(await text('pressure-value-pressure-0')), Number(await text('state-pressure-channels.0.pressure'))];
		assert.ok(Math.abs(tile - state) <= Math.abs(state) * 0.005, `pressure tile ${tile}, state ${state}`);
	}
	const pressureId = (await waitView((v) => v.strip.some((w) => w.type === 'pressure'), 'pressure widget')).strip.find((w) => w.type === 'pressure').id;
	await page.getByTestId('area-' + pressureId).getByLabel('Widget settings').click();
	const settings = page.getByTestId('widget-settings');
	await settings.getByTestId('prop-channel').fill('1.5');
	await settings.getByTestId('settings-save').click();
	assert.match(await settings.getByRole('alert').textContent(), /whole number/); // checked against the widget's declared props
	await settings.getByTestId('prop-channel').fill('0');
	assert.equal(await settings.getByTestId('prop-label').count(), 0); // no widget has a label to type: the name comes from the channel of the device
	await settings.getByTestId('settings-save').click();
	await settings.waitFor({ state: 'detached' });
	await page.getByTestId('pressure-pressure-0').getByText('Fore vacuum').waitFor(); // the channel's own name
	script('lab.pressure.fore_vacuum.set_pressure(0.0789)');
	await waitText('pressure-value-pressure-0', '7.89\u2009×\u200910\u22122'); // a pressure in scientific notation from the hundredths on
	ok('pressure widget shows the profile\'s channel, follows it and is named by its channel');

	await page.getByTestId('edit-toggle').click(); // Done
	// outside edit mode a large widget with settings has its settings button; a frequency may be typed with a unit
	const scopePane = page.locator('[data-testid^="pane-"]').first();
	await scopePane.getByLabel('Widget settings').click();
	let offsetDialog = page.getByTestId('widget-settings');
	await offsetDialog.getByTestId('prop-frequency_offset').fill('5 MHz');
	await offsetDialog.getByTestId('settings-save').click();
	await offsetDialog.waitFor({ state: 'detached' });
	await scopePane.getByLabel('Widget settings').click();
	offsetDialog = page.getByTestId('widget-settings');
	assert.equal(await offsetDialog.getByTestId('prop-frequency_offset').inputValue(), '5.000'); // the number field of the widgets: "MHz" after it
	await offsetDialog.getByTestId('prop-frequency_offset').fill('');
	await offsetDialog.getByTestId('settings-save').click();
	await offsetDialog.waitFor({ state: 'detached' });
	ok('a large widget with settings has its settings button outside edit mode too; frequencies take units');
	await page.getByTestId('record-start').isDisabled().then((d) => assert.ok(d, 'no recording without a name'));
	await page.getByTestId('recording-name').fill('widget_test');
	await page.getByTestId('record-start').click();
	await page.getByTestId('record-stop').waitFor();
	assert.ok(fs.existsSync(path.join(dir, 'data', 'recordings', 'widget_test.yaml')) || fs.readdirSync(path.join(dir, 'data', 'recordings')).some((f) => f.startsWith('widget_test')));
	await page.getByTestId('record-stop').click();
	await page.getByTestId('record-start').waitFor();

	// the recording folder is set from the browser: a pattern, shown as the server would use it, applied to the next recording
	await page.getByTestId('record-folder').click();
	const folderDialog = page.getByTestId('recording-folder-dialog');
	const folderInput = folderDialog.getByTestId('recording-folder');
	await page.waitForFunction(() => document.querySelector('[data-testid=recording-folder]')?.value.length > 0);
	const folderBefore = await folderInput.inputValue();
	await folderInput.fill('somewhere/relative');
	await folderDialog.getByTestId('recording-folder-problem').getByText(/full path/).waitFor();
	assert.equal(await folderDialog.getByTestId('recording-folder-save').isDisabled(), true);
	await folderInput.fill(path.join(dir, 'measured', '{year}', '{gone.value}'));
	await folderDialog.getByTestId('recording-folder-preview').getByText(/measured.20\d\d.gone\.value$/).waitFor();
	await folderDialog.getByTestId('recording-folder-missing').getByText(/gone\.value/).waitFor();
	await folderInput.fill(path.join(dir, 'measured', '{year}'));
	await folderDialog.getByTestId('recording-folder-preview').getByText(/measured.20\d\d$/).waitFor();
	if (process.env.E2E_SCREENSHOT_FOLDER_DIALOG) await page.screenshot({ path: process.env.E2E_SCREENSHOT_FOLDER_DIALOG });
	await folderDialog.getByTestId('recording-folder-save').click();
	await folderDialog.waitFor({ state: 'detached' });
	await page.getByTestId('recording-name').fill('in_the_new_folder');
	await page.getByTestId('record-start').click();
	await page.getByTestId('record-stop').click();
	await page.getByTestId('record-start').waitFor();
	const [yearFolder] = fs.readdirSync(path.join(dir, 'measured'));
	assert.ok(fs.existsSync(path.join(dir, 'measured', yearFolder, 'in_the_new_folder.yaml')));
	await page.getByTestId('record-folder').click(); // and back, for what follows
	await page.waitForFunction(() => document.querySelector('[data-testid=recording-folder]')?.value.includes('measured'));
	await folderInput.fill(folderBefore);
	await folderDialog.getByTestId('recording-folder-preview').getByText(/recordings$/).waitFor();
	await folderDialog.getByTestId('recording-folder-save').click();
	await folderDialog.waitFor({ state: 'detached' });
	ok('the recording folder is set from the browser, with placeholders and a preview');

	// numbering is switched on in the same dialog; "for…" records for a set time through the shipped procedure
	await page.getByTestId('record-folder').click();
	await folderDialog.getByTestId('recording-numbering').check();
	await folderDialog.getByTestId('recording-folder-save').click();
	await folderDialog.waitFor({ state: 'detached' });
	await page.getByTestId('recording-name').fill('numbered');
	await page.getByTestId('record-start').click();
	await page.waitForFunction(() => /^\d+ numbered$/.test(document.querySelector('[data-testid=recording-name]')?.value));
	await page.getByTestId('record-stop').click();
	await page.getByTestId('record-start').waitFor();
	await page.getByTestId('recording-name').fill('');
	assert.equal(await page.getByTestId('record-start').isDisabled(), false); // the number is name enough
	await page.getByTestId('recording-name').fill('timed');
	await page.getByTestId('record-for').click(); // the arrow beside Record: a menu of times
	await shot('record-menu');
	await page.getByTestId('record-for-record_30_s').click();
	await page.getByTestId('record-left').waitFor();
	await page.waitForFunction(() => /^\d+ timed$/.test(document.querySelector('[data-testid=recording-name]')?.value));
	await page.getByTestId('record-stop').click(); // stopped by hand: the run ends early, and well
	await page.getByTestId('record-start').waitFor();
	for (let i = 0; i < 100 && !script("print([r for r in lab.list_runs() if r['preset'] == 'record_30_s' and r['status'] == 'finished' and r['result'] == {'ended_early': True}] and 'yes')").includes('yes'); i++) await new Promise((r) => setTimeout(r, 200));
	assert.ok(script("print([r['status'] for r in lab.list_runs() if r['preset'] == 'record_30_s'])").includes('finished'));
	await page.getByTestId('record-folder').click();
	await folderDialog.getByTestId('recording-numbering').uncheck();
	await folderDialog.getByTestId('recording-folder-save').click();
	await folderDialog.waitFor({ state: 'detached' });
	ok('numbered recordings, and a timed recording started from the recording widget');
	await page.getByTestId('recording-name').fill('widget_snap');
	await page.getByTestId('snapshot').click();
	await page.waitForFunction(() => !document.querySelector('[data-testid="recording-widget"]')?.getAttribute('title'));
	ok('recording bar: record, stop, snapshot');

	// stage and RF generator widgets, with the simulated drivers
	for (const f of ['thorlabs_elliptec.py', 'rohde_schwarz_sma100b.py', 'pfeiffer_turbo_pump.py']) fs.copyFileSync(path.join(root, 'drivers', f), path.join(dir, 'workspace/devices', f));
	const devicesJson = path.join(dir, 'workspace/devices.json');
	const current = JSON.parse(fs.readFileSync(devicesJson, 'utf8'));
	current.devices.stages = { file: 'devices/thorlabs_elliptec.py', config: { simulate: true, channels: [{ type: 'rotation', address: '0' }, { type: 'rotation', address: '1' }] } };
	current.devices.turbo = { file: 'devices/pfeiffer_turbo_pump.py', config: { simulate: true, poll_s: 0.2, pumps: [{}, {}], channel_names: ['Turbo 1', 'Turbo 2'] } };
	current.devices.rf = { file: 'devices/rohde_schwarz_sma100b.py', config: { simulate: true } };
	fs.writeFileSync(devicesJson, JSON.stringify(current));
	await page.getByTestId('edit-toggle').click();
	await addWidget('positioner', 'stages', 1);
	await addWidget('frequency', 'rf', 0);
	await addWidget('turbo_pump', 'turbo', 1);
	script('lab.stages.wait_ready(60)'); // typing into a stage that is still starting would be refused
	const positionInput = page.getByTestId('positioner-input-stages-1');
	await positionInput.fill('42.5');
	await positionInput.press('Enter');
	// the stage reports where it got to, in its own steps (an ELL14 has 143360 per turn): 42.4989, not 42.5
	const near = (target) => page.waitForFunction((t) => Math.abs(Number(document.querySelector('[data-testid="positioner-input-stages-1"]')?.value.replaceAll('\u2009', '')) - t) < 0.01, target);
	await near(42.5).catch((e) => {
		console.log('the stage, when its widget did not show the new position:', script('print(lab.stages.state)'), script("print(lab.get_events('stages', 'action')[-3:])"));
		throw e;
	});
	assert.equal(script("print(lab.stages.state['channels'][1]['target_position'])"), '42.5');
	await page.getByLabel('Step up').click();
	await near(43.5);
	ok('stage widget: typed position and step buttons move the channel');

	const frequencyInput = page.getByTestId('frequency-input-rf-0');
	await frequencyInput.fill('1.5 MHz');
	await frequencyInput.press('Enter');
	// shown in the prefix that suits it, with the unit after the field
	await page.waitForFunction(() => document.querySelector('[data-testid="frequency-input-rf-0"]')?.value === '1.500');
	assert.equal(script("print(lab.rf.state['channels'][0]['frequency'])"), '1500000.0');
	// Arrow up changes the digit left of the caret (here the last: 1 kHz) and sends at once
	await frequencyInput.click();
	await frequencyInput.press('End');
	await frequencyInput.press('ArrowUp');
	await page.waitForFunction(() => document.querySelector('[data-testid="frequency-input-rf-0"]')?.value === '1.501');
	await frequencyInput.press('Escape');
	assert.equal(script("print(lab.rf.state['channels'][0]['frequency'])"), '1501000.0');
	await page.getByTestId('frequency-on-rf-0').click();
	await page.waitForFunction(() => document.querySelector('[data-testid="frequency-on-rf-0"]')?.getAttribute('aria-pressed') === 'true');
	ok('RF widget: frequency with SI prefix, a digit stepped with the arrow key, the on/off switch');

	await page.getByTestId('turbo-mode-turbo-1').waitFor();
	assert.match(await text('turbo-mode-turbo-1'), /Stopped/);
	await page.getByTestId('turbo-turbo-1').click();
	const panel = page.getByTestId('pump-panel-turbo-1');
	await panel.waitFor();
	// the panel is a child of the page's body (not of the draggable strip), opens next to its widget, receives the mouse everywhere, and can be pumpMoved
	const hits = () => page.evaluate(() => {
		const el = document.querySelector('[data-testid="pump-panel-turbo-1"]');
		const r = el.getBoundingClientRect();
		const centre = (e) => { const b = e.getBoundingClientRect(); return [b.left + b.width / 2, b.top + b.height / 2]; };
		const spots = [[r.left + r.width / 2, r.top + r.height / 2], [r.left + 8, r.top + 8], [r.right - 8, r.bottom - 8], centre(el.querySelector('[data-testid=pump-speed]')), centre(el.querySelector('[data-testid=pump-start]'))];
		return spots.map(([x, y]) => el.contains(document.elementFromPoint(x, y)));
	});
	assert.equal(await panel.evaluate((el) => el.parentElement === document.body), true, 'the panel is not inside the strip');
	assert.deepEqual(await hits(), [true, true, true, true, true], 'the panel gets the mouse wherever it is touched');
	const pumpTile = await page.getByTestId('turbo-turbo-1').boundingBox();
	const pumpBox = await panel.boundingBox();
	assert.ok(pumpBox.y + pumpBox.height <= pumpTile.y + 12 || pumpBox.y >= pumpTile.y + pumpTile.height - 12, 'it does not lie over its widget');
	assert.ok(Math.abs(pumpBox.x - pumpTile.x) < 440, `it opens next to its widget, not at the far right (${Math.round(pumpBox.x)} for a widget at ${Math.round(pumpTile.x)})`);
	const pumpGrip = { x: pumpBox.x + 60, y: pumpBox.y + 18 };
	const [dx, dy] = [pumpBox.x > 100 ? -60 : 60, pumpBox.y > 100 ? -40 : 40];
	await page.mouse.move(pumpGrip.x, pumpGrip.y);
	await page.mouse.down();
	await page.mouse.move(pumpGrip.x + dx, pumpGrip.y + dy, { steps: 6 });
	await page.mouse.up();
	const pumpMoved = await panel.boundingBox();
	assert.ok(Math.abs(pumpMoved.x - (pumpBox.x + dx)) < 2 && Math.abs(pumpMoved.y - (pumpBox.y + dy)) < 2, `the title moves the panel: ${JSON.stringify([pumpBox.x, pumpBox.y, pumpMoved.x, pumpMoved.y])}`);
	assert.equal(await page.getByTestId('turbo-turbo-1').count(), 1); // and nothing else was dragged or opened
	await shot('pump-panel');
	await panel.getByTestId('pump-speed').fill('400');
	await panel.getByTestId('pump-set-speed').click();
	await panel.getByTestId('pump-start').click();
	await page.waitForFunction(() => /Running/.test(document.querySelector('[data-testid="turbo-mode-turbo-1"]')?.textContent ?? ''));
	await page.waitForFunction(() => Number(document.querySelector('[data-testid="turbo-speed-turbo-1"]')?.textContent?.replace(/[^0-9.]/g, '')) >= 100);
	assert.equal(script("print(lab.turbo.state['channels'][1]['target_speed'], lab.turbo.state['channels'][0]['is_running'])"), '400 False'); // only the chosen pump
	await panel.getByTestId('pump-stop').click();
	await page.waitForFunction(() => /Stopped/.test(document.querySelector('[data-testid="turbo-mode-turbo-1"]')?.textContent ?? ''));
	await page.keyboard.press('Escape');
	await panel.waitFor({ state: 'detached' });
	ok('turbo pump widget: details panel starts, sets the speed and stops only its pump');

	// the oscilloscope is also a frequency generator (a second profile, mounted at "generator"): the ordinary frequency widget works on it
	await addWidget('frequency', 'scope', 0);
	const generator = page.getByTestId('frequency-input-scope-0');
	await generator.fill('250 kHz');
	await generator.press('Enter');
	await page.waitForFunction(() => document.querySelector('[data-testid="frequency-input-scope-0"]')?.value === '250.000');
	assert.equal(Number(script("print(lab.scope.state['generator']['channels'][0]['frequency'])")), 250000);
	await page.getByTestId('frequency-on-scope-0').click();
	await page.waitForFunction(() => document.querySelector('[data-testid="frequency-on-scope-0"]')?.getAttribute('aria-pressed') === 'false');
	ok('oscilloscope with generator: the frequency widget controls its generator channel');

	// generic widgets, configured in the picker: a state field, a number with its action, a button
	const pick = async (type) => {
		await openPicker();
		await page.getByTestId(`add-${type}`).click();
		await page.getByTestId('pick-device').selectOption('scope');
	};
	await pick('value');
	await page.getByTestId('custom-path').selectOption('sample_rate');
	await page.getByTestId('picker-preview').waitFor();
	await page.getByTestId('custom-create').click();
	await closePicker();
	await page.getByTestId('value-text-scope-sample_rate').waitFor();
	assert.match(await text('value-text-scope-sample_rate'), /MHz/); // a unit of Hz is shown with an SI prefix
	await pick('number');
	await page.getByTestId('custom-path').selectOption('sample_rate');
	assert.equal(await page.getByTestId('custom-action').inputValue(), 'set_sample_rate'); // suggested from the name of the field
	await page.getByTestId('picker-preview').waitFor();
	await page.getByTestId('custom-create').click();
	await closePicker();
	const rate = page.getByTestId('number-input-scope-sample_rate');
	await rate.fill('1 MHz');
	await rate.press('Enter');
	await page.waitForFunction(() => document.querySelector('[data-testid="number-input-scope-sample_rate"]')?.value === '1 MHz');
	assert.equal(Number(script("print(lab.scope.state['sample_rate'])")), 1000000);
	await pick('button');
	await page.getByTestId('custom-action').selectOption('reset_fft_storage');
	await page.getByTestId('picker-preview').waitFor();
	await page.getByTestId('custom-create').click();
	await closePicker();
	await page.getByTestId('button-scope-reset_fft_storage').click();
	await page.waitForTimeout(300);
	assert.equal(await page.getByTestId('button-scope-reset_fft_storage').locator('..').getAttribute('title'), null); // no error
	const widgetsOfView = readView();
	assert.deepEqual(widgetsOfView.strip.filter((w) => ['value', 'number', 'button'].includes(w.type)).map((w) => w.props), [
		{ path: 'sample_rate' },
		{ path: 'sample_rate', action: 'set_sample_rate' },
		{ action: 'reset_fft_storage' },
	]);
	ok('generic widgets: value, number (SI input) and button, configured in the picker');

	// runtime widgets: a file in widgets/ becomes a widget of the picker, is styled, reloads when it changes, and its errors stay inside it
	const widgetFile = path.join(dir, 'workspace/widgets/pressure_big.tsx');
	const widgetSource = (version, extra = '') => `import { useDevice, Tile, Button, useWidgetSetting } from '@laborchestra/widget';
import { useState } from 'react';
export const meta = { title: 'Big pressure', size: 'S', profile: 'pressure_sensor', props: [{ name: 'channel', label: 'Gauge', type: 'integer', min: 0, default: 0 }] };
export default function BigPressure({ device, props }: { device: string; props: { channel?: number } }) {
	const d = useDevice(device);
	const [clicks, setClicks] = useState(0);
	const [step, setStep] = useWidgetSetting('step', 1);
	${extra}
	const p = d?.state.channels?.[props.channel ?? 0]?.pressure;
	return (
		<div className="h-32">
		<Tile label="runtime widget" testId="rw-tile">
			<button data-testid="rw-click" onClick={() => setClicks(clicks + 1)} className="text-left">
				<span data-testid="rw-value" className="text-3xl font-bold text-fuchsia-600">{p}</span>
				<span data-testid="rw-version"> ${version}</span><span data-testid="rw-clicks"> {clicks}</span>
			</button>
			<Button data-testid="rw-step" onClick={() => setStep(step * 10)}>{step}</Button>
		</Tile>
		</div>
	);
}
`;
	fs.mkdirSync(path.dirname(widgetFile), { recursive: true });
	fs.writeFileSync(widgetFile, widgetSource('v1'));
	await addWidget('ws:pressure_big', 'pressure', 0); // appears in the picker by itself, once per gauge (it has a channel prop)
	await page.getByTestId('rw-value').waitFor();
	assert.equal(await text('rw-value'), await text('state-pressure-channels.0.pressure').catch(() => text('rw-value'))); // the SDK's useDevice shows the device's state
	await page.waitForFunction(() => document.querySelector('[data-testid="rw-value"]')?.textContent !== '');
	const colour = (id) => page.getByTestId(id).evaluate((el) => getComputedStyle(el).color);
	assert.notEqual(await colour('rw-value'), await colour('rw-version')); // text-fuchsia-600 exists nowhere in the host: the server built the stylesheet
	assert.match(await colour('rw-value'), /322|rgb\(192, 38, 211\)|lab|oklch/);
	// a small widget has the height of its slot, whatever its own root says (h-32 here)
	assert.equal(await page.getByTestId('rw-tile').evaluate((el) => Math.round(el.getBoundingClientRect().height)), 60);
	await page.getByTestId('rw-click').click();
	await waitText('rw-clicks', ' 1');
	await new Promise((r) => setTimeout(r, 1500)); // the device state changes meanwhile: the widget must keep its own state
	assert.equal(await text('rw-clicks'), ' 1');
	ok('runtime widget: found in the picker, shows the device through the SDK, styled by the server\'s Tailwind build, as high as its slot');

	fs.writeFileSync(widgetFile, widgetSource('v2')); // edited while the page is open
	await waitText('rw-version', ' v2');
	await waitText('rw-clicks', ' 0'); // a new version starts afresh
	ok('runtime widget: a change of the file reaches the open page without a reload');

	fs.writeFileSync(widgetFile, widgetSource('v3').replace('const d =', 'const d ==')); // a syntax error
	await page.getByTestId('widget-error-pressure_big').waitFor();
	assert.match(await text('widget-error-pressure_big'), /pressure_big\.tsx|Unexpected|Expected/);
	fs.writeFileSync(widgetFile, widgetSource('v4'));
	await waitText('rw-version', ' v4');
	ok('runtime widget: a build error is shown in place of the widget and goes away when fixed');

	fs.writeFileSync(widgetFile, widgetSource('v5', "if (d) throw new Error('boom in the widget');"));
	await page.getByTestId('widget-crash-pressure_big').waitFor();
	assert.match(await text('widget-crash-pressure_big'), /boom in the widget/);
	await page.getByTestId('edit-toggle').waitFor(); // the rest of the dashboard is still there
	fs.writeFileSync(widgetFile, widgetSource('v6'));
	await waitText('rw-version', ' v6');
	await page.getByTestId('rw-step').click(); // a setting the widget keeps itself (useWidgetSetting): saved in the view
	await waitText('rw-step', '10');
	await page.reload();
	await page.getByTestId('rw-value').waitFor(); // the instance is saved in the view like any other
	await waitText('rw-step', '10');
	ok('runtime widget: a crash stays inside the widget; the widget is part of the saved view, with a setting it keeps itself');
	await page.getByTestId('edit-toggle').click();
	const runtimeId = readView().strip.find((w) => w.type === 'ws:pressure_big').id;
	await page.getByTestId('area-' + runtimeId).getByLabel('Widget settings').click(); // the widget declares a "Gauge" setting in its meta
	await page.getByTestId('widget-settings').getByLabel('Gauge').fill('1');
	await page.getByTestId('settings-save').click();
	await page.waitForFunction(() => /e-8/.test(document.querySelector('[data-testid="rw-value"]')?.textContent ?? ''));
	await waitView((v) => v.strip.find((w) => w.id === runtimeId).props?.channel === 1, 'the setting in the file');
	ok('settings dialog: props declared by a widget (built-in or from the workspace) are edited and checked');

	// a device from an installed package, added in the device dialog, and the widget the package brings
	await page.getByTestId('edit-toggle').click(); // Done
	await page.getByTestId('nav-devices').click();
	await page.getByTestId('add-device').click();
	const packageDialog = page.getByTestId('device-dialog');
	await packageDialog.getByTestId('kind-package').click();
	await packageDialog.getByTestId('field-package').fill(packageDir);
	await packageDialog.getByTestId('look-inside').click();
	await packageDialog.getByTestId('package-contents').waitFor();
	assert.match(await packageDialog.getByTestId('package-contents').textContent(), /packaged_tile/); // it says which widgets come with it
	await packageDialog.getByTestId('option-step').waitFor(); // the only device of the package was chosen: its options are there
	await packageDialog.getByLabel('step').fill('3');
	await packageDialog.getByTestId('field-id').fill('pkg_counter');
	await packageDialog.getByTestId('save-device').click();
	await packageDialog.waitFor({ state: 'detached' });
	assert.deepEqual({ ...devicesFile().pkg_counter }, { package: packageDir, entry: 'test_counter', config: { step: 3 } });
	await waitText('row-status-pkg_counter', 'ready');
	assert.match(await text('row-pkg_counter'), /package: .*lab_test_pkg \(test_counter\)/);
	ok('device dialog: a package is looked into, its device chosen, its options filled in');
	await page.getByTestId('nav-dashboard').click();
	await page.getByTestId('edit-toggle').click();
	await addWidget('pkg:lab-test-pkg/packaged_tile', 'pkg_counter'); // shipped by the package, not in the workspace
	await page.getByTestId('packaged-count').waitFor();
	assert.equal(await text('packaged-count'), '0');
	script('lab.pkg_counter.increment()');
	await waitText('packaged-count', '3');
	assert.notEqual(await colour('packaged-count'), await colour('rw-version')); // text-lime-600 is in the server's stylesheet as well
	ok('widget shipped by a package: offered for devices, shows the device, styled');

	// "New widget": a file from a template that is built and offered at once (edit mode is on)
	await openPicker();
	await page.getByTestId('new-widget').click();
	await page.getByTestId('widget-template-blank').check();
	await page.getByTestId('new-widget-name').fill('Not Snake');
	await page.getByTestId('create-widget').click();
	assert.match(await text('dialog-error'), /snake_case/);
	await page.getByTestId('new-widget-name').fill('status_tile');
	await page.getByTestId('create-widget').click();
	await page.getByTestId('new-widget-done').waitFor();
	assert.ok(fs.readFileSync(path.join(dir, 'workspace/widgets/status_tile.tsx'), 'utf8').includes('export default function StatusTile('));
	assert.ok(fs.existsSync(path.join(dir, 'workspace/widgets/laborchestra-widget.d.ts')));
	await page.getByTestId('new-widget-dialog').getByRole('button', { name: 'Done' }).click();
	await addWidget('ws:status_tile', 'pressure');
	// the template shows the status of the device (it has no test id: the SDK's types do not offer one)
	await page.locator('.lo-widget').filter({ hasText: /^pressure\s*ready$/ }).first().waitFor();
	ok('new widget from a template appears in the picker and works');

	// drag out of the picker: a preview into the strip, a large widget to the side of a pane, a widget for any device (asks for it, keeps the place)
	await openPicker();
	const undragged = readView();
	await openGroup('pressure');
	await drag(page.getByTestId('add-pressure-pressure-1'), page.getByTestId('area-' + undragged.strip[0].id), { targetPosition: { x: 30, y: 20 } });
	view = await waitView((v) => v.strip.length === undragged.strip.length + 1, 'the dragged preview');
	assert.deepEqual([view.strip[0].type, view.strip[0].props], ['pressure', { channel: 1 }]);
	const panes = page.locator('[data-testid^="pane-"]');
	const paneCount = await panes.count();
	const paneBox = await panes.first().boundingBox();
	await openGroup('scope');
	await drag(page.getByTestId('add-oscilloscope-scope'), panes.first(), { targetPosition: { x: 80, y: paneBox.height / 2 } });
	await page.waitForFunction((n) => document.querySelectorAll('[data-testid^="pane-"]').length === n + 1, paneCount);
	await drag(page.getByTestId('add-summary'), page.getByTestId('area-' + view.strip[0].id), { targetPosition: { x: 30, y: 20 } });
	// dropped: a stand-in is where the widget will be (in that strip), before the device is chosen
	await page.locator('[data-testid="area"]').filter({ has: page.getByTestId('setup-placeholder') }).getByTestId('area-' + view.strip[0].id).waitFor();
	assert.equal(await page.locator('[data-testid="setup-placeholder"]').count(), 1);
	await page.getByTestId('pick-device').selectOption('rf');
	await page.getByTestId('pick-add').click();
	view = await waitView((v) => v.strip[0].type === 'summary', 'the summary where it was dropped');
	assert.equal(view.strip[0].device, 'rf');
	await page.getByTestId('add-value').click();
	await drag(page.getByTestId('drag-preview'), page.getByTestId('area-' + view.strip[0].id), { targetPosition: { x: 30, y: 20 } });
	await waitView((v) => v.strip[0].type === 'value' && v.strip[0].device, 'the configured widget');
	await page.locator('[data-testid^="pane-"]').first().getByLabel('Remove widget').click(); // the second oscilloscope again
	await closePicker();
	ok('drag and drop out of the picker: into the strip, next to a pane, with a device to choose, and the configured preview');

	// the highlight of a drop zone goes away when the pointer leaves it; an edge of the layout takes the widget along its whole side
	await openPicker();
	const stripCount = readView().strip.length;
	const stripBox = await page.getByTestId('area').boundingBox();
	await openGroup('pressure');
	const source = await page.getByTestId('add-pressure-pressure-0').boundingBox();
	await page.mouse.move(source.x + 8, source.y + 8);
	await page.mouse.down();
	await page.mouse.move(stripBox.x + stripBox.width / 2, stripBox.y + 3, { steps: 8 }); // the padding above the widgets (not an edge strip of the layout)
	await page.mouse.move(stripBox.x + stripBox.width / 2 + 5, stripBox.y + 4, { steps: 4 }); // a drag over a place that was just reached is only reported with more movement
	// one indicator, in the strip, as a line between two widgets (or round the strip when it is empty)
	await page.waitForFunction(() => document.querySelector('[data-testid=drop-indicator][data-visible=true]'));
	const inStrip = await page.evaluate(() => { const i = document.querySelector('[data-testid=drop-indicator]').getBoundingClientRect(); return [...document.querySelectorAll('[data-testid=area]')].some((area) => { const a = area.getBoundingClientRect(); return i.left >= a.left - 4 && i.right <= a.right + 4 && i.top >= a.top - 4 && i.bottom <= a.bottom + 4; }); });
	assert.ok(inStrip, 'the indicator is where the widget would go');
	// and it MOVES from place to place: from the left half of a pane to its right half it passes places in between
	await page.emulateMedia({ reducedMotion: 'no-preference' });
	const firstPane = await page.locator('[data-testid^="pane-"]').first().boundingBox();
	await page.mouse.move(firstPane.x + 40, firstPane.y + firstPane.height / 2, { steps: 8 });
	await page.mouse.move(firstPane.x + 45, firstPane.y + firstPane.height / 2 + 2, { steps: 4 });
	await page.waitForFunction(() => document.querySelector('[data-testid=drop-indicator][data-look=box][data-visible=true]'));
	await page.waitForTimeout(300); // arrived
	const lefts = page.evaluate(() => new Promise((done) => {
		const seen = [];
		let transitions = 0;
		const start = performance.now();
		const tick = () => {
			const indicator = document.querySelector('[data-testid=drop-indicator]');
			seen.push(indicator?.getBoundingClientRect().left);
			transitions += indicator?.getAnimations().filter((a) => a.transitionProperty === 'left').length ?? 0; // a slow runner draws too few frames to see the middle of 150 ms: the transition itself is the evidence
			if (performance.now() - start < 500) requestAnimationFrame(tick); else done({ seen, transitions });
		};
		tick();
	}));
	await page.mouse.move(firstPane.x + firstPane.width - 40, firstPane.y + firstPane.height / 2, { steps: 8 });
	await page.mouse.move(firstPane.x + firstPane.width - 45, firstPane.y + firstPane.height / 2 + 2, { steps: 4 });
	const { seen: path_, transitions } = await lefts;
	const [from, to] = [path_[0], path_.at(-1)];
	assert.ok(to - from > 100, `the indicator went from one half to the other (${from} -> ${to})`);
	assert.ok(transitions > 0 || path_.some((x) => x > from + 10 && x < to - 10), `it passed places in between, it did not jump: ${path_.map((x) => Math.round(x)).join(' ')}`);
	await page.emulateMedia({ reducedMotion: 'reduce' });
	await page.mouse.move(source.x + 100, source.y + 300, { steps: 8 }); // back over the panel
	await page.waitForFunction(() => !document.querySelector('[data-testid=drop-indicator][data-visible=true]')); // gone again (it fades out, so it is still there, invisible)
	await page.mouse.up();
	await new Promise((r) => setTimeout(r, 500));
	assert.equal(readView().strip.length, stripCount, 'a drop on the panel itself adds nothing');
	await closePicker();
	ok('drag: the drop highlight follows the pointer');

	// a large widget dropped on itself: the drag ends at once (the browser would otherwise "return" it first), the green strips go, nothing changes
	const own = await page.locator('[data-testid^="handle-"]').first().boundingBox();
	const viewBefore = JSON.stringify(readView());
	await page.mouse.move(own.x + 40, own.y + 40);
	await page.mouse.down();
	await page.mouse.move(own.x + 90, own.y + 90, { steps: 6 });
	await page.waitForFunction(() => document.querySelector('[data-testid="edge-left"]')); // dragging
	assert.equal(await page.getByTestId('edge-left').count(), 1, 'the edges of the layout are offered while dragging');
	await page.mouse.up();
	await page.getByTestId('edge-left').waitFor({ state: 'detached', timeout: 1000 });
	assert.equal(await page.locator('[data-testid=drop-indicator]').count(), 0, 'and so does the green mark');
	assert.equal(JSON.stringify(readView()), viewBefore, 'a drop on itself changes nothing');

	// the oscilloscope has a dock for small widgets (lower left); larger ones are not accepted there
	const oscPane = readView().panes.find((w) => w.type === 'oscilloscope');
	const dockOf = () => {
		let found;
		const walk = (n) => { if (!n) return; if (n.kind === 'main' && n.widget.id === oscPane.id) found = n.dock ?? []; else if (n.kind === 'split') n.children.forEach(walk); };
		walk(readView().root);
		return found;
	};
	await openPicker();
	await openGroup('pressure');
	await drag(page.getByTestId('add-pressure-pressure-1'), page.getByTestId(`dock-${oscPane.id}`), { targetPosition: { x: 20, y: 20 } });
	for (let i = 0; i < 50 && dockOf().length === 0; i++) await new Promise((r) => setTimeout(r, 100));
	assert.deepEqual(dockOf().map((w) => [w.type, w.props]), [['pressure', { channel: 1 }]]);
	await page.getByTestId(`dock-item-${dockOf()[0].id}`).waitFor();
	// the end of the dock can be reached when its widgets fill it: the lower half of the last one means "after it"
	await openPicker();
	await openGroup('pressure');
	await drag(page.getByTestId('add-pressure-pressure-0'), page.getByTestId(`dock-${oscPane.id}`), { targetPosition: { x: 20, y: 20 } });
	for (let i = 0; i < 50 && dockOf().length < 2; i++) await new Promise((r) => setTimeout(r, 100));
	const [first, second] = dockOf().map((w) => w.id);
	await drag(page.getByTestId(`dock-item-${first}`), page.getByTestId(`dock-item-${second}`), { targetPosition: { x: 20, y: 50 } });
	for (let i = 0; i < 50 && dockOf()[0].id === first; i++) await new Promise((r) => setTimeout(r, 100));
	assert.deepEqual(dockOf().map((w) => w.id), [second, first]);
	await openPicker();
	await drag(page.getByTestId('add-trace'), page.getByTestId(`dock-${oscPane.id}`), { targetPosition: { x: 20, y: 20 } }).catch(() => {}); // M (a trace) is not accepted
	await new Promise((r) => setTimeout(r, 500));
	assert.equal(dockOf().length, 2, 'only S widgets go into the dock');
	for (const id of dockOf().map((w) => w.id)) {
		await page.getByTestId(`dock-item-${id}`).hover();
		await page.getByTestId(`dock-item-${id}`).getByLabel('Remove widget').click();
	}
	for (let i = 0; i < 50 && dockOf().length > 0; i++) await new Promise((r) => setTimeout(r, 100));
	assert.equal(dockOf().length, 0);
	await closePicker();
	ok('the oscilloscope has a dock for small widgets');

	// several views: duplicate, rename, reorder
	await page.getByTestId('view-duplicate').click();
	await page.getByTestId('view-tab-dashboard_copy').waitFor();
	const copy = JSON.parse(fs.readFileSync(path.join(dir, 'workspace/views/dashboard_copy.json'), 'utf8'));
	assert.equal(copy.title, 'Dashboard (copy)');
	assert.equal(flatten(copy).strip.length, readView().strip.length); // the same widgets
	await page.getByTestId('view-rename').click();
	// the focus starts in the field (not on the button that closes the dialog), and what is in it is selected
	await page.getByTestId('name-input').waitFor();
	assert.equal(await page.evaluate(() => document.activeElement?.dataset.testid), 'name-input');
	assert.ok(await page.evaluate(() => { const i = document.activeElement; return i.value.length > 0 && i.selectionStart === 0 && i.selectionEnd === i.value.length; }), 'the name is selected');
	await page.getByTestId('name-input').fill('Second view');
	await page.getByTestId('name-save').click();
	await page.getByTestId('view-tab-dashboard_copy').getByText('Second view').waitFor();

	// a widget dragged onto the tab of another view: moved there (Alt copies); held over the tab, that view opens
	{
		const copyFile = path.join(dir, 'workspace/views/dashboard_copy.json');
		const read = (f) => flatten(JSON.parse(fs.readFileSync(f, 'utf8')));
		const waitFile = async (f, check, what) => {
			for (let i = 0; i < 100; i++) {
				try { if (check(read(f))) return read(f); } catch { /* not written yet */ }
				await new Promise((r) => setTimeout(r, 100));
			}
			throw new Error(`${path.basename(f)} never showed: ${what}`);
		};
		const smallItem = () => page.locator('[data-testid^="area-"][draggable="true"]').first();
		const dragOver = async (tab, { hold = 0, alt = false } = {}) => {
			const from = await smallItem().boundingBox();
			await page.mouse.move(from.x + 10, from.y + 10);
			await page.mouse.down();
			await page.mouse.move(from.x + 40, from.y + 30, { steps: 4 });
			const box = await tab.boundingBox();
			if (alt) await page.keyboard.down('Alt');
			await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 10 });
			// (the browser reports where the pointer is only when it moves: a pointer that rests does not hold anything)
			for (let t = 0; t < hold; t += 200) {
				await page.mouse.move(box.x + box.width / 2 + (t / 200 % 2 ? 3 : -3), box.y + box.height / 2);
				await page.waitForTimeout(200);
			}
			return async () => { await page.mouse.up(); if (alt) await page.keyboard.up('Alt'); };
		};
		const copyBefore = read(copyFile).strip.length;
		const dashBefore = read(viewFile).strip.length;
		// move
		await (await dragOver(page.getByTestId('view-tab-dashboard')))();
		await waitFile(viewFile, (v) => v.strip.length === dashBefore + 1, 'the widget arrives in the other view');
		await waitFile(copyFile, (v) => v.strip.length === copyBefore - 1, 'and leaves the one it came from');
		// copy (Alt): both views have it
		const dashMid = read(viewFile).strip.length, copyMid = read(copyFile).strip.length;
		await (await dragOver(page.getByTestId('view-tab-dashboard'), { alt: true }))();
		await waitFile(viewFile, (v) => v.strip.length === dashMid + 1, 'a copy arrives');
		assert.equal(read(copyFile).strip.length, copyMid, 'a copy leaves the original');
		assert.equal(new Set(read(viewFile).strip.map((w) => w.id)).size, read(viewFile).strip.length, 'a copy has an identity of its own');
		// held over the tab: that view opens, and the widget can be put in a place there
		const finish = await dragOver(page.getByTestId('view-tab-dashboard'), { hold: 3000 });
		await page.waitForFunction(() => document.querySelector('[data-testid="view-tab-dashboard"]').getAttribute('aria-current') === 'page');
		const abox = await smallItem().boundingBox();
		await page.mouse.move(abox.x + 30, abox.y + 20, { steps: 8 });
		await finish();
		await waitFile(viewFile, (v) => v.strip.length === dashMid + 2, 'put in a place of the opened view');
		await waitFile(copyFile, (v) => v.strip.length === copyMid - 1, 'and gone from its first view');
		await page.getByTestId('view-tab-dashboard_copy').click();
		ok('a widget dropped on another tab is moved there (Alt copies); held over a tab, that view opens');
	}
	// (a double click on the active tab asks for its name, too)
	await page.getByTestId('view-tab-dashboard_copy').dblclick();
	await page.getByTestId('name-input').waitFor();
	await page.keyboard.press('Escape');
	await page.getByTestId('name-input').waitFor({ state: 'detached' });
	await shot('tabs-editing');
	// the keyboard moves a tab: Alt and the arrow keys (the mouse drags it)
	await page.getByTestId('view-tab-dashboard_copy').focus();
	await page.keyboard.press('Alt+ArrowLeft');
	for (let i = 0; i < 50; i++) {
		const order = ['dashboard', 'dashboard_copy'].map((v) => JSON.parse(fs.readFileSync(path.join(dir, `workspace/views/${v}.json`), 'utf8')).order);
		if (order[1] === 0 && order[0] === 1) break;
		await new Promise((r) => setTimeout(r, 100));
	}
	await page.waitForFunction(() => [...document.querySelectorAll('[data-testid^="view-tab-"]')].map((e) => e.dataset.testid).join() === 'view-tab-dashboard_copy,view-tab-dashboard');
	// the tabs can be dragged: onto the left half of another one puts it before, onto the right half after
	const tabOrder = () => page.evaluate(() => [...document.querySelectorAll('[data-testid^="view-tab-"]')].map((e) => e.dataset.testid.replace('view-tab-', '')).join());
	assert.equal(await tabOrder(), 'dashboard_copy,dashboard');
	const copyTab = page.getByTestId('view-tab-dashboard_copy');
	await drag(page.getByTestId('view-tab-dashboard'), copyTab, { targetPosition: { x: 4, y: 10 } });
	await page.waitForFunction(() => document.querySelector('[data-testid^="view-tab-"]').dataset.testid === 'view-tab-dashboard');
	const dragged = JSON.parse(fs.readFileSync(path.join(dir, 'workspace/views/dashboard.json'), 'utf8')).order;
	assert.equal(dragged, 0, 'the new order is saved');
	await drag(copyTab, page.getByTestId('view-tab-dashboard'), { targetPosition: { x: 4, y: 10 } }); // and back
	await page.waitForFunction(() => document.querySelector('[data-testid^="view-tab-"]').dataset.testid === 'view-tab-dashboard_copy');
	ok('views: the tabs are reordered by dragging');
	// the content slides when the view changes, from the side of the target (the browser's view transitions, so only where they exist)
	await page.emulateMedia({ reducedMotion: 'no-preference' });
	await page.evaluate(() => { window.__slides = []; new MutationObserver(() => window.__slides.push(document.documentElement.dataset.slide)).observe(document.documentElement, { attributes: true, attributeFilter: ['data-slide'] }); });
	await page.getByTestId('view-tab-dashboard').click();
	await page.waitForFunction(() => !document.startViewTransition || window.__slides.includes('forward'));
	await page.getByTestId('view-tab-dashboard_copy').click();
	await page.waitForFunction(() => !document.startViewTransition || window.__slides.includes('back'));
	await page.waitForFunction(() => !document.documentElement.dataset.slide); // and it is over again
	await page.emulateMedia({ reducedMotion: 'reduce' });
	await page.getByTestId('view-tab-dashboard').click(); // (and with less motion it just goes)
	assert.equal(await page.evaluate(() => document.documentElement.dataset.slide ?? null), null);
	await page.getByTestId('view-tab-dashboard_copy').click();
	page.once('dialog', (d) => d.accept());
	await page.getByTestId('view-delete').click();
	await page.getByTestId('view-tab-dashboard_copy').waitFor({ state: 'detached' });
	await page.getByTestId('new-view').click();
	await page.getByTestId('name-input').fill('Empty one');
	await page.getByTestId('name-save').click();
	await page.getByTestId('view-tab-empty_one').waitFor();
	await openPicker();
	await openGroup('scope');
	await drag(page.getByTestId('add-oscilloscope-scope'), page.getByTestId('no-devices'));
	await page.locator('[data-testid^="pane-"]').waitFor();
	// the edges of the layout exist only while a drag is going on, and a drag starts when the mouse has moved: by hand, not with dragTo
	const dragToEdge = async (source, side) => {
		await source.scrollIntoViewIfNeeded();
		const from = await source.boundingBox();
		await page.mouse.move(from.x + 10, from.y + 10);
		await page.mouse.down();
		await page.mouse.move(from.x - 30, from.y + 10, { steps: 5 });
		const all = await page.evaluate(() => {
			const boxes = [...document.querySelectorAll('[data-testid^="pane-"]')].map((e) => e.getBoundingClientRect());
			return { left: Math.min(...boxes.map((b) => b.left)), right: Math.max(...boxes.map((b) => b.right)), top: Math.min(...boxes.map((b) => b.top)), bottom: Math.max(...boxes.map((b) => b.bottom)) };
		});
		const point = { left: [all.left + 8, (all.top + all.bottom) / 2], right: [all.right - 8, (all.top + all.bottom) / 2], top: [(all.left + all.right) / 2, all.top + 8], bottom: [(all.left + all.right) / 2, all.bottom - 8] }[side];
		await page.mouse.move(point[0], point[1], { steps: 10 });
		await page.getByTestId(`edge-${side}`).waitFor();
		await page.mouse.up();
	};
	const emptyFile = path.join(dir, 'workspace/views/empty_one.json');
	const emptyView = async (check, what) => {
		for (let i = 0; i < 100; i++) {
			try {
				const v = flatten(JSON.parse(fs.readFileSync(emptyFile, 'utf8')));
				if (check(v)) return v;
			} catch {
				/* not written yet */
			}
			await new Promise((r) => setTimeout(r, 100));
		}
		throw new Error(`view empty_one never showed: ${what}`);
	};
	await dragToEdge(page.getByTestId('add-device_card'), 'bottom'); // along the bottom: a second pane below the first (asks for the device)
	await page.getByTestId('pick-device').selectOption('pressure');
	await page.getByTestId('pick-add').click();
	await emptyView((v) => v.root?.kind === 'split' && v.root.dir === 'column' && v.root.children.length === 2, 'two panes above each other');
	await openPicker();
	await dragToEdge(page.getByTestId('add-device_card'), 'right'); // along the whole right side: one tall pane next to both
	await page.getByTestId('pick-device').selectOption('rf');
	await page.getByTestId('pick-add').click();
	const tall = await emptyView((v) => v.root?.kind === 'split' && v.root.dir === 'row', 'a pane along the whole right side');
	assert.equal(tall.root.children.length, 2);
	assert.equal(tall.root.children[0].kind, 'split'); // the two stacked panes stay together
	assert.equal(tall.root.children[1].kind, 'main');
	assert.equal(tall.root.children[1].widget.device, 'rf');

	// with an area on the right, the bottom edge is still the bottom of the whole layout: a new area spanning the full width
	await openPicker();
	await openGroup('pressure');
	await dragToEdge(page.getByTestId('add-pressure-pressure-0'), 'right'); // a compact widget: an area along the right side
	await emptyView((v) => v.strip.length === 1, 'an area on the right');
	await openPicker();
	await openGroup('pressure');
	const stripPreview = page.getByTestId('add-pressure-pressure-1');
	await stripPreview.scrollIntoViewIfNeeded();
	const sb = await stripPreview.boundingBox();
	await page.mouse.move(sb.x + 10, sb.y + 10);
	await page.mouse.down();
	await page.mouse.move(sb.x - 30, sb.y + 10, { steps: 5 });
	const rightArea = await page.getByTestId('area').first().boundingBox(); // the area is at the very bottom of the layout, too
	await page.mouse.move(rightArea.x + rightArea.width / 2, rightArea.y + rightArea.height - 5, { steps: 10 });
	await page.getByTestId('edge-bottom').waitFor();
	await page.mouse.up();
	const spanning = await emptyView((v) => v.root?.kind === 'split' && v.root.dir === 'column' && v.root.children.at(-1).kind === 'area', 'an area below everything');
	assert.deepEqual(spanning.root.children.at(-1).widgets.map((w) => w.props.channel), [1]);
	assert.equal(spanning.strip.length, 2); // the one on the right is still there
	ok('drag to an edge of the layout puts the widget along the whole side (A over B becomes A | C over B | C)');
	page.once('dialog', (d) => d.accept());
	await page.getByTestId('view-delete').click();
	await page.getByTestId('view-tab-empty_one').waitFor({ state: 'detached' });
	await closePicker();
	await page.getByTestId('view-tab-dashboard').click();
	ok('views: duplicate, rename, reorder, delete; an empty view takes a dragged widget');
	await page.getByTestId('edit-toggle').click(); // Done

	// a hand edit of the file reaches the open page; a missing device gives a placeholder
	view = readView();
	firstArea(view).widgets.push({ id: 'w_gone', type: 'summary', device: 'no_such_device' });
	fs.writeFileSync(viewFile, JSON.stringify(view));
	await page.getByTestId('placeholder-w_gone').waitFor();
	assert.match(await text('placeholder-w_gone'), /does not exist/);
	ok('a changed view file reaches the page; a missing device shows a placeholder');

	if (process.env.E2E_SCREENSHOT) await page.screenshot({ path: process.env.E2E_SCREENSHOT });
	// a page that asks for things while the connection is still being made waits instead of showing a transport error
	await page.getByTestId('nav-devices').click();
	await page.waitForURL(/\/devices$/); // (the page slides in: the address changes with the next frame)
	await page.reload();
	await page.getByTestId('row-pressure').waitFor();
	await page.waitForTimeout(500);
	assert.equal(await page.getByRole('alert').count(), 0, 'no error is shown on the Devices page after a reload');
	await page.getByTestId('nav-dashboard').click();
	ok('a reload of the Devices page shows no error');

	// procedures: a form from the signature, progress, pause, abort with cleanup, history
	fs.mkdirSync(path.join(dir, 'workspace/procedures'), { recursive: true });
	fs.writeFileSync(
		path.join(dir, 'workspace/procedures/measure.py'),
		`from laborchestra import procedure


@procedure(devices=["pressure"], title="Measure")
async def measure(lab, steps: int = 3, pause_s: float = 0.4, levels: list[float] = [0.01]):
    """Sets the fore-vacuum gauge to a few values.

    Args:
        steps: how many values
    """
    try:
        for i in lab.progress(steps, "steps"):
            await lab.pressure.fore_vacuum.set_pressure(0.01 * (i + 1))
            await lab.sleep(pause_s)
        lab.set_status("all values set")
        return {"steps": steps, "levels": levels}
    finally:
        await lab.pressure.fore_vacuum.set_pressure(0.037)  # back to what it was
`,
	);
	await page.getByTestId('nav-procedures').click();
	await page.getByTestId('procedure-measure').waitFor();
	assert.match(await text('procedure-measure'), /Sets the fore-vacuum gauge/);
	await page.getByTestId('run-measure').click();
	const runDialog = page.getByTestId('run-dialog');
	await runDialog.getByTestId('param-steps').fill('many');
	await runDialog.getByTestId('start-run').click();
	await runDialog.getByText(/steps must be a number/).waitFor(); // checked before anything starts
	await runDialog.getByTestId('param-steps').fill('4');
	await runDialog.getByTestId('param-levels').fill('0.5, 1.5');
	await runDialog.getByTestId('start-run').click();
	await runDialog.waitFor({ state: 'detached' });
	await page.getByTestId('run-indicator').waitFor(); // the header says that something is running, on every page
	await page.waitForFunction(() => /\d of 4 steps/.test(document.querySelector('[data-testid="run-progress-text"]')?.textContent ?? ''));
	await page.getByTestId('pause-run').click();
	await page.waitForFunction(() => document.querySelector('[data-testid="run-status"]')?.textContent === 'paused');
	await page.getByTestId('pause-run').click(); // resume
	await page.waitForFunction(() => document.querySelector('[data-testid="run-status"]')?.textContent === 'finished', null, { timeout: 30000 });
	assert.match(await text('run-progress-text'), /4 of 4 steps/);
	assert.match(await text('run-result'), /"steps": 4/);
	assert.match(await text('run-message'), /all values set/);
	assert.equal(await page.getByTestId('run-indicator').count(), 0);
	ok('procedures: form from the signature, progress, pause and resume, result');

	await page.getByTestId('run-measure').click();
	await runDialog.getByTestId('param-steps').fill('50');
	await runDialog.getByTestId('start-run').click();
	await runDialog.waitFor({ state: 'detached' });
	await page.waitForFunction(() => /[1-9] of 50/.test(document.querySelector('[data-testid="run-progress-text"]')?.textContent ?? ''));
	assert.notEqual(script("print(lab.pressure.state['channels'][0]['pressure'])"), '0.037'); // the procedure is turning the value
	await page.getByTestId('run-measure').click(); // a second run needs the same device
	await runDialog.getByTestId('start-run').click();
	await runDialog.getByTestId('dialog-error').waitFor();
	assert.match(await text('dialog-error'), /reserved by the run/);
	await runDialog.getByRole('button', { name: 'Cancel' }).click();
	page.once('dialog', (d) => d.accept());
	await page.getByTestId('abort-run').click();
	await page.waitForFunction(() => document.querySelector('[data-testid="run-status"]')?.textContent === 'aborted', null, { timeout: 30000 });
	assert.equal(script("print(lab.pressure.state['channels'][0]['pressure'])"), '0.037'); // its finally block put the value back
	assert.equal(await page.locator('[data-testid^="history-"]').count(), 3); // two runs here and the timed recording from the dashboard
	ok('procedures: a device is reserved while a run goes; an abort runs the cleanup; history');

	// "New procedure": a parameter scan for one action of a running device, written from a template and listed at once
	await page.getByTestId('new-procedure').click();
	await page.getByTestId('procedure-template-parameter_scan').check();
	await page.getByTestId('new-procedure-device').selectOption('pressure');
	assert.equal(await page.getByTestId('new-procedure-action').inputValue(), 'set_pressure'); // a set_ action is preferred
	await page.getByTestId('new-procedure-name').fill('pressure_scan');
	await page.getByTestId('create-procedure').click();
	await page.getByTestId('new-procedure-done').waitFor();
	const scanFile = fs.readFileSync(path.join(dir, 'workspace/procedures/pressure_scan.py'), 'utf8');
	assert.ok(scanFile.includes('await lab.pressure.channels[channel].set_pressure(value)') && scanFile.includes('before = lab.pressure.channels[channel].state["pressure"]'));
	await page.getByTestId('new-procedure-dialog').getByRole('button', { name: 'Done' }).click();
	await page.getByTestId('procedure-pressure_scan').waitFor();
	ok('new procedure: a parameter scan for a chosen action, listed at once');

	// lab.report: what a run reports pops up (on every page) and is kept with the run
	fs.writeFileSync(path.join(dir, 'workspace/procedures/occupation.py'), `from laborchestra import procedure
import base64
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAEAAAAAgCAIAAAAt/+nTAAAAJklEQVR4nO3OMQEAAAgDoNm/9Cr4CBQgLWlTcrqysrKysrKysrJyYwAkxwH/7cJ8UQAAAABJRU5ErkJggg==")
@procedure()
async def occupation(lab):
    lab.report("Ground-state occupation: 0.82")
    lab.report(PNG, title="Overview")
`);
	await page.getByTestId('procedure-occupation').waitFor();
	const reportingRun = script("print(lab.start_procedure('occupation')['id'])");
	const popup = page.getByTestId(`report-popup-${reportingRun}`);
	await popup.getByTestId('report-popup-entry-1-image').waitFor();
	assert.match(await popup.textContent(), /Ground-state occupation: 0\.82.*Overview/s);
	await popup.getByTestId('report-popup-open').click();
	await page.getByTestId('run-reports').waitFor();
	await page.getByTestId('run-report-1-image').waitFor();
	assert.equal(await popup.count(), 0);
	ok('reports: a run reports a message and a picture; they pop up, and Open shows the run with them');

	// tags: the # of the record bar (the header's, or the recording widget's if the view has one) tags the next recordings and suggests what was used
	await page.getByTestId('nav-dashboard').click();
	const tagsButton = page.locator('[data-testid="recording-tags"], [data-testid="header-recording-tags"]').first();
	await tagsButton.waitFor();
	const bar = (await tagsButton.getAttribute('data-testid')).startsWith('header-') ? 'header-' : '';
	script("lab.start_recording('tagged before', {'measurement': 'background'}); lab.stop_recording()");
	await tagsButton.click();
	await page.getByTestId('tag-key-input').fill('measurement');
	await page.waitForFunction(() => [...document.querySelectorAll('[data-testid="tags-panel"] datalist option')].some((o) => o.value === 'background'));
	await page.getByTestId('tag-value-input').fill('ground_state');
	await page.getByTestId('tag-add').click();
	await page.getByTestId('tag-key-input').fill('expected_peak_khz');
	await page.getByTestId('tag-value-input').fill('42.5');
	await page.getByTestId('tag-value-input').press('Enter');
	await page.keyboard.press('Escape');
	assert.equal(await tagsButton.getAttribute('aria-pressed'), 'true');
	await page.getByTestId(`${bar}recording-name`).fill('tagged now');
	await page.getByTestId(`${bar}record-start`).click();
	await page.getByTestId(`${bar}record-stop`).waitFor();
	assert.deepEqual(JSON.parse(script("import json; print(json.dumps(lab.get_recording().get('tags')))")), { measurement: 'ground_state', expected_peak_khz: 42.5 });
	await page.getByTestId(`${bar}record-stop`).click();
	await page.getByTestId(`${bar}record-start`).waitFor();
	await tagsButton.click();
	await page.getByTestId('tags-clear').click(); // later steps record without tags
	await page.keyboard.press('Escape');
	assert.equal(await tagsButton.getAttribute('aria-pressed'), 'false');
	await page.getByTestId('nav-procedures').click(); // back where the next steps start
	ok('tags: set with the #, suggested from earlier recordings, sent with the recording');

	// presets: saved from the run form, started with one click from the page and from a widget on a dashboard; timed recordings ship with some
	await page.getByTestId('procedure-timed_recording').getByTestId('preset-record_5_min').waitFor();
	await page.getByTestId('run-measure').click();
	await runDialog.getByTestId('param-steps').fill('2');
	await runDialog.getByTestId('save-as-preset').click();
	await runDialog.getByTestId('preset-title').fill('Two quick steps');
	await runDialog.getByTestId('preset-save').click();
	await runDialog.getByTestId('preset-saved').waitFor();
	await runDialog.getByRole('button', { name: 'Close', exact: true }).click();
	await page.getByTestId('procedure-measure').getByTestId('preset-two_quick_steps').waitFor();
	assert.deepEqual(JSON.parse(fs.readFileSync(path.join(dir, 'workspace/presets.json'), 'utf8')).presets.two_quick_steps, { title: 'Two quick steps', procedure: 'measure', params: { steps: 2 } }); // defaults are left to the procedure
	await page.getByTestId('nav-dashboard').click();
	await page.getByTestId('edit-toggle').click();
	await openPicker();
	await openGroup('procedures');
	await page.getByTestId('add-procedure-measure').click();
	await closePicker();
	await page.getByTestId('edit-toggle').click(); // Done
	const presetWidget = page.getByTestId('procedure-widget-measure');
	await presetWidget.getByText('Two quick steps').waitFor();
	await presetWidget.getByTestId('preset-run').click();
	await presetWidget.getByTestId('preset-progress').waitFor();
	await presetWidget.getByTestId('preset-run').waitFor({ timeout: 60000 }); // the button is back when the run is over
	assert.ok(script("print([(r['preset'], r['status'], r['params']) for r in lab.list_runs() if r['preset'] == 'two_quick_steps'])").includes("'finished', {'steps': 2}"));
	// the arrow beside Run: the presets of the procedure (a click starts one), and the form for changing the parameters
	await presetWidget.getByTestId('preset-menu').click();
	await page.getByTestId('preset-pick-two_quick_steps').waitFor();
	await shot('procedure-menu');
	await page.getByTestId('preset-form').click();
	await page.getByTestId('run-dialog').waitFor();
	assert.ok(await page.getByTestId('run-dialog').getByText('Two quick steps').count() > 0, 'the form starts with the preset');
	await page.keyboard.press('Escape');
	await page.getByTestId('run-dialog').waitFor({ state: 'detached' });
	await presetWidget.getByTestId('preset-menu').click();
	await page.keyboard.press('Escape');
	await page.getByTestId('preset-pick-two_quick_steps').waitFor({ state: 'detached' });
	await page.getByTestId('edit-toggle').click();
	const presetCell = page.locator('[data-testid^="area-"]').filter({ has: page.getByTestId('procedure-widget-measure') });
	await presetCell.hover();
	await presetCell.getByLabel('Remove widget').click();
	await page.getByTestId('procedure-widget-measure').waitFor({ state: 'detached' });
	await page.getByTestId('edit-toggle').click();
	ok('presets: saved from the run form, started from a widget that shows the progress');

	// background services: their own section, kept off the dashboards, a warning in the header when one fails
	await page.getByTestId('nav-devices').click();
	await page.getByTestId('new-service').click();
	await page.getByTestId('template-uploader').check();
	await page.getByTestId('new-device-name').fill('gauge_upload');
	assert.equal(await page.getByTestId('new-device-connection').count(), 0); // no connection: it is not an instrument
	await page.getByTestId('create-device').click();
	await page.getByTestId('new-device-done').waitFor();
	assert.match(await text('new-device-path'), /services[\\/]gauge_upload\.py$/);
	await page.getByTestId('new-device-dialog').getByRole('button', { name: 'Done' }).click();
	await waitText('row-status-gauge_upload', 'ready');
	assert.equal(await page.getByTestId('services').getByTestId('row-gauge_upload').count(), 1); // in the services section ...
	assert.equal(await page.getByTestId('row-gauge_upload').count(), 1); // ... and nowhere else
	assert.equal(devicesFile().gauge_upload.file, 'services/gauge_upload.py');
	await page.getByTestId('nav-dashboard').click();
	await page.getByTestId('edit-toggle').click();
	await openPicker();
	assert.equal(await page.getByTestId('picker').getByText('gauge_upload').count(), 0); // not offered with the instruments
	await page.getByTestId('add-summary').click();
	assert.equal(await page.getByTestId('pick-device').locator('option[value="gauge_upload"]').textContent(), 'gauge_upload (service)'); // but it can be chosen for a widget
	await closePicker();
	await page.getByTestId('edit-toggle').click();

	fs.mkdirSync(path.join(dir, 'workspace/services'), { recursive: true });
	fs.writeFileSync(path.join(dir, 'workspace/services/crashing.py'), 'from laborchestra import Service\n\n\nclass Crashing(Service):\n    def connect(self):\n        raise RuntimeError("cannot start")\n');
	script("lab.add_device('crashing', file='services/crashing.py')");
	await page.getByTestId('service-warning').waitFor();
	assert.match(await text('service-warning'), /crashing is not working/);
	await page.getByTestId('service-warning').click(); // takes you to where it can be dealt with
	await page.getByTestId('services').getByTestId('row-crashing').waitFor();
	// "Copy for AI": the error with what failed, the file to check and the recent log, ready to paste into a coding agent
	await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
	await page.getByTestId('copy-ai-crashing').click();
	await page.waitForFunction(() => document.querySelector('[data-testid="copy-ai-crashing"]')?.textContent?.includes('Copied'));
	const forAi = await page.evaluate(() => navigator.clipboard.readText());
	assert.match(forAi, /^The service crashing (is (error|failed|starting|restarting)|failed and is starting again)/);
	assert.match(forAi, /- file: services\/crashing\.py/);
	assert.match(forAi, /RuntimeError: cannot start/);
	assert.match(forAi, /`laborchestra check services\/crashing\.py`/);
	ok('copy for AI: a failing service\'s error with its file and log');
	page.once('dialog', (d) => d.accept());
	await rowMenu('crashing', 'remove-crashing');
	await page.getByTestId('service-warning').waitFor({ state: 'detached' });
	page.once('dialog', (d) => d.accept());
	await rowMenu('gauge_upload', 'remove-gauge_upload');
	await page.getByTestId('row-gauge_upload').waitFor({ state: 'detached' });
	ok('background services: own section, off the dashboards, a warning in the header when one fails');

	// network access: the panel says what another computer needs, and the dashboard works over the encrypted address
	await page.getByTestId('nav-settings').click();
	await page.getByTestId('settings-tab-access').click();
	assert.equal(await text('network-urls'), networkUrl);
	const fingerprint = (await text('network-fingerprint')).trim();
	assert.match(fingerprint, /^([0-9A-F]{2}:){31}[0-9A-F]{2}$/);
	assert.ok((await text('network-trust')).includes(`--url ${networkUrl} --fingerprint ${fingerprint}`));
	const certificate = await (await fetch(`${url}${await page.getByTestId('network-download').getAttribute('href')}`)).text();
	assert.match(certificate, /^-----BEGIN CERTIFICATE-----/);
	assert.equal(await page.getByTestId('network-warning').count(), 0);
	// (this test's browser does not trust the certificate; what is looked at here is that page, hubs and the origin check work over https)
	const elsewhere = await (await browser.newContext({ ignoreHTTPSErrors: true })).newPage();
	const sockets = [];
	elsewhere.on('websocket', (socket) => sockets.push(socket.url()));
	await elsewhere.goto(`${networkUrl}/#token=${PASSPHRASE}`);
	await elsewhere.getByTestId('edit-toggle').waitFor();
	await elsewhere.getByTestId('nav-devices').click();
	await elsewhere.getByTestId('row-pressure').waitFor();
	assert.ok(sockets.some((s) => s.startsWith(`wss://localhost:${networkPort}/hub/control`)), sockets.join(' '));
	await elsewhere.context().close();
	ok('network access: address, fingerprint and certificate for other computers; the dashboard works over https');

	// the version is somewhere to be read: on the About tab of the settings and in the tooltip of the logo
	const wanted = (await import('node:fs')).readFileSync(new URL('../../server/Directory.Build.props', import.meta.url), 'utf8').match(/<Version>([^<]+)<\/Version>/)[1];
	await page.getByTestId('nav-settings').click();
	await page.getByTestId('settings-tab-about').click();
	assert.equal(await text('version'), `LabOrchestra ${wanted}`);
	assert.equal(await page.getByTestId('nav-logo').getAttribute('title'), `LabOrchestra ${wanted}: the first dashboard`);
	// feedback: two links that open a page with the version filled in; nothing is sent from the dashboard
	await page.getByTestId('feedback').click();
	const issueLink = await page.getByTestId('feedback-github').getAttribute('href');
	const formLink = await page.getByTestId('feedback-form').getAttribute('href');
	assert.ok(issueLink.startsWith('https://github.com/stephtr/LabOrchestra/issues/new?') && new URL(issueLink).searchParams.get('body').includes(`LabOrchestra ${wanted}`), issueLink);
	assert.ok(formLink.startsWith('https://laborchestra.com/?') && formLink.includes(`version=${wanted}`) && formLink.endsWith('#contact'), formLink);
	await page.keyboard.press('Escape');
	ok('feedback: a GitHub issue and the website form, both with the version, nothing sent');

	// a newer version: the tray app (here: this test, in its place) tells the server, and every dashboard says so until it is taken back
	assert.equal(await page.getByTestId('update-notice').count(), 0);
	const tellUpdate = async (version, notes) => {
		const answer = await fetch(`${url}/api/update-notice`, { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${PASSPHRASE}` }, body: JSON.stringify({ version, notes }) });
		assert.equal(answer.status, 200, await answer.text());
	};
	await tellUpdate('9.8.7', '- cameras\n- <img src=x onerror=alert(1)>');
	await page.getByTestId('update-notice').waitFor();
	assert.equal(await text('update-notice'), 'Version 9.8.7 available');
	await page.getByTestId('update-notice').click();
	assert.equal(await page.getByTestId('update-notes').textContent(), 'cameras<img src=x onerror=alert(1)>'); // two items, the markup as text
	assert.equal(await page.getByTestId('update-notes').locator('img').count(), 0);
	await page.getByTestId('update-dialog').getByRole('button', { name: 'Close', exact: true }).click();
	await page.reload();
	await page.getByTestId('update-notice').waitFor(); // asked for, not only announced
	await tellUpdate(null, null);
	await page.getByTestId('update-notice').waitFor({ state: 'detached' });
	ok('update notice: shown on every page with its notes as plain text, gone when taken back');

	// AI access: off by default; one click sets up an AI client on this computer; a command for another computer; the server holds the line
	await page.getByTestId('nav-settings').click();
	await page.getByTestId('settings-tab-access').click();
	const mcpCall = async (token, method = 'tools/list') => fetch(`${url}/mcp`, { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` }, body: JSON.stringify({ jsonrpc: '2.0', id: 1, method }) });
	await page.getByTestId('ai-access').waitFor();
	assert.equal(await page.getByTestId('ai-mode-off').getAttribute('aria-pressed'), 'true'); // nothing is open until it is switched on
	await page.getByTestId('ai-install-claude-desktop').click();
	await page.getByTestId('ai-installed').waitFor();
	const desktopConfig = JSON.parse(fs.readFileSync(path.join(dir, 'claude_desktop_config.json'), 'utf8'));
	const installedToken = desktopConfig.mcpServers.laborchestra.env.LABORCHESTRA_MCP_TOKEN;
	assert.equal((await mcpCall(installedToken)).status, 200); // the token that was written works, and AI access was switched on
	assert.equal(await page.getByTestId('ai-mode-read_only').getAttribute('aria-pressed'), 'true');
	assert.equal((await mcpCall(PASSPHRASE)).status, 403); // the passphrase is not an AI token
	await page.getByTestId('ai-mode-off').click();
	for (let i = 0; i < 50 && (await mcpCall(installedToken)).status === 200; i++) await new Promise((r) => setTimeout(r, 100));
	assert.equal((await mcpCall(installedToken)).status, 403); // switched off again: refused at once
	await page.getByTestId('ai-token-label').fill('Anna’s notebook');
	await page.getByTestId('ai-token-create').click();
	await page.getByTestId('ai-created').waitFor();
	const installer = await text('ai-cmd-installer');
	assert.match(installer, /^uvx --from laborchestra laborchestra mcp install --url https:\/\/localhost:\d+ --token lo_\S+ --bridge uvx$/); // the network address, offered by itself
	assert.match(await text('ai-cmd-trust'), /laborchestra trust --url https:\/\/localhost:\d+ --fingerprint [0-9A-F:]{95}$/);
	await page.getByTestId('ai-address').fill(url);
	assert.match(await text('ai-cmd-claude'), /claude mcp add --transport http --scope user laborchestra http:\/\/127\.0\.0\.1:\d+\/mcp --header "Authorization: Bearer lo_/);
	assert.match(await page.getByTestId('ai-created').textContent(), /only works on this computer/); // the address must be changed for another computer
	await page.getByTestId('ai-address').fill('https://lab-pc:5095');
	assert.match(await text('ai-cmd-installer'), /--url https:\/\/lab-pc:5095 /);
	const connection = (await page.locator('[data-testid^="ai-token-"]').evaluateAll((els) => els.map((e) => e.dataset.testid))).find((id) => /^ai-token-[0-9a-f]+$/.test(id));
	page.once('dialog', (d) => d.accept());
	await page.getByTestId(connection).getByLabel(/^Revoke/).first().click();
	await page.getByTestId(connection).waitFor({ state: 'detached' });
	await page.getByTestId('nav-logo').click(); // the logo leads to the first dashboard, from any page
	await page.getByTestId('edit-toggle').waitFor();
	assert.equal(new URL(page.url()).pathname, '/');
	await page.getByTestId('nav-settings').click();
	await page.getByTestId('settings-tab-data').click();
	ok('AI access: off by default, set up on this computer with one click, a command for another computer, revoke');

	await page.getByTestId('event-log').waitFor();
	await page.waitForFunction(() => /\d (MB|GB)/.test(document.querySelector('[data-testid="event-log-used"]')?.textContent ?? ''));
	assert.match(await text('event-log-used'), /^\d+(\.\d)? (MB|GB)$/);
	assert.match(await text('logs-size'), /^\d+(\.\d)? (MB|GB)$/);
	assert.match(await text('event-log-retention'), /Actions and status changes are kept for 90 days/);
	assert.equal(await page.getByTestId('event-log-limit').inputValue(), '1 GB');
	assert.equal(await text('event-log-of'), '1 GB'); // the limit is shown the same way in the field and next to the size
	assert.equal(await page.getByTestId('history-days').inputValue(), '30');
	assert.match(await text('logs-retention'), /older than 30 days are deleted/);
	assert.equal(await page.getByTestId('logs-block').getByRole('textbox').count() + await page.getByTestId('logs-block').locator('input').count(), 0); // the log files have no setting
	assert.equal(await page.getByTestId('event-log-save').isDisabled(), true); // nothing changed yet
	await page.getByTestId('event-log-limit').fill('50 MB');
	assert.equal(await page.getByTestId('event-log-save').isDisabled(), true); // too small: below the least the server takes
	await page.getByTestId('history-days').fill('0');
	assert.equal(await page.getByTestId('event-log-save').isDisabled(), true); // 0 days: not a history
	await page.getByTestId('history-days').fill('14');
	await page.getByTestId('event-log-limit').fill('500 M');
	await page.getByTestId('event-log-save').click();
	await page.getByTestId('event-log-confirm').waitFor(); // fewer days of history delete at once: asked first
	assert.match(await text('event-log-confirm'), /older than 14 days is deleted now/);
	await page.getByTestId('event-log-confirm-cancel').click();
	await page.getByTestId('event-log-confirm').waitFor({ state: 'detached' });
	assert.equal(await page.getByTestId('event-log-save').isDisabled(), false); // nothing was saved
	await page.getByTestId('event-log-save').click();
	await page.getByTestId('event-log-confirm-save').click();
	await page.waitForFunction(() => document.querySelector('[data-testid="event-log-save"]')?.disabled === true);
	assert.equal(await text('event-log-of'), '500 MB');
	await page.reload();
	await page.getByTestId('event-log-limit').waitFor();
	await page.waitForFunction(() => document.querySelector('[data-testid="event-log-limit"]')?.value === '500 MB' && document.querySelector('[data-testid="history-days"]')?.value === '14');
	await page.getByTestId('event-log-limit').fill('1GB');
	await page.getByTestId('history-days').fill('30');
	await page.getByTestId('event-log-save').click();
	await page.waitForFunction(() => document.querySelector('[data-testid="event-log-save"]')?.disabled === true);
	ok('event log: sizes of the event log and of the log files, the limit changed and kept');

	// the settings page: tabs with an address of their own (a reload stays on the tab), the gear shows where we are, and the Devices page has only devices
	await page.getByTestId('settings-tab-python').click();
	assert.equal(new URL(page.url()).pathname, '/settings/python');
	await page.reload();
	await page.getByTestId('environments').waitFor();
	assert.equal(await page.getByTestId('settings-tab-python').getAttribute('aria-selected'), 'true');
	assert.equal(await page.getByTestId('nav-settings').getAttribute('aria-current'), 'page');
	assert.equal(await page.getByTestId('nav-devices').getAttribute('aria-current'), null);
	await page.goto(`${url}/settings/nothing`);
	await page.getByTestId('recordings-folder').waitFor(); // an unknown tab is the first
	await page.getByTestId('nav-devices').click();
	await page.getByTestId('services').waitFor();
	for (const id of ['recordings-folder', 'event-log', 'network-access', 'ai-access', 'secrets', 'environments']) assert.equal(await page.getByTestId(id).count(), 0, `${id} is a setting, not on the Devices page`);
	ok('settings page: tabs with their own addresses, the gear marks the page, the Devices page has only devices and services');
	await page.getByTestId('nav-dashboard').click();

	// the theme switch in the menu of the gear: forced dark or light, kept after a reload, back to the system's
	const scheme = () => page.evaluate(() => document.documentElement.style.colorScheme);
	for (const [id, expected] of [['dark', 'dark'], ['light', 'light'], ['system', 'light dark']]) {
		await page.getByTestId('account-menu').click();
		await page.getByTestId(`theme-${id}`).click();
		assert.equal(await scheme(), expected);
		await page.keyboard.press('Escape');
		if (id !== 'system') {
			await page.reload();
			await page.getByTestId('nav-settings').waitFor();
			assert.equal(await scheme(), expected, 'the choice is kept after a reload');
		}
	}
	ok('theme: dark, light and the system setting from the menu of the gear, kept after a reload');

	// things that appear and go move: they pass sizes in between (the edit controls of the toolbar, the panel), and the pages slide
	const sampled = (open) => page.evaluate(async (click) => {
		const sizes = [];
		const grid = () => document.querySelector(click.watch)?.closest('[data-reveal]');
		document.querySelector(click.button).click();
		const start = performance.now();
		await new Promise((done) => {
			const tick = () => {
				sizes.push(Math.round(grid()?.getBoundingClientRect().width ?? 0));
				if (performance.now() - start < 700) requestAnimationFrame(tick); else done();
			};
			tick();
		});
		return sizes;
	}, open);
	const between = async (sizes, what) => {
		const top = Math.max(...sizes);
		assert.ok(top > 100, `${what}: it came: ${sizes.join(' ')}`);
		assert.ok(sizes.some((s) => s > 8 && s < top - 8), `${what}: it grew, it did not jump: ${sizes.join(' ')}`);
	};
	assert.equal(await page.getByTestId('edit-toggle').getAttribute('aria-pressed'), 'false');
	// asked for less motion: the controls are there at once, nothing is half grown
	const stages = await page.evaluate(async () => {
		const seen = new Set();
		const watch = new MutationObserver(() => document.querySelectorAll('[data-reveal]').forEach((r) => seen.add(r.dataset.reveal)));
		watch.observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['data-reveal'] });
		document.querySelector('[data-testid=edit-toggle]').click();
		await new Promise((done) => setTimeout(done, 500));
		document.querySelector('[data-testid=edit-toggle]').click();
		await new Promise((done) => setTimeout(done, 500));
		watch.disconnect();
		return [...seen];
	});
	assert.ok(!stages.includes('moving') && !stages.includes('closed'), `without motion nothing moves: ${stages}`);
	await page.emulateMedia({ reducedMotion: 'no-preference' });
	await page.waitForTimeout(100);
	await between(await sampled({ button: '[data-testid=edit-toggle]', watch: '[data-testid=add-widget]' }), 'the edit controls of the toolbar');
	await page.getByTestId('add-widget').waitFor();
	await page.waitForTimeout(400);
	await between(await sampled({ button: '[data-testid=add-widget]', watch: '[data-testid=picker]' }), 'the panel');
	await page.waitForTimeout(400);
	await closePicker();
	await page.getByTestId('edit-toggle').click(); // Done
	await page.getByTestId('add-widget').waitFor({ state: 'detached' });
	await page.evaluate(() => {
		window.__slides = [];
		new MutationObserver(() => { const s = document.documentElement.dataset.slide; if (s) window.__slides.push(s); }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-slide'] });
	});
	for (const page_ of ['procedures', 'devices', 'procedures', 'dashboard']) {
		await page.getByTestId(`nav-${page_}`).click();
		await page.waitForTimeout(500);
	}
	assert.deepEqual(await page.evaluate(() => window.__slides), ['forward', 'forward', 'back', 'back'], 'the pages slide in the direction of the navigation bar');
	await page.emulateMedia({ reducedMotion: 'reduce' });
	if (process.env.E2E_SHOTS) { // a picture in the middle of the panel opening
		await page.getByTestId('edit-toggle').click();
		await page.waitForTimeout(500);
		await page.emulateMedia({ reducedMotion: 'no-preference' });
		await page.getByTestId('add-widget').click();
		await page.waitForTimeout(110);
		await shot('panel-opening');
		await page.waitForTimeout(500);
		await page.emulateMedia({ reducedMotion: 'reduce' });
		await closePicker();
		await page.getByTestId('edit-toggle').click();
		await page.getByTestId('add-widget').waitFor({ state: 'detached' });
	}
	ok('animations: the toolbar and the panel grow, the pages slide, the drop indicator moves');

	// a trace widget: the history of a state field, from the server's own history
	await page.getByTestId('edit-toggle').click();
	await openPicker();
	// the panel: what fits any device first, the groups closed until they are opened (or a search finds something in them)
	await page.getByTestId('generic-widgets').waitFor();
	assert.equal(await page.getByTestId('group-pressure').getAttribute('aria-expanded'), 'false');
	assert.equal(await page.getByTestId('group-server').getAttribute('aria-expanded'), 'true');
	assert.equal(await page.getByTestId('add-pressure-pressure-1').count(), 0, 'a closed group shows none of its entries');
	assert.ok(await page.evaluate(() => !!(document.querySelector('[data-testid="generic-widgets"]').compareDocumentPosition(document.querySelector('[data-testid="group-pressure"]')) & Node.DOCUMENT_POSITION_FOLLOWING)), 'the widgets for any device come first');
	await page.getByLabel('Search widgets').fill('pressure');
	await page.getByTestId('add-pressure-pressure-1').waitFor(); // the search opened the group
	await page.getByLabel('Search widgets').fill('');
	await page.getByTestId('add-pressure-pressure-1').waitFor({ state: 'detached' });
	if (process.env.E2E_SHOTS) {
		await page.setViewportSize({ width: 1280, height: 1100 }); // the whole list at once
		await page.waitForTimeout(500);
		await shot('picker-list');
		await openGroup('pressure');
		await openGroup('scope');
		await page.waitForTimeout(500);
		await shot('picker-open');
		await page.setViewportSize({ width: 1280, height: 720 });
	}
	ok('the panel: widgets for any device first, groups that open and close, a search that opens them');
	await page.getByTestId('add-trace').click();
	await page.getByTestId('setup-placeholder').waitFor(); // where it will be, while it is being set up
	if (process.env.E2E_SHOTS) await page.waitForTimeout(800);
	await shot('picker-setup');
	const stored = () => fs.readFileSync(path.join(dir, 'workspace/views/dashboard.json'), 'utf8');
	assert.ok(!stored().includes('widget-being-set-up'), 'the stand-in is never saved');
	await page.getByTestId('pick-device').selectOption('pressure');
	await page.getByTestId('custom-path').selectOption('channels.1.pressure');
	await page.getByTestId('picker-preview').getByTestId('trace-value-pressure-channels.1.pressure').waitFor(); // the preview is live, too
	assert.equal(await page.getByTestId('setup-placeholder').count(), 1);
	await page.getByTestId('custom-create').click();
	await page.getByTestId('setup-placeholder').waitFor({ state: 'detached' }); // replaced by the widget itself
	await closePicker();
	await page.getByTestId('trace-svg-pressure-channels.1.pressure').waitFor({ timeout: 60000 });
	await page.waitForFunction(() => Number(document.querySelector('[data-testid="trace-svg-pressure-channels.1.pressure"]')?.getAttribute('data-points')) >= 2);
	assert.match(await text("trace-value-pressure-channels.1.pressure"), /\d.* mbar$/); // the live value, with its unit
	assert.match(await text('trace-range-pressure-channels.1.pressure'), /^(± .+ mbar|×\/÷ \S+)$/); // how far the values scatter (in powers of ten beside such a value)
	assert.match(await page.getByTestId('trace-range-pressure-channels.1.pressure').getAttribute('title'), /lowest .*, highest .* mbar/);
	ok('trace widget: the value now, min and max, and the curve from the history');

	// editing ends by itself after a while without activity
	await page.evaluate(() => localStorage.setItem('laborchestra.editIdleMs', '1500'));
	await page.getByTestId('edit-toggle').click(); // Done
	await page.getByTestId('edit-toggle').click(); // Edit again: the timer starts
	await page.getByTestId('add-widget').waitFor();
	await page.waitForFunction(() => document.querySelector('[data-testid="edit-toggle"]')?.getAttribute('aria-pressed') === 'false', null, { timeout: 15000 });
	assert.match(await text('edit-note'), /no activity/);
	await page.getByTestId('add-widget').waitFor({ state: 'detached' }); // (the controls fade away)
	ok('editing ends by itself after a while without activity');

	// recording is at hand in every view: the header's bar, unless the view has a recording widget of its own; never while the layout is edited
	const bars = () => page.evaluate(() => ({ header: !!document.querySelector('[data-testid="header-recording-widget"]'), widget: !!document.querySelector('[data-testid="recording-widget"]') }));
	let seen = await bars();
	assert.ok(seen.header !== seen.widget, `exactly one recording bar: ${JSON.stringify(seen)}`);
	if (seen.widget) {
		// a view without one: a new, empty view
		await page.getByTestId('edit-toggle').click();
		await page.getByTestId('new-view').click();
		await page.getByTestId('name-input').fill('Header bar');
		await page.getByTestId('name-save').click();
		await page.getByTestId('view-tab-header_bar').waitFor();
		await page.getByTestId('edit-toggle').click();
	}
	await page.getByTestId('header-recording-widget').waitFor();
	assert.equal(await page.getByTestId('recording-indicator').count(), 0, 'the bar replaces the indicator');
	await page.getByTestId('header-recording-name').fill('from the header');
	await page.getByTestId('edit-toggle').click();
	await page.getByTestId('header-recording-widget').waitFor({ state: 'detached' });
	await page.getByTestId('edit-toggle').click();
	assert.equal(await page.getByTestId('header-recording-name').inputValue(), 'from the header', 'the typed name stays');
	// it folds up with its room: texts from below 420 px, the name field from below 340 px (and shows everything again when there is room)
	const wasSize = page.viewportSize();
	for (const width of [1600, 1000, 800, 700, 600, 1600]) {
		await page.setViewportSize({ width, height: wasSize.height });
		await page.waitForTimeout(100);
		const fold = await page.evaluate(() => {
			const bar = document.querySelector('[data-testid="header-recording-widget"]');
			const shown = (el) => !!el && el.getClientRects().length > 0; // also hidden when a box around it is
			return { room: bar.parentElement.getBoundingClientRect().width, fits: bar.scrollWidth <= bar.parentElement.clientWidth + 1 && bar.offsetWidth <= bar.parentElement.clientWidth + 1, text: shown(bar.querySelector('[data-testid="header-snapshot"] span')), name: shown(bar.querySelector('[data-testid="header-recording-name"]')) };
		});
		assert.equal(fold.text, fold.room >= 420, `texts at ${JSON.stringify(fold)}`);
		assert.equal(fold.name, fold.room >= 340, `name field at ${JSON.stringify(fold)}`);
		assert.ok(fold.fits, `the bar fits its room: ${JSON.stringify(fold)}`);
	}
	// while recording the stop and delete buttons are wider than Record: the bar still fits at every width
	await page.getByTestId('header-record-start').click();
	await page.getByTestId('header-record-stop').waitFor();
	for (const width of [1600, 1000, 800, 700, 600, 500]) {
		await page.setViewportSize({ width, height: wasSize.height });
		await page.waitForTimeout(100);
		const fold = await page.evaluate(() => {
			const bar = document.querySelector('[data-testid="header-recording-widget"]');
			return { room: bar.parentElement.clientWidth, width: bar.offsetWidth, scroll: bar.scrollWidth };
		});
		assert.ok(fold.width <= fold.room + 1 && fold.scroll <= fold.room + 1, `the recording bar fits its room: ${JSON.stringify(fold)}`);
	}
	await page.getByTestId('header-record-stop').click();
	await page.getByTestId('header-record-start').waitFor();
	await page.setViewportSize(wasSize);
	ok('the header has a recording bar in a view without a recording widget, not while editing');

	// a camera as a small tile; its picture opens in a window that floats over the page (last, so that a camera device cannot disturb the steps before)
	script("lab.add_device('cam', driver='simulated_camera', config={'width': 320, 'height': 240, 'frame_rate': 30}); lab.cam.wait_ready(60)");
	await page.getByTestId('edit-toggle').click();
	await addWidget('camera_window', 'cam');
	await page.getByTestId('edit-toggle').click(); // Done
	const camTile = page.getByTestId('camera-window-cam');
	await camTile.waitFor();
	const camPanel = page.getByTestId('camera-window-panel-cam');
	await page.getByTestId('header-recording-name').fill('for the camera tile');
	await page.getByTestId('header-record-start').click(); // a recording of the server shows on the tile
	await page.waitForFunction(() => /recording/.test(document.querySelector('[data-testid="camera-window-cam"]')?.textContent ?? ''));
	await page.getByTestId('header-record-stop').click();
	await page.waitForFunction(() => !/recording/.test(document.querySelector('[data-testid="camera-window-cam"]')?.textContent ?? ''));
	// the sign of the switch beside Start/Stop: in recordings, or only watched
	const camRec = (v) => page.waitForFunction((v) => document.querySelector('[data-testid="camera-window-record-cam"]')?.getAttribute('data-in-recordings') === v, v);
	await camRec('true');
	script("lab.cam.set_record_data(False)");
	await camRec('false');
	script("lab.cam.set_record_data(True)");
	await camRec('true');
	assert.equal(await camPanel.count(), 0, 'closed until it is asked for: no picture is requested');
	await camTile.click();
	await camPanel.waitFor();
	assert.equal(await camPanel.evaluate((el) => el.parentElement === document.body), true, 'the window is a child of the body');
	await page.waitForFunction(() => (document.querySelector('[data-testid="camera-window-panel-cam"] canvas')?.width ?? 0) > 16);
	// the resize grip works without the pin, and does not count as a click elsewhere
	const camSize = await camPanel.boundingBox();
	await page.mouse.move(camSize.x + camSize.width - 4, camSize.y + camSize.height - 4);
	await page.mouse.down();
	await page.mouse.move(camSize.x + camSize.width + 60, camSize.y + camSize.height + 40, { steps: 6 });
	await page.mouse.up();
	assert.equal(await camPanel.count(), 1, 'resizing a window that is not pinned does not close it');
	assert.ok((await camPanel.boundingBox()).width > camSize.width + 30, 'and it is resized');
	await page.mouse.click(5, 400); // elsewhere: not pinned, so it closes
	await camPanel.waitFor({ state: 'detached' });
	await camTile.click();
	await camPanel.waitFor();
	await page.getByTestId('camera-window-panel-cam-pin').click();
	const camHead = await camPanel.locator('h2').boundingBox();
	const camBefore = await camPanel.boundingBox();
	await page.mouse.move(camHead.x + 4, camHead.y + 4);
	await page.mouse.down();
	await page.mouse.move(camHead.x + 124, camHead.y + 64, { steps: 6 });
	await page.mouse.up();
	await page.mouse.click(5, 400);
	const camMoved = await camPanel.boundingBox(); // pinned: still there, and where it was left
	assert.ok(Math.abs(camMoved.x - (camBefore.x + 120)) < 24 && Math.abs(camMoved.y - (camBefore.y + 60)) < 24, `the title moves the window: ${JSON.stringify([camBefore, camMoved])}`);
	await page.getByTestId('camera-window-panel-cam-fold').click();
	await page.waitForFunction(() => document.querySelector('[data-testid="camera-window-panel-cam"]').offsetHeight < 60);
	assert.equal(await camPanel.locator('canvas').count(), 0, 'folded: no picture is requested');
	await page.getByTestId('camera-window-panel-cam-fold').click();
	await page.waitForFunction(() => document.querySelector('[data-testid="camera-window-panel-cam"] canvas'));
	const camKept = await page.evaluate(() => Object.entries(localStorage).filter(([k]) => k.startsWith('laborchestra.flyout.')).map(([, v]) => JSON.parse(v)));
	assert.ok(camKept.some((k) => k.pinned === true && k.open === true && typeof k.left === 'number' && typeof k.top === 'number'), `it is kept in this browser: ${JSON.stringify(camKept)}`);
	await page.getByTestId('camera-window-panel-cam-close').click();
	await camPanel.waitFor({ state: 'detached' });
	ok('camera window: a small tile opens the picture in a window that is moved, folded and pinned, and kept in this browser');

	// the demo: the same page on simulated instruments in the browser, without a server (?demo; demo/)
	const demo = await (await browser.newContext()).newPage();
	const toServer = [];
	demo.on('request', (r) => /\/(hub|api)\//.test(r.url()) && toServer.push(r.url()));
	await demo.goto(`${url}/?demo&notour`);
	await demo.waitForFunction(() => document.querySelector('[data-testid="connection"]')?.textContent === 'connected');
	await demo.locator('canvas[data-mode="fft"]').first().waitFor(); // the oscilloscope draws frames that the browser made
	await demo.getByTestId('demo-chip').waitFor();
	await demo.getByRole('button', { name: 'Time trace' }).first().click(); // an action changes the state of the simulated scope, which the plot follows
	await demo.locator('canvas[data-mode="time"]').first().waitFor();
	// the settings are the real page, on made-up answers: a change shows at once
	await demo.getByTestId('nav-settings').click();
	await demo.getByTestId('settings-data').waitFor();
	await demo.getByTestId('settings-tab-python').click();
	await demo.getByTestId('settings-python').waitFor();
	// a device is added from a driver that ran simulated on a real server, and appears on the page
	await demo.goto(`${url}/#/devices`);
	await demo.getByTestId('add-device').click();
	const demoDialog = demo.locator('dialog[data-testid="device-dialog"]');
	await chooseDriver(demoDialog, 'driver:scpi_power_supply', 'scpi power supply');
	await demoDialog.getByTestId('field-id').fill('supply');
	await demoDialog.getByTestId('save-device').click();
	await demo.getByTestId('row-supply').waitFor();
	await demo.getByTestId('row-supply').getByText('ready').waitFor();
	// the camera's processed views are made in the browser as well
	await demo.goto(`${url}/`);
	await demo.getByText('Camera test', { exact: true }).first().click();
	await demo.getByTestId('camera-start').first().click();
	await demo.getByTestId('camera-view-differential').click();
	await demo.waitForFunction(() => /^[-\u2212]/.test(document.querySelector('[data-testid="camera-levels"]')?.textContent ?? ''), null, { timeout: 15000 }); // symmetric around zero
	assert.deepEqual(toServer, [], 'the demo asks the server for nothing');
	await demo.context().close();

	// the walkthrough: a welcome card on the first visit, then the steps, each pointing at its part of the page
	const tour = await (await browser.newContext({ viewport: { width: 1360, height: 860 } })).newPage();
	await tour.goto(`${url}/?demo`);
	await tour.getByTestId('tour-card').waitFor();
	assert.equal(await tour.getByTestId('tour-card').getAttribute('data-step'), '0', 'the first visit opens the welcome card');
	await tour.getByTestId('tour-start').click();
	await tour.waitForFunction(() => document.querySelector('[data-testid="tour-card"]')?.getAttribute('data-step') === '1');
	await tour.getByTestId('tour-try').waitFor();
	await tour.getByTestId('tour-next').click(); // the turbo pump: stopping it is what the step suggests, and it notices
	await tour.waitForFunction(() => document.querySelector('[data-testid="tour-card"]')?.getAttribute('data-step') === '2');
	await tour.getByTestId('turbo-turbo-0').click();
	await tour.getByTestId('pump-stop').click();
	await tour.getByTestId('tour-done').waitFor();
	for (let i = 3; i <= 7; i++) { // the rest by Next (a step that notices what was done moves on by itself first: either way the card gets there)
		await tour.waitForFunction((n) => Number(document.querySelector('[data-testid="tour-card"]')?.getAttribute('data-step')) >= n - 1, i);
		const now = Number(await tour.getByTestId('tour-card').getAttribute('data-step'));
		if (now < i) await tour.getByTestId('tour-next').click();
		if (i === 5 || i === 6) { // the tour does not change pages: it points at the header's link, the visitor presses it, and then the step's own target is framed
			await tour.waitForFunction((n) => document.querySelector('[data-testid="tour-card"]')?.getAttribute('data-step') === String(n), i);
			await tour.getByTestId('tour-go').waitFor();
			await tour.getByTestId(i === 5 ? 'nav-devices' : 'nav-dashboard').click();
			await tour.getByTestId('tour-try').waitFor();
		}
	}
	await tour.waitForFunction(() => document.querySelector('[data-testid="tour-card"]')?.getAttribute('data-step') === '7');
	assert.ok(await tour.getByTestId('tour-get').isVisible(), 'the last card says where to get it');
	await tour.getByTestId('tour-finish').click();
	await tour.getByTestId('tour-card').waitFor({ state: 'detached' });
	await tour.getByTestId('demo-tour-start').click(); // and again from the header
	await tour.getByTestId('tour-card').waitFor();
	await tour.keyboard.press('Escape');
	await tour.getByTestId('tour-card').waitFor({ state: 'detached' });
	await tour.context().close();
	ok('demo: the walkthrough opens on the first visit, points at each part, notices what was done, and can be opened again');
	ok('demo: the dashboard runs on simulated instruments in the browser, and asks the server for nothing');

	assert.deepEqual(pageErrors.filter((m) => /Cannot send data|not in the 'Connected'/.test(m)), [], 'no page error about sending while disconnected');
	failed = false;
	console.log('OK');
} catch (e) {
	console.error(e);
	if (process.env.E2E_FAIL_SHOT && failurePage) await failurePage.screenshot({ path: process.env.E2E_FAIL_SHOT }).catch(() => {});
	servers.forEach((s, i) => console.error(`--- log of server ${i + 1} of ${servers.length} ---\n` + s.log()));
} finally {
	await browser?.close();
	server.kill('SIGTERM');
	await new Promise((r) => setTimeout(r, 1500));
	fs.rmSync(dir, { recursive: true, force: true });
	process.exit(failed ? 1 : 0);
}
