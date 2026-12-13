import assert from 'node:assert/strict';
import { test } from 'node:test';
import { checkLabels, labelsFrom, labelsToOption, snakeName, withFallback } from './channelNames.ts';

test('the name in scripts is made from the label as the host makes it', () => {
	assert.equal(snakeName('Fore vacuum'), 'fore_vacuum');
	assert.equal(snakeName('N₂ line'), 'n2_line');
	assert.equal(snakeName('Kühler'), 'kuhler');
	assert.equal(snakeName('1st'), 'channel_1st');
	assert.equal(snakeName('—'), '');
});

test('labels that clash keep the defaults and say why, in every list of the device', () => {
	const lists = [{ path: 'inputs.channels', count: 2 }, { path: 'outputs.channels', count: 1 }];
	const rows = checkLabels(lists, { 'inputs.channels': ['Photodiode', 'PMT'], 'outputs.channels': ['photodiode'] }, ['set_voltage']);
	assert.deepEqual(rows.map((r) => [r.name, r.label]), [['photodiode', 'Photodiode'], ['pmt', 'PMT'], ['outputs_0', 'Outputs 0']]);
	assert.match(rows[2]!.problem!, /like another channel/);
	assert.match(checkLabels([{ path: 'channels', count: 1 }], { channels: ['Set voltage'] }, ['set_voltage'])[0]!.problem!, /an action/);
	assert.match(checkLabels([{ path: 'channels', count: 1 }], { channels: ['State'] }, [])[0]!.problem!, /device itself/);
});

test('the option is a list for the top-level channels, an object by path otherwise, and nothing without labels', () => {
	assert.deepEqual(labelsToOption({ channels: ['A', '', ''] }), ['A']);
	assert.deepEqual(labelsToOption({ channels: [''], 'generator.channels': ['RF out'] }), { 'generator.channels': ['RF out'] });
	assert.equal(labelsToOption({ channels: ['', ' '] }), null);
	assert.deepEqual(labelsFrom(['A', null]), { channels: ['A', ''] });
});

test('a typed label keeps the labels of the driver for the other channels', () => {
	const fallback = { channels: ['Fore vacuum', 'Chamber'] };
	assert.deepEqual(labelsToOption(withFallback({ channels: ['', 'Main chamber'] }, fallback)), ['Fore vacuum', 'Main chamber']);
	assert.deepEqual(labelsToOption(withFallback({ channels: ['Turbo side'] }, fallback)), ['Turbo side', 'Chamber']);
	assert.equal(labelsToOption(withFallback({ channels: ['', ''] }, fallback)), null); // nothing typed: the driver's own stay its own
});
