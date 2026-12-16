import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { defaultText, helpText, isChanged, optionLabel, reset, splitOptions, suggestId } from './optionForm.ts';
import type { Param } from './store.ts';

const p = (name: string, extra: Partial<Param> = {}): Param => ({ name, type: 'str', default: '', required: false, ...extra });

describe('optionLabel', () => {
	it('puts a name in words and takes the unit of _s', () => {
		assert.deepEqual(optionLabel('poll_s'), { label: 'Poll', unit: 's' });
		assert.deepEqual(optionLabel('move_timeout_s'), { label: 'Move timeout', unit: 's' });
		assert.deepEqual(optionLabel('baudrate'), { label: 'Baudrate', unit: null });
		assert.deepEqual(optionLabel('simulate_fault', 'simulate_'), { label: 'Fault', unit: null });
	});
});

describe('help and defaults', () => {
	it('capitalises the comment and shows the default', () => {
		assert.equal(helpText(' how often it is read'), 'How often it is read');
		assert.equal(helpText(''), null);
		assert.equal(helpText('with `simulate`: how many gauges'), 'How many gauges');
		assert.equal(defaultText(p('x', { required: true })), 'required');
		assert.equal(defaultText(p('x', { default: 9600, type: 'int' })), '9600');
		assert.equal(defaultText(p('x', { default: '' })), 'not set');
	});
	it('knows a changed option and puts it back', () => {
		const n = p('baudrate', { type: 'int', default: 9600 });
		assert.equal(isChanged(n, { text: '', checked: false, touched: false, secret: null }), false);
		assert.equal(isChanged(n, { text: '19200', checked: false, touched: false, secret: null }), true);
		const b = p('simulate', { type: 'bool', default: false });
		assert.equal(isChanged(b, { text: '', checked: false, touched: true, secret: null }), false);
		assert.equal(isChanged(b, { text: '', checked: true, touched: true, secret: null }), true);
		assert.deepEqual(reset(b), { text: '', checked: false, touched: false, secret: null });
	});
});

describe('splitOptions', () => {
	const params = [
		p('port', { choices: 'serial_ports' }), p('baudrate', { type: 'int', default: 9600 }), p('simulate', { type: 'bool', default: false }),
		p('simulate_fault', { type: 'bool', default: false }), p('poll_s', { type: 'float', default: 1 }), p('refresh_s', { type: 'float', default: 10 }),
		p('silence_s', { type: 'float', default: 5 }), p('channel_count', { type: 'int', default: 2 }), p('channel_names', { type: 'json' }),
	];
	const names = (list: Param[]) => list.map((x) => x.name);
	it('shows the port first and the simulation only when it is on', () => {
		const off = splitOptions(params, false, () => false);
		assert.equal(off.simulate?.name, 'simulate');
		assert.deepEqual(names(off.main), ['port']);
		assert.deepEqual(names(off.more), ['baudrate', 'poll_s', 'refresh_s', 'silence_s', 'channel_count']);
		const on = splitOptions(params, true, () => false);
		assert.deepEqual(names(on.simulation), ['simulate_fault']);
		assert.deepEqual(names(on.main), []);
		assert.deepEqual(names(off.simulation), []);
		assert.deepEqual(names(on.more), ['port', 'baudrate', 'poll_s', 'refresh_s', 'silence_s', 'channel_count']);
	});
	it('keeps a changed simulation option and shows a short list whole', () => {
		assert.ok(names(splitOptions(params, false, (x) => x.name === 'simulate_fault').more).includes('simulate_fault'));
		const short = splitOptions([p('noise', { type: 'float' }), p('rate', { type: 'float' })], false, () => false);
		assert.deepEqual(names(short.main), ['noise', 'rate']);
		assert.deepEqual(short.more, []);
	});
});

describe('suggestId', () => {
	it('starts from the driver or the file, without the maker, and avoids ids that are taken', () => {
		assert.equal(suggestId('pfeiffer_tpg', 'Pfeiffer', []), 'tpg');
		assert.equal(suggestId('rohde_schwarz_sma100b', 'Rohde & Schwarz', []), 'sma100b');
		assert.equal(suggestId('simulated_oscilloscope', null, ['oscilloscope']), 'oscilloscope_2');
		assert.equal(suggestId('devices/power_meter.py', null, []), 'power_meter');
		assert.equal(suggestId('picoscope', 'Pico Technology', ['picoscope', 'picoscope_2']), 'picoscope_3');
		assert.equal(suggestId('thorlabs_8smc', 'Thorlabs', []), 'thorlabs_8smc'); // what is left would start with a digit
	});
});
