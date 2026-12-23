/**
 * ArchX3D — Plan polygons
 * =======================
 * Small geometry shared by room lookup and spawning.
 */

export type Point = readonly [number, number];

/** Even-odd containment. Points on an edge may go either way; that is fine. */
export function pointInPolygon(point: Point, polygon: ReadonlyArray<Point>): boolean {
  const [x, y] = point;
  let inside = false;
  for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i, i += 1) {
    const [xi, yi] = polygon[i];
    const [xj, yj] = polygon[j];
    if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) {
      inside = !inside;
    }
  }
  return inside;
}
