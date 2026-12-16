import { useEffect, useState } from 'react';
import { AllowedDevice, api, SeenDevice } from './api';
import { ago, useInstrumentNetwork } from './instrumentNetwork';
import { Section, TABLE } from './Section';
import { Button, ErrorText, IconButton, Input } from './ui';
import { navigate } from './router';

/** The longest name (a host name's label; the server refuses longer ones). */
const MOST = 63;
const VALID = /^[a-z][a-z0-9]*(_[a-z0-9]+)*$/;

/** What may be typed into a name: lowercase letters, digits and single underscores (anything else becomes one), at most 63 characters. */
export const cleanName = (text: string) =>
	text.toLowerCase().normalize('NFKD').replace(/[̀-ͯ]/g, '').replace(/[^a-z0-9]+/g, '_').replace(/^_+/, '').slice(0, MOST);

/** Why a name cannot be used, or null. */
export const nameProblem = (name: string) =>
	!name ? 'Give it a name' : !VALID.test(name) ? 'A name starts with a letter and does not end with an underscore' : name.length > MOST ? `At most ${MOST} characters` : null;

/** A name for a device from what it calls itself: "PS6000 A" -> ps6000_a; one that says nothing gets one from its hardware address. */
export const suggestName = (device: { mac: string; hostname: string | null; vendor_class: string | null }) => {
	const name = cleanName(device.hostname ?? device.vendor_class ?? '').replace(/^(\d)/, 'device_$1').slice(0, MOST).replace(/_+$/, '');
	return name || `device_${device.mac.replace(/:/g, '').slice(-4)}`;
};

/** Now, refreshed now and then, so that "5 minutes ago" stays right. */
function useNow(): number {
	const [now, setNow] = useState(Date.now());
	useEffect(() => {
		const timer = setInterval(() => setNow(Date.now()), 15_000);
		return () => clearInterval(timer);
	}, []);
	return now;
}

const label = (d: { hostname: string | null; vendor_class: string | null }) => d.hostname ?? d.vendor_class ?? 'Unknown device';
const COLUMNS = 6;

/** What a device calls itself and its hardware address (the first column of both lists). */
function Identity({ device }: { device: { mac: string; hostname: string | null; vendor_class: string | null } }) {
	return (
		<td>
			<div className="font-medium">{label(device)}</div>
			<div className="font-mono text-xs text-faint">{device.mac}{device.hostname && device.vendor_class ? ` · ${device.vendor_class}` : ''}</div>
		</td>
	);
}

