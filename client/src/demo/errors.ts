/** The demo has no server behind it: a method it does not answer says so. */
export class NotInTheDemo extends Error {
	constructor(what: string) {
		super(`${what} is not available in the demo. It runs on simulated instruments in your browser, without a server.`);
	}
}

/** What a server says for an id or name that does not exist. */
export class LookupError extends Error {}
