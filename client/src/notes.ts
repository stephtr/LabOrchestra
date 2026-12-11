/** Release notes are Markdown (the same file is the GitHub release text). Shown here as text runs, never as HTML: headings (#), list items
 * (- or *), paragraphs, **bold** and `code`. Anything else stays as it is written. The tray app reads them the same way (ReleaseNotes.cs). */

export type Span = { text: string; bold?: boolean; code?: boolean };
export type Block = { kind: 'heading' | 'item' | 'paragraph'; spans: Span[] };

export function parseNotes(text: string): Block[] {
	const blocks: Block[] = [];
	let paragraph: string[] = [];
	const flush = () => {
		if (paragraph.length) blocks.push({ kind: 'paragraph', spans: spans(paragraph.join(' ')) });
		paragraph = [];
	};
	for (const raw of text.replace(/\r\n?/g, '\n').split('\n')) {
		const line = raw.trim();
		const heading = /^#{1,6}\s+(.*)$/.exec(line);
		const item = /^[-*]\s+(.*)$/.exec(line);
		if (!line) flush();
		else if (heading) {
			flush();
			blocks.push({ kind: 'heading', spans: spans(heading[1]!) });
		} else if (item) {
			flush();
			blocks.push({ kind: 'item', spans: spans(item[1]!) });
		} else if (/^\s/.test(raw) && blocks.at(-1)?.kind === 'item' && !paragraph.length) {
			blocks.at(-1)!.spans.push(...spans(' ' + line)); // an indented line continues the item above it
		} else paragraph.push(line);
	}
	flush();
	return blocks;
}

/** **bold** and `code` within a line; an unmatched marker is plain text. */
export function spans(line: string): Span[] {
	const out: Span[] = [];
	const pattern = /\*\*(.+?)\*\*|`([^`]+)`/g;
	let at = 0;
	for (let m = pattern.exec(line); m; m = pattern.exec(line)) {
		if (m.index > at) out.push({ text: line.slice(at, m.index) });
		out.push(m[1] !== undefined ? { text: m[1], bold: true } : { text: m[2]!, code: true });
		at = m.index + m[0].length;
	}
	if (at < line.length) out.push({ text: line.slice(at) });
	return out;
}
