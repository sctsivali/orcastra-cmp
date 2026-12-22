// Plane geometry for the flat scenes. Every number is rounded to two decimals, so the server and any
// browser print the same path and hydration never sees a difference in the last digit.

export type Pt = readonly [number, number];

/** The canvas every scene is drawn on. Objects stand on FLOOR. */
export const CANVAS = { width: 160, height: 120 } as const;
export const FLOOR = 110;

export const r2 = (n: number) => Math.round(n * 100) / 100;

export function polar(cx: number, cy: number, radius: number, degrees: number): Pt {
  const t = (degrees * Math.PI) / 180;
  return [r2(cx + Math.cos(t) * radius), r2(cy + Math.sin(t) * radius)];
}

/** A closed polygon. */
export function poly(...points: Pt[]): string {
  return `M${points.map(([x, y]) => `${r2(x)} ${r2(y)}`).join("L")}Z`;
}

/** A rectangle with rounded corners. */
export function rect(x: number, y: number, w: number, h: number, r = 0): string {
  if (r === 0) return poly([x, y], [x + w, y], [x + w, y + h], [x, y + h]);
  return (
    `M${r2(x + r)} ${r2(y)}H${r2(x + w - r)}A${r} ${r} 0 0 1 ${r2(x + w)} ${r2(y + r)}V${r2(y + h - r)}` +
    `A${r} ${r} 0 0 1 ${r2(x + w - r)} ${r2(y + h)}H${r2(x + r)}A${r} ${r} 0 0 1 ${r2(x)} ${r2(y + h - r)}` +
    `V${r2(y + r)}A${r} ${r} 0 0 1 ${r2(x + r)} ${r2(y)}Z`
  );
}

export function ellipse(cx: number, cy: number, rx: number, ry = rx): string {
  return `M${r2(cx - rx)} ${r2(cy)}A${rx} ${ry} 0 1 1 ${r2(cx + rx)} ${r2(cy)}A${rx} ${ry} 0 1 1 ${r2(cx - rx)} ${r2(cy)}Z`;
}

/** Half of a disc, the shaded side of a split-tone circle. `from` is where the half starts. */
export function halfDisc(cx: number, cy: number, radius: number, from = -90): string {
  const [ax, ay] = polar(cx, cy, radius, from);
  const [bx, by] = polar(cx, cy, radius, from + 180);
  return `M${ax} ${ay}A${radius} ${radius} 0 0 1 ${bx} ${by}Z`;
}

/** A star whose sides curve inwards, the atomic-age twinkle. */
export function star(cx: number, cy: number, outer: number, points = 4, waist = 0.16, turn = -90): string {
  const step = 360 / points;
  const [sx, sy] = polar(cx, cy, outer, turn);
  let d = `M${sx} ${sy}`;
  for (let i = 0; i < points; i += 1) {
    const [qx, qy] = polar(cx, cy, outer * waist, turn + step * (i + 0.5));
    const [px, py] = polar(cx, cy, outer, turn + step * (i + 1));
    d += `Q${qx} ${qy} ${px} ${py}`;
  }
  return `${d}Z`;
}

/** Wedges radiating from a point, for a sunburst field. */
export function rays(cx: number, cy: number, radius: number, count: number, share = 0.5, turn = 0): string {
  const step = 360 / count;
  return Array.from({ length: count }, (_, i) => {
    const from = turn + i * step;
    return poly([cx, cy], polar(cx, cy, radius, from), polar(cx, cy, radius, from + step * share));
  }).join("");
}

/** A scalloped seal. */
export function seal(cx: number, cy: number, radius: number, lobes: number, depth = 0.12): string {
  const step = 360 / lobes;
  const [sx, sy] = polar(cx, cy, radius * (1 - depth), 0);
  let d = `M${sx} ${sy}`;
  for (let i = 0; i < lobes; i += 1) {
    const [qx, qy] = polar(cx, cy, radius * (1 + depth), step * (i + 0.5));
    const [px, py] = polar(cx, cy, radius * (1 - depth), step * (i + 1));
    d += `Q${qx} ${qy} ${px} ${py}`;
  }
  return `${d}Z`;
}
