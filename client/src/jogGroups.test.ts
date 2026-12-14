import assert from 'node:assert/strict';
import { test } from 'node:test';
import { assign, defaultGroups, moveControl } from './jogGroups.ts';
import type { DeviceInfo } from './store.ts';

const stage = (count: number) => ({ status: 'ready', error: null, revision: 1, schema: { profiles: [{ name: 'positioner', version: 1 }] }, state: { channels: Array.from({ length: count }, () => ({ type: 'linear', unit: 'um' })) } }) as unknown as DeviceInfo;

test('puts a device\'s channels in threes: a pad and a vertical control, an XYZ stage each', () => {
	assert.deepEqual(defaultGroups('s', stage(1))[0]!.controls, [{ kind: 'horizontal', x: { device: 's', channel: 0 } }]);
	assert.deepEqual(defaultGroups('s', stage(2))[0]!.controls.map((c) => c.kind), ['pad']);
	assert.deepEqual(defaultGroups('s', stage(3))[0]!.controls.map((c) => c.kind), ['pad', 'vertical']);
	const two = defaultGroups('s', stage(6));
	assert.deepEqual(two.map((g) => g.name), ['Stage 1', 'Stage 2']);
	assert.deepEqual(two[1]!.controls, [{ kind: 'pad', x: { device: 's', channel: 3 }, y: { device: 's', channel: 4 } }, { kind: 'vertical', y: { device: 's', channel: 5 } }]);
});

test('a channel dragged from one slot onto a filled one swaps the two; a control moves into another group', () => {
	const groups = defaultGroups('s', stage(6));
	const swapped = assign(groups, { group: 1, control: 1, axis: 'y' }, { device: 's', channel: 0 }, { group: 0, control: 0, axis: 'x' });
	assert.deepEqual(swapped[1]!.controls[1]!.y, { device: 's', channel: 0 });
	assert.deepEqual(swapped[0]!.controls[0]!.x, { device: 's', channel: 5 });
	assert.deepEqual(groups[0]!.controls[0]!.x, { device: 's', channel: 0 }); // the groups given stay as they were
	const moved = moveControl(groups, { group: 0, control: 0 }, { group: 0, index: 2 });
	assert.deepEqual(moved[0]!.controls.map((c) => c.kind), ['vertical', 'pad']);
	const across = moveControl(groups, { group: 0, control: 1 }, { group: 1, index: 0 });
	assert.deepEqual([across[0]!.controls.length, across[1]!.controls.map((c) => c.kind)], [1, ['vertical', 'pad', 'vertical']]);
});
