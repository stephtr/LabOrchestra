// Copies the built demo (client/dist-demo) into the website's repository, where it is served at laborchestra.com/demo/:
//   pnpm build:demo && pnpm publish-demo
// The website's repository is cloned into website/ of this checkout (git-ignored through .git/info/exclude); another folder:
// node publish-demo.mjs <folder> or LABORCHESTRA_WEBSITE_DEMO=<folder>. The folder is emptied first. Nothing is committed.
// The demo keeps its page in the address' fragment and loads its files relative to itself, so it needs no fallback and works at any address.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const dist = path.join(here, 'dist-demo');
const inCheckout = path.resolve(here, '../website/site/demo');
const given = process.argv[2] ?? process.env.LABORCHESTRA_WEBSITE_DEMO ?? (fs.existsSync(path.dirname(inCheckout)) ? inCheckout : '');
if (!given) throw new Error('name the folder: node publish-demo.mjs <website>/site/demo (there is no website/ in this checkout)');
const target = path.resolve(given);
if (!fs.existsSync(path.join(dist, 'index.html'))) throw new Error('client/dist-demo is empty: run pnpm build:demo first');
if (path.basename(target) !== 'demo') throw new Error(`${target} does not end in "demo": refusing to empty it`);
fs.rmSync(target, { recursive: true, force: true });
fs.cpSync(dist, target, { recursive: true });
// the shims of the runtime widgets and the app's own manifest are of no use here
fs.rmSync(path.join(target, '_lo'), { recursive: true, force: true });
fs.rmSync(path.join(target, 'manifest.webmanifest'), { force: true });
console.log(`copied ${dist} to ${target}`);
