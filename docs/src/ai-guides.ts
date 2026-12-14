/** The guides for AI assistants (`docs/ai/*.md`, the same texts the server writes into a workspace as skills and gives out through MCP
 * `get_docs`), published with the docs for an assistant that has neither: a chat in Claude or ChatGPT. */
const files = import.meta.glob('../ai/*.md', { query: '?raw', import: 'default', eager: true }) as Record<string, string>;

/** In the order a reader needs them; `improve` is left out: it works on a workspace's own list. */
const ORDER = ['overview', 'device', 'profiles', 'procedure', 'widget', 'service', 'script', 'plugin', 'upgrade'];

export type Guide = { topic: string; description: string; body: string };

export const guides: Guide[] = ORDER.map((topic) => {
	const text = files[`../ai/${topic}.md`];
	if (text === undefined) throw new Error(`docs/ai/${topic}.md is missing (src/ai-guides.ts lists it)`);
	const match = /^---\n([\s\S]*?)\n---\n/.exec(text);
	const description = /^description:\s*(.*)$/m.exec(match?.[1] ?? '')?.[1]?.trim().replace(/^"(.*)"$/, '$1') ?? '';
	return { topic, description, body: (match ? text.slice(match[0].length) : text).trim() + '\n' };
});

const unknown = Object.keys(files).map((f) => f.replace('../ai/', '').replace('.md', '')).filter((t) => !ORDER.includes(t) && t !== 'improve');
if (unknown.length) throw new Error(`docs/ai has guides that src/ai-guides.ts does not publish: ${unknown.join(', ')}`);

export const SITE = 'https://laborchestra.com/docs';

export const intro =
	'LabOrchestra is a lab-instrument control framework: a server runs devices (Python files, Python packages, C# plugins), a dashboard in the browser shows them, and Python scripts, procedures and AI assistants use the same devices. These are its guides for AI assistants, as rules. An assistant that cannot see the lab\'s workspace writes the files for the person, says where each one goes (`devices/`, `procedures/`, `widgets/`), and asks them to run `laborchestra check <file>` on the lab PC.';
