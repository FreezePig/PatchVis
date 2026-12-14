import { describe, expect, it } from 'vitest';
import { cachePlan, chooseOverview, neighbours } from './tile-policy';

describe('WSI working set', () => {
  it('bounds both decoded and encoded tiers and respects constrained connections', () => {
    expect(cachePlan('auto', { deviceMemory: 2 }).neighbours).toBe(0);
    const regular = cachePlan('auto', { deviceMemory: 8 });
    expect(regular.tileCount).toBeGreaterThan(320);
    expect(cachePlan('performance', {}).tileCount).toBeGreaterThan(regular.tileCount);
    expect(cachePlan('performance', { connection: { saveData: true } }).neighbours).toBe(0);
    expect(cachePlan('auto', {}).tileCount).toBeLessThanOrEqual(regular.tileCount);
  });

  it('chooses a bounded intermediate level without walking a whole slide', () => {
    expect(chooseOverview(70984, 46885, 17, 254, 96)).toMatchObject({ level: 12, width: 2219, height: 1466 });
    expect(chooseOverview(70984, 46885, 17, 254, 256)).toMatchObject({ level: 13 });
    expect(chooseOverview(500, 100, 9, 254, 96)).toBeUndefined();
    expect(chooseOverview(90000, 70000, 17, 254, 0)).toBeUndefined();
  });

  it('predicts the leading edge first and clips the ring at slide borders', () => {
    const rect = { left: 1, top: 0, right: 4, bottom: 3 };
    const right = neighbours(rect, 8, 4, 3, 0, 4);
    expect(right).toEqual([[5, 1], [5, 2], [5, 0], [5, 3]]);
    const left = neighbours(rect, 8, 4, -1, 0, 2);
    expect(left).toEqual([[0, 1], [0, 2]]);
    expect(neighbours(rect, 5, 4, 1, 0, 20)).toHaveLength(4);
    expect(neighbours({ ...rect, left: 0 }, 5, 4, 1, 0, 20)).toEqual([]);
  });
});
