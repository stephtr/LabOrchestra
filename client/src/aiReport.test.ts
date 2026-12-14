import assert from 'node:assert/strict';
import { test } from 'node:test';
import { aiReportText, MAX_LOG_LINES } from './aiReport.ts';

test('what failed, the facts, the error, the log and the hints', () => {
	const text = aiReportText(
		{ title: 'The device pressure is in error', context: [['device', 'pressure'], ['file', 'devices/p.py'], ['description', null]], error: 'ValueError: no port', traceback: 'Traceback (most recent call last):\n  File "p.py", line 3', logSource: 'device:pressure', file: 'devices/p.py' },
		{ version: '0.1.0', workspace: '/lab/ws' },
		[{ time: '2026-12-10T14:03:02.1234567+01:00', level: 'warning', message: 'retrying', traceback: null }],
	);
	assert.match(text, /^The device pressure is in error \(LabOrchestra 0\.1\.0, workspace \/lab\/ws\)\./);
	assert.match(text, /- device: pressure\n- file: devices\/p\.py/);
	assert.ok(!text.includes('description'), 'empty facts are left out');
	assert.match(text, /Error:\n```text\nValueError: no port\n```/);
	assert.match(text, /Traceback:\n```text\nTraceback \(most recent call last\)/);
	assert.match(text, /Recent log of device:pressure \(oldest first\):\n```text\n14:03:02\.123 WARNING retrying\n```/);
	assert.match(text, /`laborchestra check devices\/p\.py`/);
});

test('a traceback already in the error is not repeated, the log is cut to the latest lines, and backticks in text do not end the block', () => {
	const logs = Array.from({ length: MAX_LOG_LINES + 10 }, (_, i) => ({ time: `T00:00:${i}`, level: 'info', message: `line ${i}` }));
	const text = aiReportText({ title: 'x', error: 'boom ``` here\nTraceback: t', traceback: 'Traceback: t', logSource: 's' }, {}, logs);
	assert.ok(!text.includes('Traceback:\n'));
	assert.ok(!text.includes('line 9\n') && text.includes(`line ${MAX_LOG_LINES + 9}`));
	assert.match(text, /````text\nboom ``` here/);
	assert.match(text, /^x \(LabOrchestra\)\./);
});

test('a long log entry keeps its end: the last line of a traceback is the error', () => {
	const traceback = `Traceback (most recent call last):\n${'  File "worker.py", line 1, in _main\n'.repeat(40)}RuntimeError: SmarAct's library SmarActCTL was not found`;
	const text = aiReportText({ title: 'x', error: 'e', logSource: 's' }, {}, [{ time: 'T00:00:01', level: 'error', message: 'connect() failed', traceback }]);
	assert.match(text, /characters left out/);
	assert.match(text, /RuntimeError: SmarAct's library SmarActCTL was not found\n```/);
});
