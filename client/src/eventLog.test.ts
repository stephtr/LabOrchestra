import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { EventLogInfo } from './api.ts';
import { whatSavingDeletes } from './eventLog.ts';

const MB = 2 ** 20;
const info = (over: Partial<EventLogInfo> = {}): EventLogInfo => ({ max_mb: 1024, default_mb: 1024, least_mb: 100, used_bytes: 600 * MB, file_bytes: 700 * MB, logs_bytes: 0, logs_files: 0, logs_days: 30, events_days: 90, history_days: 30, default_history_days: 30, history_days_fixed: null, fixed: null, ...over });

test('nothing is announced when the new values keep everything that is there', () => {
	assert.deepEqual(whatSavingDeletes(info(), 1024, 30), []);
	assert.deepEqual(whatSavingDeletes(info(), 600, 30), []); // exactly what it holds
	assert.deepEqual(whatSavingDeletes(info(), 0, 60), []); // no limit, a longer history
});

test('a limit below what the log holds says how much goes (down to 90 % of the limit)', () => {
	const [note, ...rest] = whatSavingDeletes(info(), 500, 30);
	assert.equal(rest.length, 0);
	assert.match(note!, /holds 600 MB, more than the new limit.*about 150 MB/); // 600 - 0.9 * 500
});

test('fewer days of history are announced, and a value that cannot be changed is not', () => {
	assert.match(whatSavingDeletes(info(), 1024, 7)[0]!, /older than 7 days is deleted now/);
	assert.deepEqual(whatSavingDeletes(info({ history_days_fixed: 'fixed' }), 1024, 7), []);
	assert.deepEqual(whatSavingDeletes(info({ fixed: 'fixed' }), 100, 30), []);
	assert.equal(whatSavingDeletes(info(), 100, 7).length, 2);
});
