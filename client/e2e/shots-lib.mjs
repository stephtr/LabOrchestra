// What the screenshot scripts share: a workspace like the lab's (simulated instruments only), and a server on it.
// Needs the same as the e2e: pnpm build, dotnet build -c Release, the python package in python/.venv.
import { execFileSync, spawn } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const win = process.platform === 'win32';
export const python = process.env.LABORCHESTRA_PYTHON ?? path.join(root, 'python/.venv', win ? 'Scripts/python.exe' : 'bin/python');
const dll = path.join(root, 'server/LabOrchestra.Server/bin/Release/net11.0/LabOrchestra.Server.dll');
export const PASSPHRASE = 'shots';

/** A copy of workspace/ with two services, the committed example view, and English channel names. */
export function demoWorkspace(dir) {
	const ws = path.join(dir, 'workspace');
	fs.cpSync(path.join(root, 'workspace'), ws, { recursive: true, filter: (s) => !s.includes('__pycache__') });
	const devices = JSON.parse(fs.readFileSync(path.join(ws, 'devices.json'), 'utf8'));
	delete devices.devices.test_device;
	devices.devices.particle_name = { file: 'services/particle_name.py', description: 'Names the trapped particle when the pressure drops' };
	devices.devices.pressure_upload = { file: 'services/pressure_upload.py', config: { device: 'pressure', path: 'channels.1.pressure', url: 'https://sensors.example.org/upload', interval_s: 60 } };
	fs.writeFileSync(path.join(ws, 'devices.json'), JSON.stringify(devices, null, '\t'));
	fs.rmSync(path.join(ws, 'views/test.json'), { force: true });
	fs.rmSync(path.join(ws, 'presets.json'), { force: true });
	fs.mkdirSync(path.join(ws, 'services'), { recursive: true });
	fs.writeFileSync(path.join(ws, 'services/particle_name.py'), `from laborchestra import Service


class ParticleName(Service):
    """Names the trapped particle when the pressure drops below the threshold."""

    threshold = 1e-2  # mbar
    state = {"name": "Petra Groundwell", "status": "ok"}
    persist = ["name"]

    def run(self):
        while self.running:
            self.sleep(1)
`);
	fs.writeFileSync(path.join(ws, 'services/pressure_upload.py'), `from laborchestra import Service


class PressureUpload(Service):
    """Sends the average chamber pressure to the sensor website once a minute."""

    device: str = ""
    path: str = ""
    url: str = ""
    interval_s: float = 60.0
    state = {"status": "ok", "uploads": 42}

    def run(self):
        while self.running:
            self.sleep(1)
`);
	// the example view of the workspace as it is arranged there (areas of small widgets apart from the wider traces); version 1 has a strip,
	// which becomes an area along the bottom
	const view = JSON.parse(fs.readFileSync(path.join(root, 'workspace/views/dashboard.json'), 'utf8'));
	if (view.strip) {
		view.root = { id: 'n_root', kind: 'split', dir: 'column', children: [view.root, { id: 'a_strip', kind: 'area', widgets: view.strip }], sizes: [80, 20] };
		delete view.strip;
		view.version = 2;
	}
	// for the pictures: no repeated widgets, no free labels (they are ignored anyway)
	const seen = new Set();
	const tidyAreas = (n) => {
		if (n.kind === 'area') n.widgets = n.widgets.filter((w) => { delete w.props?.label; const key = JSON.stringify([w.type, w.device, w.props]); return !seen.has(key) && seen.add(key); });
		for (const c of n.children ?? []) tidyAreas(c);
	};
	tidyAreas(view.root);
	// the traces fill their own column: a third one, and a column that is only as wide as one trace
	const traces = (n) => (n.kind === 'area' && n.widgets.some((w) => w.type === 'trace') ? n : (n.children ?? []).map(traces).find(Boolean));
	const column = traces(view.root);
	if (column && column.widgets.length < 3) column.widgets.push({ id: 'w_trace3', type: 'trace', device: 'pressure', props: { path: 'channels.1.pressure', scale: 'log' } });
	if (view.root.kind === 'split' && view.root.dir === 'row' && view.root.children.length === 2) view.root.sizes = [80, 20];
	fs.writeFileSync(path.join(ws, 'views/dashboard.json'), JSON.stringify(view, null, '\t'));
	return ws;
}

/** Starts a server on a workspace; resolves when it answers. */
export async function startServer({ workspace, data, env = {} }) {
	const port = await new Promise((resolve) => { const s = net.createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => resolve(p)); }); });
	const url = `http://127.0.0.1:${port}`;
	const server = spawn('dotnet', [dll, '--urls', url], {
		env: { ...process.env, LABORCHESTRA_WORKSPACE: workspace, LABORCHESTRA_PYTHON: python, LABORCHESTRA_PASSPHRASE: PASSPHRASE, LABORCHESTRA_DATA_DIR: data, ...env },
		stdio: 'ignore',
	});
	for (let i = 0; ; i++) {
		try { await fetch(url); break; } catch { if (i > 150) { server.kill(); throw new Error('server did not start'); } await new Promise((r) => setTimeout(r, 200)); }
	}
	const script = (code) => execFileSync(python, ['-c', `import laborchestra, time\nlab = laborchestra.connect()\n${code}`], { env: { ...process.env, LABORCHESTRA_URL: url, LABORCHESTRA_TOKEN: PASSPHRASE }, encoding: 'utf8' }).trim();
	return { url, script, stop: () => server.kill() };
}