/** The Devices page, when the DHCP server for instruments is on: devices that asked for an address and are not allowed yet, and the ones that are. */
export function InstrumentNetworkSection() {
	const info = useInstrumentNetwork();
	const now = useNow();
	const [error, setError] = useState<string | null>(null);
	const [names, setNames] = useState<Record<string, string>>({});
	const [addresses, setAddresses] = useState<Record<string, string>>({});
	// the allowed device being changed, with what is typed
	const [editing, setEditing] = useState<{ mac: string; name: string; ip: string } | null>(null);
	if (!info?.enabled) return null;

	async function run(action: Promise<unknown>): Promise<boolean> {
		setError(null);
		try {
			await action;
			return true;
		} catch (e) {
			setError((e as Error).message);
			return false;
		}
	}

	const newName = (d: SeenDevice) => names[d.mac] ?? suggestName(d);
	const save = async (d: AllowedDevice) => {
		if (editing && (await run(api.allowNetworkDevice(d.mac, editing.name, editing.ip.trim() || null)))) setEditing(null);
	};

	return (
		<Section
			testId="instrument-network-section"
			title="Instrument addresses (DHCP)"
			description={info.problem || info.socket_problem ? <span className="text-warn">{info.problem ?? info.socket_problem}</span> : `Devices on the network card ${info.address ?? 'of the instruments'} that ask this computer for an IP address, and the ones you allowed.`}
			actions={<Button data-testid="instrument-network-settings" onClick={() => navigate('/settings/access')}>Settings…</Button>}
		>
			{error && <div className="px-4 pt-3"><ErrorText>{error}</ErrorText></div>}
			<table className={TABLE}>
				<thead>
					<tr><th>Device</th><th>Name</th><th>Address</th><th>Used by</th><th>Last seen</th><th /></tr>
				</thead>
				{/* the two groups are told apart only while there is something to allow */}
				{info.unknown.length > 0 && <tbody data-testid="network-unknown">
					<tr><th colSpan={COLUMNS} className="bg-raised/50">New devices</th></tr>
					{info.unknown.map((d) => {
						const name = newName(d);
						const problem = nameProblem(name);
						return (
							<tr key={d.mac} data-testid={`network-new-${d.mac}`}>
								<Identity device={d} />
								<td><Input aria-label={`Name of ${d.mac}`} data-testid={`network-name-${d.mac}`} className="w-40" maxLength={MOST} placeholder="name" value={name} onChange={(e) => setNames({ ...names, [d.mac]: cleanName(e.target.value) })} onBlur={() => setNames({ ...names, [d.mac]: name.replace(/_+$/, '') })} /></td>
								<td><Input aria-label={`Address of ${d.mac}`} data-testid={`network-address-${d.mac}`} className="w-36" placeholder="next free" value={addresses[d.mac] ?? ''} onChange={(e) => setAddresses({ ...addresses, [d.mac]: e.target.value })} /></td>
								<td />
								<td className="whitespace-nowrap text-muted" title={d.last_seen}>{ago(d.last_seen, now)}</td>
								<td className="whitespace-nowrap text-right">
									<Button data-testid={`network-allow-${d.mac}`} variant="primary" disabled={!!problem} title={problem ?? undefined} onClick={() => void run(api.allowNetworkDevice(d.mac, name, addresses[d.mac]?.trim() || null))}>Allow</Button>{' '}
									<Button data-testid={`network-ignore-${d.mac}`} onClick={() => void run(api.ignoreNetworkDevice(d.mac))}>Ignore</Button>
								</td>
							</tr>
						);
					})}
				</tbody>}
				<tbody data-testid="network-devices">
					{info.unknown.length > 0 && <tr><th colSpan={COLUMNS} className="bg-raised/50">Allowed devices</th></tr>}
					{info.devices.map((d) => {
						const open = editing?.mac === d.mac ? editing : null;
						const moved = open !== null && open.ip.trim() !== '' && open.ip.trim() !== d.ip;
						const problem = open ? nameProblem(open.name) : null;
						const note = moved
							? `It gets ${open.ip.trim()} when it asks next (switch it off and on to make it ask now).${d.used_by.length ? ` Change the address in ${d.used_by.join(', ')} too: ${d.used_by.length === 1 ? 'its options hold' : 'their options hold'} ${d.ip}.` : ''}`
							: d.problem;
						return [
							<tr key={d.mac} data-testid={`network-device-${d.name}`}>
								<Identity device={d} />
								<td>
									{open ? <Input aria-label={`Name of ${d.mac}`} data-testid={`network-edit-name-${d.name}`} className="w-40" maxLength={MOST} value={open.name} onChange={(e) => setEditing({ ...open, name: cleanName(e.target.value) })} onBlur={() => setEditing({ ...open, name: open.name.replace(/_+$/, '') })} />
										: <span className="font-medium">{d.name}</span>}
								</td>
								<td>
									{open ? <Input aria-label={`Address of ${d.mac}`} data-testid={`network-edit-ip-${d.name}`} className="w-36" value={open.ip} onChange={(e) => setEditing({ ...open, ip: e.target.value })} />
										: <span className="font-mono text-xs" data-testid={`network-ip-${d.name}`}>{d.ip}</span>}
								</td>
								<td className="text-muted" data-testid={`network-used-by-${d.name}`}>{d.used_by.length ? d.used_by.join(', ') : '—'}</td>
								<td className="whitespace-nowrap text-muted" title={d.last_seen ?? undefined}>{ago(d.last_seen, now)}</td>
								<td className="whitespace-nowrap text-right">
									{open ? (
										<>
											<Button data-testid={`network-save-${d.name}`} variant="primary" disabled={!!problem} title={problem ?? undefined} onClick={() => void save(d)}>Save</Button>{' '}
											<Button onClick={() => setEditing(null)}>Cancel</Button>
										</>
									) : (
										<>
											{d.web && <IconButton icon="globe" label={`Open the web page of ${d.name} (http://${d.ip})`} data-testid={`network-web-${d.name}`} onClick={() => window.open(`http://${d.ip}`, '_blank', 'noopener')} />}
											<IconButton icon="edit" label={`Edit ${d.name}`} data-testid={`network-edit-${d.name}`} onClick={() => setEditing({ mac: d.mac, name: d.name, ip: d.ip })} />
											<IconButton icon="trash" label={`Forget ${d.name}: it gets no answer any more`} data-testid={`network-forget-${d.name}`} onClick={() => { if (window.confirm(`Stop answering ${d.name} (${d.mac})? It keeps its address until its lease runs out, and shows up as new when it asks again.`)) void run(api.forgetNetworkDevice(d.mac)); }} />
										</>
									)}
								</td>
							</tr>,
							note && (
								<tr key={`${d.mac}-note`} style={{ borderTopWidth: 0 }}>
									<td colSpan={COLUMNS} className="text-xs text-warn" style={{ paddingTop: 0 }} data-testid={`network-note-${d.name}`}>{note}</td>
								</tr>
							),
						];
					})}
					{info.devices.length === 0 && info.unknown.length === 0 && <tr><td colSpan={COLUMNS} className="text-muted">No devices yet. A device that is connected and asks for an address shows up here.</td></tr>}
				</tbody>
			</table>
			{info.ignored.length > 0 && (
				<details className="border-t border-line px-4 py-2 text-sm" data-testid="network-ignored">
					<summary className="cursor-pointer text-muted">{info.ignored.length} ignored</summary>
					<ul className="mt-2 flex flex-col gap-1">
						{info.ignored.map((d) => (
							<li key={d.mac} className="flex items-center gap-3">
								<span>{label(d)}</span><span className="font-mono text-xs text-faint">{d.mac}</span><span className="text-muted">{ago(d.last_seen, now)}</span>
								<Button className="ml-auto" data-testid={`network-unignore-${d.mac}`} onClick={() => void run(api.unignoreNetworkDevice(d.mac))}>Show again</Button>
							</li>
						))}
					</ul>
				</details>
			)}
		</Section>
	);
}
