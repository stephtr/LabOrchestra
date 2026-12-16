import assert from 'node:assert/strict';
import { test } from 'node:test';
import { fieldLabel, formatReading, formatSIReading, formatSizeMb, scientificBelow, parseFrequency, parseSI, decimalsOf, groupDigits, groupedCaret, parseSizeMb, plainNumber, siField, stepDigit, THIN, unitFor } from './format.ts';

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

test('arrow up and down change the digit left of the caret, carrying over', () => {
	const step = (shown: string, direction: 1 | -1) => {
		const caret = shown.indexOf('|');
		const r = stepDigit(shown.replace('|', ''), caret, direction);
		return r && r.text.slice(0, r.caret) + '|' + r.text.slice(r.caret);
	};
	assert.equal(step('0.000|', 1), '0.001|');
	assert.equal(step('0.0|95', 1), '0.1|95', 'carries into the digits on the left');
	assert.equal(step('9|.5', 1), '10|.5', 'the caret stays at the same place value when the number grows');
	assert.equal(step('10|.5', -1), '9|.5');
	assert.equal(step('0.|5', -1), '-0|.5', 'left of the point is the ones');
	assert.equal(step('-0.0|5', 1), '0.0|5', 'no minus zero');
	assert.equal(step('|12.5', 1), '2|2.5', 'at the start the first digit counts');
	assert.equal(step('1.5 MHz|', 1), '1.6| MHz', 'a unit after the number stays');
	assert.equal(step('1.5| MHz', -1), '1.4| MHz');
	assert.equal(step('—|', 1), null);
});

test('number fields group digits in threes with thin spaces, and read them back', () => {
	const t = (s: string) => s.replace(/ /g, THIN); // written with plain spaces here
	assert.equal(groupDigits('-1234567.12345'), t('-1 234 567.123 45'));
	assert.equal(groupDigits('123.456'), '123.456');
	assert.equal(groupDigits('1048.63 µm'), `${t('1 048.63')} µm`);
	assert.equal(groupDigits('1.5 MHz'), '1.5 MHz');
	assert.deepEqual(plainNumber(t('-1 234.567 8'), 4), { text: '-1234.5678', caret: 3 }, 'the caret after the 2 stays after the 2');
	assert.deepEqual(plainNumber('3,25'), { text: '3.25', caret: 4 }, 'a comma typed as the decimal point');
	assert.deepEqual(plainNumber('1,234.5'), { text: '1234.5', caret: 6 }, 'with a point too, commas group thousands');
	assert.deepEqual(plainNumber('−2.5'), { text: '-2.5', caret: 4 }, 'the minus sign');
	assert.equal(groupedCaret(t('1 234.5'), 1), 1, 'after the 1, before the thin space');
	assert.equal(groupedCaret(t('1 234.5'), 2), 3);
	// a step on the grouped text: 9 999.5, caret after the last 9 of the whole part, up -> 10 000.5 with the caret after the same place
	const plain = plainNumber(t('9 999.5'), 5);
	const next = stepDigit(plain.text, plain.caret, 1)!;
	const grouped = groupDigits(next.text);
	assert.equal(grouped, t('10 000.5'));
	assert.equal(grouped.slice(0, groupedCaret(grouped, next.caret)), t('10 000'));
	assert.equal(stepDigit('+0.5', 4, -1)!.text, '+0.4', 'a plus typed in front stays');
});

test('the decimals a number is written with', () => {
	assert.deepEqual([10, 1, 0.5, 0.005, 0.0125, 2.5e-7, 0.1 + 0.2, 1e-12, 12.75].map(decimalsOf), [0, 0, 1, 3, 4, 8, 1, 9, 2]);
});

test('a number field with a unit shows the value in its SI prefix, with every digit it has', () => {
	assert.deepEqual(siField(1.5e6), { text: '1.500', prefix: 'M' });
	assert.deepEqual(siField(1500012.5), { text: '1.5000125', prefix: 'M' });
	assert.deepEqual(siField(250e3), { text: '250.000', prefix: 'k' });
	assert.deepEqual(siField(2.4e9), { text: '2.400', prefix: 'G' });
	assert.deepEqual(siField(0), { text: '0.000', prefix: '' });
	assert.deepEqual(siField(-2e-4), { text: '-200.000', prefix: 'µ' });
});

test('a reading has three digits, groups from 10 000 and a power of ten outside 0.001 to 100 000', () => {
	assert.equal(formatReading(0.035398), '0.0354');
	assert.equal(formatReading(4.9207), '4.92');
	assert.equal(formatReading(-1003.5), '\u22121000');
	assert.equal(formatReading(12345), '12\u2009300');
	assert.equal(formatReading(1.7312e-8), '1.73\u2009×\u200910⁻⁸');
	assert.equal(formatReading(0.0366, 3, scientificBelow('mbar')), '3.66\u2009×\u200910⁻²');
	assert.equal(formatReading(0.5, 3, scientificBelow('mbar')), '0.500'); // a 0 at the end is one of the digits
	assert.equal(formatReading(0.037, 3, scientificBelow('mbar')), '3.70\u2009×\u200910⁻²');
	assert.equal(formatReading(9.996), '10.0');
	assert.equal(formatReading(10, 3, 1e-3, false), '10'); // an axis label
	assert.equal(formatSIReading(1000, 'Hz'), '1.00 kHz');
	assert.equal(formatReading(2.5e6, 2), '2.5\u2009×\u200910⁶');
});

test('a state field in words, each channel by what it is called', () => {
	const state = { channels: [{ label: 'Prevacuum', pressure: 1 }, { name: 'chamber', pressure: 2 }], generator: { channels: [{ label: 'RF out', frequency: 1e6 }] }, values: [1, 2, 3] };
	assert.equal(fieldLabel(state, 'channels.0.pressure'), 'Prevacuum · pressure');
	assert.equal(fieldLabel(state, 'channels.1.pressure'), 'Chamber · pressure');
	assert.equal(fieldLabel(state, 'generator.channels.0.frequency'), 'generator · RF out · frequency');
	assert.equal(fieldLabel(state, 'values.2'), 'values.2');
	assert.equal(fieldLabel(state, 'actual_speed'), 'actual speed');
	assert.equal(fieldLabel(undefined, 'channels.0.pressure'), 'channels.0 · pressure');
});
