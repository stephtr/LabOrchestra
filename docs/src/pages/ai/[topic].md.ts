import { guides } from '../../ai-guides';

export function getStaticPaths() {
	return guides.map((g) => ({ params: { topic: g.topic }, props: { body: g.body } }));
}

/** One guide as plain Markdown. */
export function GET({ props }: { props: { body: string } }) {
	return new Response(props.body, { headers: { 'Content-Type': 'text/markdown; charset=utf-8' } });
}
