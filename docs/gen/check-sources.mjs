// Which documentation pages describe the code that changed?   node docs/gen/check-sources.mjs [base-ref]
// Every page lists the code it describes in its front matter (`sources:`, paths or folders from the repository root). This prints the pages
// whose sources differ from <base-ref> (default: origin/main, else HEAD~1) and from the working tree, so that they are checked together
// with the code. It only reads; exit code 0. `--fail` makes it exit 1 when a page is touched but the page itself is not (for CI).
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const docs = path.join(root, 'docs/src/content/docs');
const git = (...args) => execFileSync('git', args, { cwd: root, encoding: 'utf8' }).split('\n').filter(Boolean);
const base = process.argv.slice(2).find((a) => !a.startsWith('--')) ?? (() => { try { git('rev-parse', 'origin/main'); return 'origin/main'; } catch { return 'HEAD~1'; } })();
const changed = new Set([...git('diff', '--name-only', `${base}...HEAD`), ...git('diff', '--name-only', 'HEAD'), ...git('ls-files', '--others', '--exclude-standard')]);

const pages = [];
(function walk(dir) {
	for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
		const file = path.join(dir, entry.name);
		if (entry.isDirectory()) walk(file);
		else if (/\.mdx?$/.test(entry.name)) {
			const front = fs.readFileSync(file, 'utf8').match(/^---\n([\s\S]*?)\n---/)?.[1] ?? '';
			const block = front.match(/^sources:\n((?:\s+- .*\n?)+)/m)?.[1] ?? '';
			pages.push({ page: path.relative(root, file).split(path.sep).join('/'), sources: [...block.matchAll(/- (.+)/g)].map((m) => m[1].trim()) });
		}
	}
})(docs);

let untouched = 0;
for (const { page, sources } of pages) {
	for (const s of sources) if (!fs.existsSync(path.join(root, s))) console.log(`WARNING ${page}: source ${s} does not exist`);
	const hit = [...changed].filter((file) => sources.some((s) => file === s || (s.endsWith('/') && file.startsWith(s)))).sort();
	if (!hit.length) continue;
	const pageChanged = changed.has(page);
	if (!pageChanged) untouched++;
	console.log(`${pageChanged ? 'ok     ' : 'CHECK  '} ${page}\n         because of: ${hit.join(', ')}`);
}
if (process.argv.includes('--fail') && untouched) process.exit(1);
