import assert from 'node:assert/strict';
import { test } from 'node:test';
import { formatSizeMb, parseFrequency, parseSI, parseSizeMb, unitFor } from './format.ts';

const units = { 'channels.*.pressure': 'mbar', theta: 'rad' };

test('a list index in the path matches the star of the schema', () => {
	assert.equal(unitFor(units, 'channels.0.pressure'), 'mbar');
	assert.equal(unitFor(units, 'channels.12.pressure'), 'mbar');
	assert.equal(unitFor(units, 'theta'), 'rad');
});

test('fields without a unit have none', () => {
	assert.equal(unitFor(units, 'channels.0.status'), undefined);
	assert.equal(unitFor(undefined, 'theta'), undefined);
	assert.equal(unitFor(units, 'channels.pressure'), undefined);
});

test('parseFrequency understands SI prefixes and plain numbers', () => {
	assert.equal(parseFrequency('867 kHz'), 867e3);
	assert.equal(parseFrequency('1,5MHz'), 1.5e6);
	assert.equal(parseFrequency('2e6'), 2e6);
	assert.equal(parseFrequency(' 100 Hz '), 100);
	assert.ok(Number.isNaN(parseFrequency('fast')));
	assert.ok(Number.isNaN(parseFrequency('')));
	assert.equal(parseSI('200 µs', 's'), 2e-4);
	assert.equal(parseSI('3 m', 'm'), 3); // the unit, not milli
	assert.equal(parseSI('3 mm', 'm'), 3e-3);
});

test('a size is typed with or without a suffix and means megabytes (1 GB = 1024 MB)', () => {
	assert.equal(parseSizeMb('1024'), 1024);
	assert.equal(parseSizeMb('1024 MB'), 1024);
	assert.equal(parseSizeMb('512 M'), 512);
	assert.equal(parseSizeMb('3GB'), 3072);
	assert.equal(parseSizeMb('1.5 gb'), 1536);
	assert.equal(parseSizeMb('1,5 G'), 1536);
	assert.equal(parseSizeMb('2 GiB'), 2048);
	assert.equal(parseSizeMb('1 TB'), 1024 * 1024);
	assert.equal(parseSizeMb('2048 K'), 2);
	assert.equal(parseSizeMb('0'), 0);
	for (const bad of ['', 'GB', 'abc', '5 PB', '-3', '1e3 MB', '1 2']) assert.ok(Number.isNaN(parseSizeMb(bad)), bad);
});

test('a size is shown in the form that parseSizeMb reads back', () => {
	assert.equal(formatSizeMb(1024), '1 GB');
	assert.equal(formatSizeMb(512), '512 MB');
	assert.equal(formatSizeMb(1536), '1.5 GB');
	assert.equal(formatSizeMb(100), '100 MB');
	assert.equal(formatSizeMb(1024 * 1024), '1 TB');
	for (const mb of [100, 250.5, 512, 1024, 1536, 3072, 1024 * 1024]) assert.equal(parseSizeMb(formatSizeMb(mb)), mb);
});
