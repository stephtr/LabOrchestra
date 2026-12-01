import { CopyBlock } from './CopyBlock';
import { networkWarning, trustCommand, useNetwork } from './network';
import { Section } from './Section';

/** How other computers connect, and what they need for it. Read-only here: switched on in the tray app (or config.json), since it opens the lab
 *  computer to the network. */
export function NetworkPanel() {
	const info = useNetwork();
	const url = info?.urls[0];
	const warning = networkWarning(info);
	return (
		<Section testId="network-access" title="Network access" description="Lets other computers open this dashboard and connect scripts, remote workers and AI clients, encrypted (HTTPS) with this server’s own certificate.">
			<div className="px-4 py-3 text-sm">
				{!info && '…'}
				{info && !info.wanted && <p data-testid="network-off" className="text-muted">Only this computer can connect. Switch network access on in the LabOrchestra tray app (Settings, Network), or with the settings <code className="font-mono">network</code> and <code className="font-mono">network_names</code> in config.json.</p>}
				{warning && <p role="alert" className={info?.active ? 'mb-2 text-warn' : 'text-bad'}>{warning}{info?.problem ? `: ${info.problem}` : info?.active ? ': renew it in the tray app (Settings, Network) and trust the new one on the other computers.' : ''}</p>}
				{info?.active && url && info.fingerprint && (
					<>
						<dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
							<dt className="text-muted">{info.urls.length > 1 ? 'Addresses' : 'Address'}</dt>
							<dd data-testid="network-urls">{info.urls.map((u) => <div key={u} className="font-mono">{u}</div>)}</dd>
							<dt className="text-muted">Certificate fingerprint</dt>
							<dd data-testid="network-fingerprint" className="break-all font-mono text-xs leading-5">{info.fingerprint}</dd>
							<dt className="text-muted">Valid until</dt>
							<dd>{new Date(info.not_after!).toLocaleDateString()}</dd>
						</dl>
						<p className="mt-3 font-medium">Once on each other computer</p>
						<CopyBlock testId="network-trust" note="With Python or uv (sets up scripts, remote workers, the AI bridge and the browsers):" text={trustCommand(url, info.fingerprint)} />
						<p className="mt-2 text-xs text-muted">
							Browser only: <a className="text-accent underline" href="/api/certificate" download="laborchestra.crt" data-testid="network-download">download the certificate</a>, bring it to that computer, and open it there to add it as trusted for websites. Check that the fingerprint it shows is the one above. Then open the address and sign in with the passphrase (on this computer: tray menu, Settings, Network tab, “Copy passphrase”).
						</p>
						<p className="mt-1 text-xs text-faint">The other computer must be able to find the name. If a firewall asks on this computer, allow LabOrchestra on the lab network. Never expose it to the internet.</p>
					</>
				)}
			</div>
		</Section>
	);
}
