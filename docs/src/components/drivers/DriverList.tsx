// The drivers that come with LabOrchestra, chosen as in Add device… (the dialog's own picker, client/src/DriverPicker.tsx): a tile per kind
// of instrument, then the drivers of that kind, or a search through all. A driver opens a card with what it needs and how it is named in
// devices.json. The data is docs/src/data/drivers.json, written by docs/gen/generate.py from the drivers themselves.
import { type ReactNode, useEffect, useState } from 'react';
import '../../styles/sdk.css';
import { CATEGORY_ICONS, categoryLabel, type DriverChoice, DriverName, DriverPicker, fullName, groupDrivers } from '../../../../client/src/DriverPicker';
import { Icon } from '../../../../client/src/ui';
import data from '../../data/drivers.json';

type Driver = {
	name: string; language: 'python' | 'csharp'; title?: string | null; maker?: string | null; category?: string | null;
	doc: string | null; summary: string | null; description: string | null; simulate: boolean; needs: string; url: string;
};
const drivers = data.drivers as Driver[];
const byName = new Map(drivers.map((d) => [d.name, d]));
const groups = groupDrivers(drivers);
const choiceOf = (d: Driver): DriverChoice => groups.flatMap((g) => g.items).find((c) => c.value === `driver:${d.name}`)!;

/** **bold** and `code` of a driver's text; the rest as it is. */
function Inline({ text }: { text: string }) {
	return <>{text.split(/(\*\*[^*]+\*\*|`[^`]+`)/).map((part, i): ReactNode =>
		part.startsWith('**') ? <strong key={i} className="font-semibold text-ink">{part.slice(2, -2)}</strong>
			: part.startsWith('`') ? <code key={i} className="rounded bg-raised px-1 font-mono text-[0.9em]">{part.slice(1, -1)}</code>
				: part)}</>;
}

function Details({ d, onBack }: { d: Driver; onBack: () => void }) {
	const key = (d.category ?? 'other').toLowerCase();
	const row = (label: string, value: ReactNode) => (
		<div className="grid gap-1 sm:grid-cols-[9rem_1fr] sm:gap-3">
			<dt className="text-sm text-muted">{label}</dt>
			<dd className="text-sm text-ink">{value}</dd>
		</div>
	);
	return (
		<div className="flex flex-col gap-3" data-testid="driver-details">
			<button type="button" onClick={onBack} title="Back to the list" className="group -mx-1 flex items-center gap-2 rounded-md px-1 py-1 text-left outline-none transition-colors hover:bg-hover focus-visible:ring-2 focus-visible:ring-accent/30">
				<Icon name="chevron-left" size={16} className="shrink-0 text-muted transition-transform group-hover:-translate-x-0.5 group-hover:text-ink" />
				<Icon name={CATEGORY_ICONS[key] ?? 'more'} className="text-muted" />
				<span className="flex-1 text-sm font-medium text-ink">{categoryLabel(key)}</span>
			</button>
			<div className="flex flex-col gap-2 rounded-lg border border-line bg-field p-4">
				<h3 className="text-base text-ink"><DriverName d={choiceOf(d)} /></h3>
				{d.summary && <p className="text-sm text-muted"><Inline text={d.summary} /></p>}
				{d.description && <p className="text-sm text-muted"><Inline text={d.description} /></p>}
				<dl className="mt-2 flex flex-col gap-2 border-t border-line pt-3">
					{row('Needs', <Inline text={d.needs} />)}
					{row('In devices.json', <code className="rounded bg-raised px-1 font-mono text-[0.9em]">"driver": "{d.name}"</code>)}
					{row('Written in', d.language === 'python' ? 'Python (it runs in a process of its own)' : 'C#, a plugin of the server')}
					{d.simulate && row('Without the instrument', <>the option <code className="rounded bg-raised px-1 font-mono text-[0.9em]">simulate</code> makes it answer like one</>)}
				</dl>
				<a href={d.url} className="mt-1 inline-flex items-center gap-1 self-start text-sm text-accent no-underline hover:underline">
					<Icon name="code" size={14} />The whole description and the code
				</a>
			</div>
		</div>
	);
}

export default function DriverList() {
	const [chosen, setChosen] = useState<Driver | null>(null);
	// a driver has an address of its own (#driver=thorlabs_kinesis), so it can be linked to and the browser's Back leaves its card
	useEffect(() => {
		const read = () => setChosen(byName.get(new URLSearchParams(location.hash.slice(1)).get('driver') ?? '') ?? null);
		read();
		addEventListener('hashchange', read);
		return () => removeEventListener('hashchange', read);
	}, []);
	const choose = (name: string | null) => {
		if (name) location.hash = `driver=${name}`;
		else history.pushState(null, '', location.pathname + location.search);
		setChosen(name ? byName.get(name) ?? null : null);
	};
	return (
		<div id="drivers" className="lo-demo not-content my-4 flex flex-col gap-4 rounded-lg border border-line bg-ground p-4">
			{/* the picker stays mounted while a card is open, so Back returns to the same kind or search */}
			<div hidden={chosen !== null}><DriverPicker groups={groups} onChoose={(value) => choose(value.replace(/^driver:/, ''))} /></div>
			{chosen && <Details d={chosen} onBack={() => choose(null)} />}
			<details className="group text-sm">
				<summary className="flex cursor-pointer list-none items-center gap-1 text-muted hover:text-ink">
					<Icon name="chevron-right" size={14} className="transition-transform group-open:rotate-90" />
					All {drivers.length} drivers in one list
				</summary>
				<div className="mt-3 flex flex-col gap-4">
					{groups.map((g) => (
						<section key={g.key}>
							<h3 className="mb-1 flex items-center gap-2 font-medium text-ink"><Icon name={CATEGORY_ICONS[g.key] ?? 'more'} className="text-muted" />{g.label}</h3>
							<ul className="flex list-none flex-col gap-1 pl-6">
								{g.items.map((c) => {
									const d = byName.get(c.value.replace(/^driver:/, ''))!;
									return (
										<li key={c.value}>
											<a href={`#driver=${d.name}`} className="text-accent no-underline hover:underline" onClick={() => document.getElementById('drivers')?.scrollIntoView({ block: 'start' })}>{fullName(c)}</a>
											<span className="text-muted"> · <Inline text={d.needs} /></span>
										</li>
									);
								})}
							</ul>
						</section>
					))}
				</div>
			</details>
		</div>
	);
}
