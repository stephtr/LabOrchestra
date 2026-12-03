'use client';
import { useEffect, useRef, useState } from 'react';

/**
 * Flackerfreies Livebild aus einem base64-JPEG im Device-State.
 * Ein neues Frame wird erst angezeigt, wenn es fertig dekodiert ist; bis dahin bleibt
 * das alte stehen. frame = null/leer laesst das letzte Bild stehen.
 * active = false (z.B. Panel zu) verwirft das Bild.
 *
 *   const src = useStableFrame(state?.frame, isOpen);
 *   {src && <img src={src} ... />}
 */
export function useStableFrame(frame?: string | null, active = true): string | undefined {
	const [shown, setShown] = useState<string>();
	const latest = useRef<string | undefined>(undefined);

	useEffect(() => {
		if (!active) {
			latest.current = undefined;
			setShown(undefined);
			return;
		}
		if (!frame) return;
		const url = `data:image/jpeg;base64,${frame}`;
		latest.current = url;
		const img = new Image();
		img.src = url;
		img
			.decode()
			.then(() => {
				if (latest.current === url) setShown(url); // nur das neueste Frame anzeigen
			})
			.catch(() => {}); // kaputtes Frame: altes Bild bleibt
	}, [frame, active]);

	return shown;
}
