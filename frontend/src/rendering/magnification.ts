import type { NativeLevel } from '../api/types';

// Display magnification relative to the scanner's level-0 objective power.
// 1 image pixel / CSS pixel is the recorded objective power, not fit-to-window.
export const MIN_MAGNIFICATION = 0.1;
export const MAGNIFICATION_PRESETS = [1, 10, 20, 40] as const;
export function objectivePower(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 && value <= 1000 ? value : null;
}
export function maximumMagnification(power: number): number { return Math.max(40, power * 4); }
export function imageZoomForMagnification(target: number, power: number): number {
  if (!objectivePower(power) || !Number.isFinite(target) || target < MIN_MAGNIFICATION || target > maximumMagnification(power)) throw new Error(`请输入 ${MIN_MAGNIFICATION}–${maximumMagnification(power)}× 之间的倍率`);
  return target / power;
}
export function nativeLevelZoom(level: NativeLevel): number | null {
  // The viewer scales both axes together. Use the level's horizontal scale.
  return Number.isFinite(level.scale_x) && level.scale_x >= 1 ? 1 / level.scale_x : null;
}
export function formatMagnification(value: number): string {
  return Number(value > 0 && value < .01 ? value.toPrecision(2) : value.toFixed(2)).toString();
}
