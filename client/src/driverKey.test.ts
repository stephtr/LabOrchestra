import assert from 'node:assert/strict';
import { test } from 'node:test';
import { driverKey, runsDriver } from './driverKey.ts';

test('a driver is named by its devices.json name or its class, alike', () => {
	for (const [name, key] of [['ThorlabsElliptec', 'thorlabs_elliptec'], ['thorlabs_elliptec', 'thorlabs_elliptec'], ['SimulatedOscilloscope', 'simulated_oscilloscope'], ['RohdeSchwarzSma100b', 'rohde_schwarz_sma100b'], ['PIDController', 'pid_controller'], ['Cryostat', 'cryostat']] as const)
		assert.equal(driverKey(name), key, name);
	const elliptec = { schema: { class: 'ThorlabsElliptec' } };
	assert.ok(runsDriver(elliptec, 'thorlabs_elliptec') && runsDriver(elliptec, ['smaract_mcs2', 'ThorlabsElliptec']));
	assert.ok(!runsDriver(elliptec, 'thorlabs_kinesis') && !runsDriver({ schema: null }, 'thorlabs_elliptec'));
});
