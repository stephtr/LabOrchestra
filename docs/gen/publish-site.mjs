// Copies the built documentation (docs/dist) into the website's repository, where it is served at laborchestra.com/docs:
//   pnpm build && pnpm publish-site
// The website's repository is cloned into website/ of this checkout (git-ignored through .git/info/exclude, so it does not show up here or on
// GitHub); another folder: node gen/publish-site.mjs <folder> or LABORCHESTRA_WEBSITE_DOCS=<folder>. The folder is emptied first, so that pages that are gone are gone. Nothing is committed.
// llms.txt also goes to the site's root (laborchestra.com/llms.txt).
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const dist = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../dist');
const inCheckout = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../website/site/docs');
const given = process.argv[2] ?? process.env.LABORCHESTRA_WEBSITE_DOCS ?? (fs.existsSync(path.dirname(inCheckout)) ? inCheckout : '');
if (!given) throw new Error('name the folder: node gen/publish-site.mjs <website>/site/docs (there is no website/ in this checkout)');
const target = path.resolve(given);
if (!fs.existsSync(path.join(dist, 'index.html'))) throw new Error('docs/dist is empty: run pnpm build first');
if (path.basename(target) !== 'docs') throw new Error(`${target} does not end in "docs": refusing to empty it`);
fs.rmSync(target, { recursive: true, force: true });
fs.cpSync(dist, target, { recursive: true });
// assistants look for llms.txt at the root of a site: the same file there (its links are absolute); git-ignored in the website's repository
fs.copyFileSync(path.join(dist, 'llms.txt'), path.join(target, '..', 'llms.txt'));
console.log(`copied ${dist} to ${target}, and llms.txt to the site's root`);
