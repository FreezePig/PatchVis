import { expect, it } from 'vitest';
import { formatMagnification, imageZoomForMagnification, maximumMagnification, objectivePower } from './magnification';

it('uses scanner objective and native image/CSS-pixel ratio, not fit-to-window zoom', () => {
  expect(imageZoomForMagnification(1, 40)).toBe(.025);
  expect(imageZoomForMagnification(10, 40)).toBe(.25);
  expect(imageZoomForMagnification(20, 40)).toBe(.5);
  expect(imageZoomForMagnification(40, 40)).toBe(1);
  expect(imageZoomForMagnification(40, 20)).toBe(2);
  expect(imageZoomForMagnification(12.5, 40)).toBe(.3125);
});
it('never silently guesses objective power and rejects invalid or excessive input', () => {
  for (const value of [null, undefined, 0, -1, Infinity, NaN, '40', 1001]) expect(objectivePower(value)).toBeNull();
  expect(objectivePower(40)).toBe(40);
  for (const target of [0, -1, Infinity, NaN, 161]) expect(() => imageZoomForMagnification(target, 40)).toThrow();
  expect(maximumMagnification(40)).toBe(160);
  expect(maximumMagnification(5)).toBe(40);
  expect(formatMagnification(19.99999)).toBe('20');
  expect(formatMagnification(.321)).toBe('0.32');
});
