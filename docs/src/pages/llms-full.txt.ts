import { guides, intro } from '../ai-guides';

/** Every guide in one file, to paste into a chat or to give an assistant as one link. */
export function GET() {
	const text = [`# LabOrchestra: guides for AI assistants\n\n${intro}\n`, ...guides.map((g) => g.body)].join('\n---\n\n');
	return new Response(text, { headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
}
