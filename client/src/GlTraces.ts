/** The traces of the oscilloscope drawn by the graphics card (WebGL line strips), as in the old version: a few thousand points per channel
 * are a few milliseconds on a 2D canvas, but the GPU does it without taking the page's time. The axes, grid and labels stay on the 2D canvas
 * above this one. `null` from `createGlTraces` means no WebGL: the widget then draws the traces itself. */
export type GlTraces = {
	/** Draws the lines: `lines` are the points of each trace in the plot's own coordinates (-1 to 1 in both directions), x first. */
	render(lines: { color: string; points: Float32Array }[], plot: { left: number; top: number; width: number; height: number }, size: { width: number; height: number; ratio: number }): void;
	/** A buffer for the points of the row-th line, reused from frame to frame (no new memory per frame): valid until the next call for that row. */
	points(row: number, length: number): Float32Array;
	dispose(): void;
};

const VERTEX = 'attribute vec2 p; void main() { gl_Position = vec4(p, 0.0, 1.0); }';
const FRAGMENT = 'precision lowp float; uniform vec4 c; void main() { gl_FragColor = c; }';

function compile(gl: WebGLRenderingContext, type: number, source: string): WebGLShader {
	const shader = gl.createShader(type)!;
	gl.shaderSource(shader, source);
	gl.compileShader(shader);
	if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader) ?? 'shader');
	return shader;
}

function rgba(color: string): [number, number, number, number] {
	const m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(color);
	return m ? [parseInt(m[1]!, 16) / 255, parseInt(m[2]!, 16) / 255, parseInt(m[3]!, 16) / 255, 1] : [0.5, 0.5, 0.5, 1];
}

export function createGlTraces(canvas: HTMLCanvasElement): GlTraces | null {
	try {
		// preserveDrawingBuffer: the picture stays when nothing is drawn (the browser test reads it, and a repaint of the page does not blank it)
		const gl = canvas.getContext('webgl', { antialias: true, premultipliedAlpha: true, preserveDrawingBuffer: true });
		if (!gl) return null;
		const program = gl.createProgram()!;
		gl.attachShader(program, compile(gl, gl.VERTEX_SHADER, VERTEX));
		gl.attachShader(program, compile(gl, gl.FRAGMENT_SHADER, FRAGMENT));
		gl.linkProgram(program);
		if (!gl.getProgramParameter(program, gl.LINK_STATUS)) return null;
		const position = gl.getAttribLocation(program, 'p');
		const color = gl.getUniformLocation(program, 'c');
		const buffer = gl.createBuffer();
		const scratch: Float32Array[] = [];
		return {
			points(row, length) {
				if (!scratch[row] || scratch[row]!.length < length) scratch[row] = new Float32Array(length);
				return scratch[row]!.subarray(0, length);
			},
			render(lines, plot, size) {
				const w = Math.round(size.width * size.ratio), h = Math.round(size.height * size.ratio);
				if (canvas.width !== w || canvas.height !== h) {
					canvas.width = w;
					canvas.height = h;
				}
				gl.viewport(0, 0, w, h);
				gl.clearColor(0, 0, 0, 0);
				gl.clear(gl.COLOR_BUFFER_BIT);
				// a window so small that the plot has no room (its margins take everything): nothing to draw, and a negative viewport is an error
				if (plot.width < 1 || plot.height < 1 || w < 1 || h < 1) return;
				// only the plot area: the viewport is its rectangle (y counted from below), so lines are cut at its edge
				gl.viewport(Math.round(plot.left * size.ratio), Math.round((size.height - plot.top - plot.height) * size.ratio), Math.round(plot.width * size.ratio), Math.round(plot.height * size.ratio));
				gl.useProgram(program);
				gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
				gl.enableVertexAttribArray(position);
				gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);
				for (const line of lines) {
					gl.bufferData(gl.ARRAY_BUFFER, line.points, gl.DYNAMIC_DRAW);
					gl.uniform4fv(color, rgba(line.color));
					gl.drawArrays(gl.LINE_STRIP, 0, line.points.length / 2);
				}
			},
			dispose() {
				gl.deleteBuffer(buffer);
				gl.deleteProgram(program);
			},
		};
	} catch {
		return null; // no WebGL, or a shader the card does not take: the 2D canvas draws
	}
}
