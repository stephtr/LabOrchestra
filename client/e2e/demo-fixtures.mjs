// What the demo (src/demo/) starts from: the real answers of a server on the example workspace (simulated instruments), so that the schemas,
// actions, units and profiles are the product's own and never typed by hand:  node e2e/demo-fixtures.mjs
// Writes src/demo/fixtures.json. The views of the demo are not recorded: they are src/demo/views.json, written for the demo. Needs the same as the e2e: dotnet build -c Release, the python package in python/.venv.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { PASSPHRASE, demoWorkspace, root, startServer } from './shots-lib.mjs';

const { HubConnectionBuilder, HttpTransportType, LogLevel } = createRequire(path.join(root, 'client/package.json'))('@microsoft/signalr');
const out = path.resolve(process.argv[2] ?? path.join(root, 'client/src/demo/fixtures.json'));
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'lo-fixtures-'));
const workspace = demoWorkspace(dir);
// the demo's own names for the channels of the gauge and the RF generator (the pictures of the documentation keep the workspace's)
const devicesFile = path.join(workspace, 'devices.json');
const entries = JSON.parse(fs.readFileSync(devicesFile, 'utf8'));
entries.devices.pressure.config.channel_names = ['Prevacuum', 'Chamber'];
entries.devices.rf.config.channel_names = ['RF out'];
fs.writeFileSync(devicesFile, JSON.stringify(entries, null, '\t'));
const server = await startServer({ workspace, data: path.join(dir, 'data') });
try {
	const devices = ['acq', 'acq2', 'waveplates', 'rf', 'pressure', 'turbo', 'camera', 'positioner'];
	server.script(`for d in ${JSON.stringify(devices)}: getattr(lab, d).wait_ready(90)`);
	const hub = new HubConnectionBuilder().withUrl(`${server.url}/hub/control?client=ui&protocol=2`, { accessTokenFactory: () => PASSPHRASE, transport: HttpTransportType.WebSockets }).configureLogging(LogLevel.Warning).build();
	await hub.start();
	const fixtures = {};
	for (const method of ['list_devices', 'list_procedures', 'list_presets', 'list_device_entries', 'list_plugins', 'list_device_files', 'list_shipped_drivers', 'list_drivers']) fixtures[method] = await hub.invoke(method);
	// what the demo drops: the notes of a worker's environment, the paths of this computer
	for (const info of Object.values(fixtures.list_devices)) { delete info.version; delete info.resources; }
	// no paths of this computer in a file that is committed (the pictures of the documentation do the same)
	let text = JSON.stringify(fixtures, null, '\t');
	for (const [from, to] of [[fs.realpathSync(dir), '/Users/anna/lab'], [dir, '/Users/anna/lab'], [root, '/Users/anna/LabOrchestra']]) text = text.split(from).join(to);
	fs.writeFileSync(out, text + '\n');
	console.log(`wrote ${out}: ${Object.keys(fixtures.list_devices).join(', ')}`);
	await hub.stop();
} finally {
	server.stop();
}
