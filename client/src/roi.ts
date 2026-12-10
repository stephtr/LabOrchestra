/** The readout region of a camera snapped to its steps, as the server does it (`CameraInfo.Snap` in the SDK): offsets rounded down to their step, sizes
 *  rounded up to the minimum plus a multiple of their step, never larger than the sensor (then moved back onto it). So the rectangle drawn on the picture
 *  shows the region the camera will take. */
export type RoiLimits = { x_step: number; y_step: number; width_step: number; height_step: number; min_width: number; min_height: number };
export type Roi = { x: number; y: number; width: number; height: number };

function axis(start: number, length: number, sensor: number, offsetStep: number, min: number, sizeStep: number): [number, number] {
	offsetStep = Math.max(1, offsetStep); sizeStep = Math.max(1, sizeStep);
	min = Math.min(Math.max(1, min), sensor);
	const largest = min + Math.floor((sensor - min) / sizeStep) * sizeStep;
	const end = Math.min(Math.max(start + Math.max(1, length), 1), sensor);
	start = Math.min(Math.max(start, 0), sensor - 1);
	let position = Math.floor(start / offsetStep) * offsetStep;
	const need = end - position;
	const size = Math.min(need <= min ? min : min + Math.ceil((need - min) / sizeStep) * sizeStep, largest);
	if (position + size > sensor) position = Math.floor((sensor - size) / offsetStep) * offsetStep;
	return [position, size];
}

export function snapRoi(x: number, y: number, width: number, height: number, sensorWidth: number, sensorHeight: number, limits: RoiLimits | null | undefined): Roi {
	const l = limits ?? { x_step: 1, y_step: 1, width_step: 1, height_step: 1, min_width: 1, min_height: 1 };
	const [sx, sw] = axis(Math.round(x), Math.round(width), sensorWidth, l.x_step, l.min_width, l.width_step);
	const [sy, sh] = axis(Math.round(y), Math.round(height), sensorHeight, l.y_step, l.min_height, l.height_step);
	return { x: sx, y: sy, width: sw, height: sh };
}
