import { test } from 'node:test';
import assert from 'node:assert/strict';
import { snapRoi } from './roi.ts';

// the same cases as the GenICam test unit in python/tests/test_camera.py (widths 20 + 12 k, horizontal offsets in 4s, heights 16 + 2 k)
const unit = { x_step: 4, y_step: 2, width_step: 12, height_step: 2, min_width: 20, min_height: 16 };

test('a region is snapped outward to the steps, so it holds the one drawn', () => {
	assert.deepEqual(snapRoi(10, 20, 100, 60, 320, 240, unit), { x: 8, y: 20, width: 104, height: 60 });
});

test('at the edge and narrower than the smallest width: the smallest width, moved back onto the sensor', () => {
	assert.deepEqual(snapRoi(310, 0, 50, 50, 320, 240, unit), { x: 300, y: 0, width: 20, height: 50 });
});

test('a region beyond the sensor is cut to it, and without limits nothing changes', () => {
	assert.deepEqual(snapRoi(-5, -5, 400, 300, 320, 240, unit), { x: 0, y: 0, width: 320, height: 240 });
	assert.deepEqual(snapRoi(13, 7, 51, 33, 640, 480, null), { x: 13, y: 7, width: 51, height: 33 });
});
