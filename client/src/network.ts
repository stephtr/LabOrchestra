import { useEffect, useState } from 'react';
import { api, NetworkInfo } from './api';
import { useStoreFields } from './store';

/** How other computers reach the server. Asked again after a reconnect and now and then: the certificate gets old, or is renewed. */
export function useNetwork(): NetworkInfo | null {
	const { epoch } = useStoreFields('epoch');
	const [info, setInfo] = useState<NetworkInfo | null>(null);
	useEffect(() => {
		const ask = () => void api.getNetwork().then(setInfo, () => undefined);
		ask();
		const timer = setInterval(ask, 60_000);
		return () => clearInterval(timer);
	}, [epoch]);
	return info;
}

/** What to say when the network needs somebody's attention, else null. */
export function networkWarning(info: NetworkInfo | null): string | null {
	if (!info) return null;
	if (info.wanted && !info.active) return 'Network access does not work';
	if (info.expires_soon) return (info.days_left ?? 0) < 0 ? 'The network certificate has run out' : `The network certificate runs out in ${info.days_left} days`;
	return null;
}

/** The command that makes another computer trust this server (through uvx: nothing has to be installed there but uv). */
export const trustCommand = (url: string, fingerprint: string) => `uvx --from laborchestra laborchestra trust --url ${url} --fingerprint ${fingerprint}`;
