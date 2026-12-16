import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ago, axisRange, decadeTicks, drawable, logTicks, niceTicks, drawSeries, spreadText, summarize, type Point } from './trace.ts';

const series = (values: number[], step = 600, start = 1_000_000): Point[] => values.map((v, i) => [start + i * step, v]);

test('summary: min, max and last', () => {
	const s = summarize(series([1, 2, 3, 4, 5, 6, 7]), false)!;
	assert.deepEqual([s.min, s.max, s.last], [1, 7, 7]);
	assert.equal(summarize([], false), null);
});

test('on a logarithmic axis values <= 0 are left out', () => {
	const s = summarize(series([1e-6, 0, -3, 2e-6, 4e-6, 8e-6, 1.6e-5], 1200), true)!;
	assert.equal(s.min, 1e-6);
	assert.equal(drawable(series([0, -1, NaN, Infinity, 3]), true).length, 1);
	assert.equal(drawable(series([0, -1, 3]), false).length, 3);
});

test('ticks are round numbers inside the range', () => {
	assert.deepEqual(niceTicks(8.9, 9.1, 4), [8.9, 8.95, 9, 9.05, 9.1]);
	assert.deepEqual(niceTicks(0, 10, 5), [0, 2, 4, 6, 8, 10]);
	assert.deepEqual(niceTicks(5, 5, 4), [5]);
	assert.deepEqual(decadeTicks(3e-7, 0.04), [1e-7, 1e-6, 1e-5, 1e-4, 1e-3, 1e-2, 1e-1]);
});

test('the axis has room around the data, also for a flat series', () => {
	const [lo, hi] = axisRange(10, 20, false);
	assert.ok(lo < 10 && hi > 20 && lo > 8);
	const [flatLo, flatHi] = axisRange(7, 7, false);
	assert.ok(flatLo < 7 && flatHi > 7);
	const [logLo, logHi] = axisRange(1e-6, 1e-3, true);
	assert.ok(logLo < 1e-6 && logHi > 1e-3);
	const [flatLogLo, flatLogHi] = axisRange(5, 5, true);
	assert.ok(flatLogLo < 5 && flatLogHi > 5);
});

test('a value that does not change is held up to now; with no points the live value fills the range; a short history starts at its first point', () => {
	const now = 2_000_000;
	assert.deepEqual(drawSeries([[now - 500, 3]], 3, now, 3600, false), { data: [[now - 500, 3], [now, 3]], from: now - 500 });
	assert.deepEqual(drawSeries([], 7, now, 3600, false), { data: [[now - 3600, 7], [now, 7]], from: now - 3600 });
	assert.deepEqual(drawSeries([], null, now, 3600, false).data, []);
	assert.deepEqual(drawSeries([], -1, now, 3600, true).data, []); // not drawable on a log axis
	const long = drawSeries([[now - 7200, 1], [now - 100, 2]], 2.5, now, 3600, false);
	assert.equal(long.from, now - 3600); // the range is the limit
	assert.deepEqual(long.data.at(-1), [now, 2.5]); // up to the live value
});

test('log ticks: decades, or round numbers inside one decade', () => {
	assert.deepEqual(logTicks(2e-7, 5e-3, 4), [1e-6, 1e-5, 1e-4, 1e-3]);
	assert.deepEqual(logTicks(1.5e-8, 1.7e-8, 3).length > 1, true);
});

test('how long ago', () => {
	assert.deepEqual([ago(2), ago(46), ago(180), ago(7200)], ['just now', '46 s ago', '3 min ago', '2 h ago']);
});

test('the spread has the decimals of the value, at most two significant digits, and is a factor on a log axis', () => {
	assert.equal(spreadText(0.034, false, '9.0'), '± 0.0');
	assert.equal(spreadText(1.234, false, '22.15'), '± 1.2');
	assert.equal(spreadText(0.0123, false, '4.927'), '± 0.012');
	assert.equal(spreadText(37, false, '1000'), '± 37');
	assert.equal(spreadText(0, false, '9.0'), '± 0.0');
	assert.equal(spreadText(0.0025, false, '3.57\u2009×\u200910⁻²'), '± 2.5\u2009×\u200910⁻³'); // scientific beside a scientific value
	assert.equal(spreadText(1.0234, true, '1.73 × 10⁻⁸'), '×/÷ 1.023');
	assert.equal(spreadText(1.26, true, ''), '×/÷ 1.26');
	assert.equal(spreadText(1.00004, true, ''), '×/÷ 1.000');
	assert.equal(spreadText(130, true, ''), '×/÷ 130');
	assert.ok(Math.abs(summarize([[0, 1e-8], [60, 1e-6]], true)!.spread - 10) < 1e-9);
});
