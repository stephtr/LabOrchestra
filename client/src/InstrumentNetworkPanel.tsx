import { useEffect, useState } from 'react';
import { api } from './api';
import { refresh, useInstrumentNetwork } from './instrumentNetwork';
import { Section } from './Section';
import { Button, ErrorText, FormRow, Icon, Input, Select } from './ui';

/** Settings, tab Access: the DHCP server for the network card of the instruments. Switched on and off from the server's own computer only. */
export function InstrumentNetworkPanel() {
	const info = useInstrumentNetwork();
	const [adapter, setAdapter] = useState('');
	const [start, setStart] = useState('');
	const [end, setEnd] = useState('');
	const [error, setError] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);
	const [permission, setPermission] = useState(typeof Notification === 'undefined' ? 'unsupported' : Notification.permission);

	// what the server has, until the person changes it
	const [touched, setTouched] = useState(false);
	useEffect(() => {
		if (!info || touched) return;
		setAdapter(info.adapter ?? '');
		setStart(info.pool_start);
		setEnd(info.pool_end);
	}, [info, touched]);

	if (!info) return null;
	const chosen = info.adapters.find((a) => a.id === adapter);
	const freshCard = chosen && chosen.id !== info.adapter;
	// while it runs, Apply only for a change (switching on has its own button)
	const changed = touched && ((adapter || null) !== info.adapter || (!freshCard && (start !== info.pool_start || end !== info.pool_end)));
	const warnAutostart = !info.autostart && (!!adapter || info.enabled);
	const firewall = info.firewall && (!!adapter || info.enabled) ? info.firewall : null;
	const warnFirewall = firewall && (firewall.state === 'missing' || firewall.blocked.length > 0);

	async function allowInFirewall() {
		setBusy(true);
		setError(null);
		try {
			await api.allowDhcpInFirewall();
			await refresh();
		} catch (e) {
			setError((e as Error).message);
		} finally {
			setBusy(false);
		}
	}

	async function set(enabled: boolean) {
		setBusy(true);
		setError(null);
		try {
			// a new card gets its own range (the one shown belongs to the card before)
			await api.setInstrumentNetwork(enabled, adapter || null, freshCard ? null : start || null, freshCard ? null : end || null, null);
			setTouched(false);
		} catch (e) {
			setError((e as Error).message);
		} finally {
			setBusy(false);
		}
	}

	return (
		<Section
			testId="instrument-network"
			title={
				<>
					DHCP server for instruments
					{info.experimental && (
						<span data-testid="instrument-network-experimental" title="Made for Windows. On this system it has not been tried with real instruments yet: it may not reach them." className="ml-2 rounded-full bg-warn/10 px-2 py-0.5 align-middle text-xs font-normal text-warn">Experimental</span>
					)}
				</>
			}
			description="Gives the instruments on their own network card (stages, cameras, lasers, …) their IP addresses, so no separate DHCP program is needed. It writes down every device that asks for an address and answers only the ones you allow, each with an address that stays the same."
		>
			<div className="flex flex-col gap-4 px-4 py-4">
				<div className="flex items-center gap-2 text-sm">
					<span data-testid="instrument-network-state" className={`size-2 rounded-full ${info.enabled && !info.problem && !info.socket_problem ? 'bg-good' : info.enabled ? 'bg-warn' : 'bg-faint'}`} />
					{info.enabled ? (info.problem || info.socket_problem ? 'On, but it does not answer' : `On: answering allowed devices on ${info.address ?? 'the chosen card'}`) : 'Off'}
				</div>
				{info.problem && <p role="alert" data-testid="instrument-network-problem" className="rounded-md bg-warn/10 px-3 py-2 text-sm text-warn">{info.problem}</p>}
				{info.socket_problem && <p role="alert" className="rounded-md bg-warn/10 px-3 py-2 text-sm text-warn">{info.socket_problem}</p>}
				{!info.local && <p className="text-sm text-muted">It is switched on and off on the server’s own computer, in this page, in a browser that runs there.</p>}
				{info.local && (
					<>
						<div className="grid gap-3 sm:grid-cols-[2fr_1fr_1fr]">
							<FormRow label="Network card" htmlFor="instrument-network-adapter" hint="The one the switch with the instruments is connected to. It needs a fixed address (for example 192.168.50.1, mask 255.255.255.0) and no gateway.">
								<Select id="instrument-network-adapter" data-testid="instrument-network-adapter" value={adapter} onChange={(e) => { setAdapter(e.target.value); setTouched(true); }}>
									<option value="">Choose…</option>
									{info.adapters.map((a) => <option key={a.id} value={a.id}>{a.name} · {a.address}{a.unfit ? ' (not possible)' : ''}</option>)}
								</Select>
							</FormRow>
							<FormRow label="Addresses from" htmlFor="instrument-network-start">
								<Input id="instrument-network-start" data-testid="instrument-network-start" value={freshCard ? '' : start} placeholder="from the card’s network" onChange={(e) => { setStart(e.target.value); setTouched(true); }} />
							</FormRow>
							<FormRow label="to" htmlFor="instrument-network-end">
								<Input id="instrument-network-end" data-testid="instrument-network-end" value={freshCard ? '' : end} placeholder="from the card’s network" onChange={(e) => { setEnd(e.target.value); setTouched(true); }} />
							</FormRow>
						</div>
						{chosen?.unfit && <p role="alert" className="text-sm text-warn">{chosen.unfit}</p>}
						{!chosen?.unfit && chosen?.warning && <p data-testid="instrument-network-warning" className="text-sm text-warn">{chosen.warning}</p>}
						<div className="flex flex-wrap items-center gap-2">
							{(!info.enabled || changed) && <Button data-testid="instrument-network-on" variant="primary" disabled={busy || !adapter || !!chosen?.unfit} onClick={() => void set(true)}>{info.enabled ? 'Apply' : 'Switch on'}</Button>}
							{info.enabled && <Button data-testid="instrument-network-off" disabled={busy} onClick={() => void set(false)}>Switch off</Button>}
							{info.enabled && permission === 'default' && (
								<Button data-testid="instrument-network-notify" onClick={() => void Notification.requestPermission().then(setPermission)}>Notify me about new devices</Button>
							)}
							{permission === 'granted' && info.enabled && <span className="text-xs text-faint">New devices are announced by this browser, also when LabOrchestra is installed as an app.</span>}
						</div>
					</>
				)}
				{error && <ErrorText>{error}</ErrorText>}
				{warnFirewall && (
					<div role="alert" data-testid="instrument-network-firewall" className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-md bg-warn/10 px-3 py-2 text-sm text-warn">
						<p className="min-w-60 flex-1">
							{firewall.blocked.length > 0
								? `Windows Firewall blocks the instruments’ requests: Windows made the rule ${firewall.blocked.map((b) => `“${b}”`).join(', ')} when its question about LabOrchestra was cancelled.`
								: 'Windows Firewall may stop the instruments’ requests: for Windows a network without a gateway is a public network.'}
							{info.local ? ' Allow them once: it asks for administrator rights, and the rule stays through updates.' : ' Allow them in this page on the server’s own computer.'}
						</p>
						{info.local && <Button data-testid="instrument-network-firewall-allow" disabled={busy} onClick={() => void allowInFirewall()}><Icon name="shield" />Allow in Windows Firewall</Button>}
					</div>
				)}
				{firewall?.state === 'allowed' && !warnFirewall && (
					<p data-testid="instrument-network-firewall-ok" className="flex items-center gap-2 text-sm text-muted"><span className="size-2 rounded-full bg-good" />Windows Firewall lets the requests through (rule “LabOrchestra DHCP”, UDP port 67).</p>
				)}
				{firewall?.state === 'unknown' && firewall.problem && <p className="text-sm text-muted">{firewall.problem}</p>}
				{warnAutostart && (
					<p role="alert" data-testid="instrument-network-autostart" className="rounded-md bg-warn/10 px-3 py-2 text-sm text-warn">
						LabOrchestra does not start with the computer. Devices only get an address while it runs, so those that start earlier get none: turn on “Start at Login” in the menu of the LabOrchestra Server app.
					</p>
				)}
			</div>
		</Section>
	);
}
