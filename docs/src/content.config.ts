import { defineCollection, z } from 'astro:content';
import { docsLoader } from '@astrojs/starlight/loaders';
import { docsSchema } from '@astrojs/starlight/schema';

export const collections = {
	// `sources`: the code a page describes (paths or globs from the repository root). `node gen/check-sources.mjs` names the pages
	// whose sources a change touched, so that they are updated together with the code.
	docs: defineCollection({ loader: docsLoader(), schema: docsSchema({ extend: z.object({ sources: z.array(z.string()).optional() }) }) }),
};
