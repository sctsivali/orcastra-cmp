// Plane geometry for the flat scenes. Every number is rounded to two decimals, so the server and any
// browser print the same path and hydration never sees a difference in the last digit.

export type Pt = readonly [number, number];

/** The ground line every object stands on, on a canvas 160 wide. */
export const FLOOR = 100;

export const r2 = (n: number) => Math.round(n * 100) / 100;

export function polar(cx: number, cy: number, radius: number, degrees: number): Pt {
  const t = (degrees * Math.PI) / 180;
  return [r2(cx + Math.cos(t) * radius), r2(cy + Math.sin(t) * radius)];
}

const at = ([x, y]: Pt) => `${r2(x)} ${r2(y)}`;

/** An open run of straight lines. */
export function run(...points: Pt[]): string {
  return `M${points.map(at).join("L")}`;
}

/** A closed polygon. */
export function poly(...points: Pt[]): string {
  return `${run(...points)}Z`;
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
  return `M${r2(cx - rx)} ${r2(cy)}A${rx} ${r2(ry)} 0 1 1 ${r2(cx + rx)} ${r2(cy)}A${rx} ${r2(ry)} 0 1 1 ${r2(cx - rx)} ${r2(cy)}Z`;
}

/** Half of a disc, the shaded side of a split-tone circle. */
export function halfDisc(cx: number, cy: number, radius: number): string {
  return `M${r2(cx)} ${r2(cy - radius)}A${radius} ${radius} 0 0 1 ${r2(cx)} ${r2(cy + radius)}Z`;
}

/** A piece of a ring between two radii, from one angle to another. */
export function band(cx: number, cy: number, inner: number, outer: number, from: number, to: number): string {
  const large = to - from > 180 ? 1 : 0;
  return (
    `M${at(polar(cx, cy, outer, from))}A${outer} ${outer} 0 ${large} 1 ${at(polar(cx, cy, outer, to))}` +
    `L${at(polar(cx, cy, inner, to))}A${inner} ${inner} 0 ${large} 0 ${at(polar(cx, cy, inner, from))}Z`
  );
}

/** Whole numbers from 0, for repeated units. */
export const times = (n: number) => Array.from({ length: n }, (_, i) => i);
