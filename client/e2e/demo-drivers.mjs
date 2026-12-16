// The drivers of the "Add device" list in the demo (src/demo/): for each driver of a real server its schema (what the dialog shows) and,
// when it runs simulated, the first state it reports, so that the demo can add it as a simulated device:  node e2e/demo-drivers.mjs
// Writes src/demo/drivers.json. Takes a while: Python drivers build their environments the first time (needs the internet then).
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { PASSPHRASE, demoWorkspace, root, startServer } from './shots-lib.mjs';

const require = createRequire(path.join(root, 'client/package.json'));
const { HubConnectionBuilder, HttpTransportType, LogLevel } = require('@microsoft/signalr');
const { MessagePackHubProtocol } = require('@microsoft/signalr-protocol-msgpack');
const out = path.resolve(process.argv[2] ?? path.join(root, 'client/src/demo/drivers.json'));
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'lo-drivers-'));
const server = await startServer({ workspace: demoWorkspace(dir), data: path.join(dir, 'data') });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
try {
	const hub = new HubConnectionBuilder().withUrl(`${server.url}/hub/control?client=ui&protocol=2`, { accessTokenFactory: () => PASSPHRASE, transport: HttpTransportType.WebSockets }).withHubProtocol(new MessagePackHubProtocol()).configureLogging(LogLevel.Error).build();
	await hub.start();
	const names = [...(await hub.invoke('list_drivers')).map((d) => d.driver), ...(await hub.invoke('list_shipped_drivers')).map((d) => d.name)];
	const result = {};
	for (const name of [...new Set(names)]) {
		let schema;
		try { schema = await hub.invoke('describe_driver', name); } catch (e) { console.log(`skip ${name}: ${JSON.stringify(String(e.message)).slice(0, 500)}`); continue; }
		const simulates = (schema.config ?? []).some((o) => o.name === 'simulate');
		const entry = { driver: name, ...(simulates ? { config: { simulate: true } } : {}) };
		let info = null;
		try {
			await hub.invoke('add_device', 'probe', entry);
			for (let i = 0; i < 90 && !info; i++) {
				await sleep(1000);
				const d = await hub.invoke('get_device', 'probe').catch(() => null);
				if (d?.status === 'ready') info = d;
				else if (d?.status === 'error') break;
			}
		} catch (e) { console.log(`no run ${name}: ${JSON.stringify(String(e.message)).slice(0, 500)}`); }
		await hub.invoke('remove_device', 'probe').catch(() => {});
		await sleep(500);
		if (info) { delete info.version; delete info.resources; }
		result[name] = { schema, info };
		console.log(`${info ? 'ok  ' : 'schema only'} ${name}`);
	}
	let text = JSON.stringify(result, null, '\t');
	for (const [from, to] of [[fs.realpathSync(dir), '/Users/anna/lab'], [dir, '/Users/anna/lab'], [root, '/Users/anna/LabOrchestra']]) text = text.split(from).join(to);
	fs.writeFileSync(out, text + '\n');
	console.log(`wrote ${out}: ${Object.values(result).filter((r) => r.info).length} of ${Object.keys(result).length} drivers run`);
	await hub.stop();
} finally {
	server.stop();
}
