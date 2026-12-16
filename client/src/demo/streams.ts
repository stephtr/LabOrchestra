// The demo's streams: frames made in the browser for whoever subscribes (the display of the oscilloscopes), about thirty a second while
// the page is visible, as a server would send them to a client that keeps up.
import type { StreamFrame, StreamSubscription } from '../stream';
import { CameraSimulation } from './camera';
import { demoHub } from './hub';
import { ScopeSimulation } from './scope';

const scopes = new Map<string, ScopeSimulation>();
const cameras = new Map<string, CameraSimulation>();
const FRAME_MS = 33;

function scopeOf(id: string): ScopeSimulation {
	let scope = scopes.get(id);
	if (!scope) {
		const device = demoHub().device(id);
		if (!device) throw new Error(`There is no device ${id}`);
		scope = new ScopeSimulation(device);
		device.onReset = () => scope!.reset();
		scopes.set(id, scope);
	}
	return scope;
}

function cameraOf(id: string): CameraSimulation {
	let camera = cameras.get(id);
	if (!camera) {
		const device = demoHub().device(id);
		if (!device) throw new Error(`There is no device ${id}`);
		camera = new CameraSimulation(device);
		cameras.set(id, camera);
	}
	return camera;
}

export function subscribeDemoStream(device: string, stream: string, params: Record<string, unknown>, onFrame: (frame: StreamFrame) => void): StreamSubscription {
	let current = params;
	let changed = true; // new parameters: a stopped device renders its last moment once more (the server does the same)
	const make = (): StreamFrame | null => {
		const again = changed;
		changed = false;
		if (stream === 'display') return scopeOf(device).frame(current, again);
		if (stream === 'image') return cameraOf(device).frame(current, again);
		return null;
	};
	const timer = setInterval(() => {
		if (document.hidden) return;
		const frame = make();
		if (frame) onFrame(frame);
	}, FRAME_MS);
	return { update: (next) => { current = next; changed = true; }, close: () => clearInterval(timer) };
}
