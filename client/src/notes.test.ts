import assert from 'node:assert/strict';
import { test } from 'node:test';
import { parseNotes } from './notes.ts';

test('headings, items, paragraphs, bold and code; nothing else is interpreted', () => {
	const blocks = parseNotes('## Cameras\n\n- **GenICam** through `.cti`\n  and more\n* second\n\nA <b>paragraph</b>\nover two lines, a lone ** stays');
	assert.deepEqual(blocks, [
		{ kind: 'heading', spans: [{ text: 'Cameras' }] },
		{ kind: 'item', spans: [{ text: 'GenICam', bold: true }, { text: ' through ' }, { text: '.cti', code: true }, { text: ' and more' }] },
		{ kind: 'item', spans: [{ text: 'second' }] },
		{ kind: 'paragraph', spans: [{ text: 'A <b>paragraph</b> over two lines, a lone ** stays' }] },
	]);
});
