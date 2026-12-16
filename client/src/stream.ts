import { HubConnection, HubConnectionBuilder, HubConnectionState } from '@microsoft/signalr';
import { MessagePackHubProtocol } from '@microsoft/signalr-protocol-msgpack';
import { getToken, isDemo, PROTOCOL } from './store';

/** The numbers of a frame, as a typed array of the frame's `dtype`. */
export type StreamData = Float32Array | Float64Array | Int8Array | Uint8Array | Int16Array | Uint16Array | Int32Array | Uint32Array;

/** What every frame's meta says about its data (numpy's names, as an array in an action's result): `dtype` the element type (`<f4` float32, `|u1`
 * bytes, `<u2` unsigned 16 bit; little endian) and `shape` the length of each axis, the last one fastest. The rest is the stream's own. */
export type StreamMeta = { dtype: string; shape: number[] } & Record<string, any>;

export type StreamFrame = { sequence: number; meta: StreamMeta; /** the numbers, of the type `meta.dtype` says */ data: StreamData; /** the same bytes as they came */ bytes: Uint8Array };

const ARRAYS: Record<string, { new (buffer: ArrayBuffer, offset: number, length: number): StreamData; BYTES_PER_ELEMENT: number }> = {
	f4: Float32Array, f8: Float64Array, i1: Int8Array, u1: Uint8Array, i2: Int16Array, u2: Uint16Array, i4: Int32Array, u4: Uint32Array,
};

/** The bytes as a typed array of the dtype (`<f4`, `|u1`, `<u2`, ...; little endian, as every platform with a browser is); unknown types stay bytes. */
export function typedArray(bytes: Uint8Array, dtype: string | undefined): StreamData {
	const Type = ARRAYS[(dtype ?? '<f4').replace(/^[<>|=]/, '')] ?? Uint8Array;
	return new Type(bytes.buffer as ArrayBuffer, bytes.byteOffset, Math.floor(bytes.byteLength / Type.BYTES_PER_ELEMENT));
}

type Handle = {
	id: string | null;
	device: string;
	stream: string;
	params: Record<string, unknown>;
	latest: StreamFrame | null;
	scheduled: boolean;
	onFrame: (frame: StreamFrame) => void;
	closed: boolean;
};

/** A notification to the server that is simply dropped while the connection is down (the server knows nothing of us then anyway). */
function tell(hub: HubConnection, method: string, ...args: unknown[]) {
	if (hub.state === HubConnectionState.Connected) hub.send(method, ...args).catch(() => undefined);
}

const handles = new Set<Handle>();
let connection: Promise<HubConnection> | null = null;

function connect(): Promise<HubConnection> {
	if (connection) return connection;
	connection = (async () => {
		const hub = new HubConnectionBuilder()
			.withUrl(`/hub/streaming?client=ui&protocol=${PROTOCOL}`, { accessTokenFactory: getToken })
			.withHubProtocol(new MessagePackHubProtocol())
			.withAutomaticReconnect({ nextRetryDelayInMilliseconds: () => 1000 })
			.build();
		hub.on('frame', (id: string, sequence: number, meta: Record<string, any>, data: Uint8Array) => {
			const handle = [...handles].find((h) => h.id === id);
			if (!handle) return;
			// the bytes of a message are not aligned for a Float32Array: copy them once
			const copy = data.slice();
			handle.latest = { sequence, meta: meta as StreamMeta, data: typedArray(copy, meta.dtype), bytes: copy };
			// at once: this is how the server learns the round trip time (drawing may take longer)
			tell(hub, 'received', id, sequence);
			schedule(handle, hub);
		});
		// the server forgets our subscriptions when the connection is lost: subscribe again
		hub.onreconnected(() => void Promise.all([...handles].map((h) => subscribe(hub, h))));
		for (;;) {
			try {
				await hub.start();
				return hub;
			} catch {
				await new Promise((resolve) => setTimeout(resolve, 1000));
			}
		}
	})();
	return connection;
}

/** Draws only the newest frame, when the screen refreshes, and then says so: the frames in between count as done as well. */
function schedule(handle: Handle, hub: HubConnection) {
	if (handle.scheduled) return;
	handle.scheduled = true;
	requestAnimationFrame(() => {
		handle.scheduled = false;
		const frame = handle.latest;
		handle.latest = null;
		if (!frame || handle.closed) return;
		handle.onFrame(frame);
		if (handle.id) tell(hub, 'ack', handle.id, frame.sequence); // a hidden tab never gets here: no frames are sent to it
	});
}

async function subscribe(hub: HubConnection, handle: Handle) {
	handle.id = null;
	// A device that is still starting (or starting again) has no stream yet: try again until it has, as long as somebody wants the frames.
	for (let attempt = 0; ; attempt++) {
		try {
			handle.id = await hub.invoke<string>('subscribe', handle.device, handle.stream, handle.params, 8, 30);
			if (handle.closed) void hub.invoke('unsubscribe', handle.id).catch(() => undefined); // closed while we waited
			return;
		} catch (e) {
			if (handle.closed || hub.state !== 'Connected') return; // a reconnect subscribes again
			if (!/LookupError/.test(String(e))) return;
			await new Promise((resolve) => setTimeout(resolve, Math.min(500 * 2 ** Math.min(attempt, 3), 4000)));
			if (handle.closed) return;
		}
	}
}

export type StreamSubscription = { update: (params: Record<string, unknown>) => void; close: () => void };

/** Frames of a stream of a device (see the display stream of the oscilloscope); one frame per screen refresh at most. */
export function subscribeStream(device: string, stream: string, params: Record<string, unknown>, onFrame: (frame: StreamFrame) => void): StreamSubscription {
	if (isDemo()) return subscribeInDemo(device, stream, params, onFrame);
	const handle: Handle = { id: null, device, stream, params, latest: null, scheduled: false, onFrame, closed: false };
	handles.add(handle);
	void connect().then((hub) => (handle.closed ? undefined : subscribe(hub, handle).catch(() => undefined)));
	return {
		update(next) {
			handle.params = next;
			if (handle.id) void connect().then((hub) => hub.invoke('update_subscription', handle.id, next)).catch(() => undefined); // after a reconnect it subscribes again with the new parameters
		},
		close() {
			handle.closed = true;
			handles.delete(handle);
			const id = handle.id;
			if (id) void connect().then((hub) => hub.invoke('unsubscribe', id)).catch(() => undefined);
		},
	};
}

/** The demo makes its frames in the browser (demo/streams.ts, loaded only there). */
function subscribeInDemo(device: string, stream: string, params: Record<string, unknown>, onFrame: (frame: StreamFrame) => void): StreamSubscription {
	const subscription = import('./demo/streams').then((m) => m.subscribeDemoStream(device, stream, params, onFrame));
	return {
		update: (next) => void subscription.then((s) => s.update(next)),
		close: () => void subscription.then((s) => s.close()),
	};
}
