import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

const server = process.env.LABORCHESTRA_SERVER ?? 'http://127.0.0.1:5095';

export default defineConfig(({ mode }) => ({
	base: mode === 'demo' ? './' : '/', // the demo is static files: it works at any address (its pages are in the fragment, `/#/devices`)
	plugins: [
		react(),
		tailwindcss(),
		{
			// the demo is a web page of its own, not the installable app: no manifest, a title of its own
			name: 'laborchestra-demo-page',
			transformIndexHtml: (html) => (mode === 'demo'
				? html.replace(/\s*<link rel="manifest"[^>]*>/, '').replace('<title>LabOrchestra</title>', '<title>LabOrchestra demo: a lab on simulated instruments</title>\n\t\t<meta name="description" content="The LabOrchestra dashboard running in your browser on simulated instruments: oscilloscopes, vacuum pumps, stages and a camera. Nothing is installed." />')
				: html),
		},
	],
	server: {
		fs: { allow: ['..'] }, // the logos are in docs/assets
		proxy: {
			'/hub': {
				target: server,
				ws: true,
				// development only: the server accepts browsers only from its own origin
				configure: (proxy) => {
					proxy.on('proxyReqWs', (request) => request.setHeader('origin', server));
					proxy.on('proxyReq', (request) => request.setHeader('origin', server));
				},
			},
		},
	},
}));
