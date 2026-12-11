import { guides, intro, SITE } from '../ai-guides';

/** The index for assistants that browse (the llms.txt convention). */
export function GET() {
	const lines = [
		'# LabOrchestra',
		'',
		`> ${intro}`,
		'',
		`All guides in one file: ${SITE}/llms-full.txt`,
		'',
		'## Guides for AI assistants',
		'',
		...guides.map((g) => `- [${g.topic}](${SITE}/ai/${g.topic}.md): ${g.description}`),
		'',
		'## Documentation for people',
		'',
		`- [Write a device](${SITE}/guides/write-a-device/)`,
		`- [Python API](${SITE}/reference/python/)`,
		`- [Widget SDK](${SITE}/reference/widget-sdk/)`,
		`- [Working with an AI](${SITE}/guides/ai-workflow/)`,
		'',
	];
	return new Response(lines.join('\n'), { headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
}
