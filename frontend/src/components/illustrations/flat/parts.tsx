import * as React from "react";
import { ellipse, FLOOR, halfDisc, poly, r2, rect, seal, type Pt } from "./geometry";
import { Fill, Line, Print, type Tone } from "./shapes";

// Objects that appear in more than one scene, so a server is the same server everywhere.

const DEEP: Partial<Record<Tone, Tone>> = {
  indigo: "indigo-deep",
  "indigo-soft": "indigo",
  mustard: "mustard-deep",
  terracotta: "terracotta-deep",
  teal: "teal-deep",
  aqua: "teal",
  blush: "terracotta",
  cream: "cream-deep",
};
export const deep = (tone: Tone): Tone => DEEP[tone] ?? tone;

/** Two splayed, tapered legs under a piece of furniture. */
export function Legs({ x, w, y, h = 9 }: { x: number; w: number; y: number; h?: number }) {
  const b = y + h;
  return (
    <>
      <Fill tone="wood" d={poly([x + 3, y], [x + 7, y], [x + 2.4, b], [x + 0.8, b])} />
      <Fill tone="wood" d={poly([x + w - 7, y], [x + w - 3, y], [x + w - 0.8, b], [x + w - 2.4, b])} />
    </>
  );
}

/** A server cabinet drawn as a mid-century sideboard: split-tone case, one drawer per unit. */
export function Cabinet({ x, w, units, tone, unit = 14, foot = FLOOR, dial = "mustard" }: {
  x: number; w: number; units: number; tone: Tone; unit?: number; foot?: number; dial?: Tone;
}) {
  const h = units * unit + 5;
  const top = foot - 9 - h;
  return (
    <>
      <Legs x={x} w={w} y={foot - 9} />
      <Print tone={tone} d={rect(x, top, w, h, 2.5)} />
      <Fill tone={deep(tone)} d={poly([x + w * 0.66, top], [x + w - 2, top], [x + w, top + 2.5], [x + w, top + h - 2.5], [x + w - 2, top + h], [x + w * 0.42, top + h])} />
      {Array.from({ length: units }, (_, i) => {
        const y = top + 4 + i * unit;
        return (
          <React.Fragment key={i}>
            <Fill tone="cream" d={rect(x + 4, y, w - 8, unit - 3, 1.5)} />
            {w >= 30 && <Line kind="mark" d={`M${x + 7} ${y + 3.6}H${x + w - 14}M${x + 7} ${y + unit - 6.6}H${x + w - 18}`} fine />}
            <Fill tone={dial} d={ellipse(x + w - 9, y + (unit - 3) / 2, 2.6)} />
          </React.Fragment>
        );
      })}
    </>
  );
}

export type TokenGlyph = "check" | "clock" | "cross";
// Glyphs are drawn for a seal of radius 19 and grow with it.
const TOKEN: Record<TokenGlyph, { tone: Tone; strokes: ReadonlyArray<ReadonlyArray<Pt>> }> = {
  check: { tone: "teal", strokes: [[[-7, 0.5], [-2, 5.5], [7.5, -5.5]]] },
  clock: { tone: "mustard", strokes: [[[0, -8], [0, 0], [6, 4]]] },
  cross: { tone: "terracotta", strokes: [[[-5.5, -5.5], [5.5, 5.5]], [[5.5, -5.5], [-5.5, 5.5]]] },
};

/** A scalloped seal with its verdict cut into it. The glyph carries the state; the tone only agrees. */
export function StatusToken({ cx, cy, glyph, radius = 19 }: { cx: number; cy: number; glyph: TokenGlyph; radius?: number }) {
  const { tone, strokes } = TOKEN[glyph];
  const k = radius / 19;
  const d = strokes.map((points) => `M${points.map(([x, y]) => `${r2(cx + x * k)} ${r2(cy + y * k)}`).join("L")}`).join("");
  return (
    <>
      <Print tone={tone} d={seal(cx, cy, radius, 12)} />
      <Fill tone="cream" d={ellipse(cx, cy, radius * 0.7)} />
      <Line kind="mark" bold d={d} />
    </>
  );
}

/** A door key with a turned bow. It hangs from (cx, cy), the centre of the bow. */
export function Key({ cx, cy, length = 62, radius = 21, shaft = 9, tone = "indigo" }: {
  cx: number; cy: number; length?: number; radius?: number; shaft?: number; tone?: Tone;
}) {
  const end = cy + radius + length;
  return (
    <>
      <Print tone={tone} d={rect(cx - shaft / 2, cy + radius - 3, shaft, length + 3, 1.5) + rect(cx + shaft / 2 - 0.5, end - 13, 15, 7, 1) + rect(cx + shaft / 2 - 0.5, end - 26, 10, 7, 1)} />
      <Fill tone={deep(tone)} d={rect(cx, cy + radius - 3, shaft / 2, length + 3)} />
      <Print tone={tone} d={ellipse(cx, cy, radius)} />
      <Fill tone={deep(tone)} d={halfDisc(cx, cy, radius)} />
      <Fill tone="mustard" d={ellipse(cx, cy, radius * 0.66)} />
      <Fill tone="cream" d={ellipse(cx, cy, radius * 0.36)} />
      <Fill tone="terracotta" d={rect(cx - shaft / 2 - 3, cy + radius + 3, shaft + 6, 5, 1.5)} />
    </>
  );
}

/** A framed certificate: ruled lines and a rosette with its two ribbons. */
export function Certificate({ x, y, w = 74, h = 58, tone = "indigo" }: { x: number; y: number; w?: number; h?: number; tone?: Tone }) {
  const [rx, ry] = [x + w - 18, y + h - 13];
  return (
    <>
      <Print tone={tone} d={rect(x, y, w, h, 2)} />
      <Fill tone={deep(tone)} d={poly([x + w, y + 2], [x + w, y + h], [x + 6, y + h])} />
      <Fill tone="cream" d={rect(x + 5, y + 5, w - 10, h - 10)} />
      <Line kind="mark" bold d={`M${x + 13} ${y + 16}H${x + w - 24}`} />
      <Line kind="mark" d={`M${x + 13} ${y + 26}H${x + w - 14}M${x + 13} ${y + 33}H${x + w - 32}M${x + 13} ${y + 40}H${x + w - 38}`} fine />
      <Fill tone="terracotta-deep" d={poly([rx - 7, ry], [rx, ry], [rx - 3, ry + 21], [rx - 7, ry + 17], [rx - 11, ry + 20]) + poly([rx, ry], [rx + 7, ry], [rx + 11, ry + 20], [rx + 7, ry + 17], [rx + 3, ry + 21])} />
      <Fill tone="mustard" d={seal(rx, ry, 11, 10)} />
      <Fill tone="cream" d={ellipse(rx, ry, 4.5)} />
    </>
  );
}

/** A disk platter pack seen from just above: one drum per disk. `cx` is the axis, `foot` the floor. */
export function Drums({ cx, foot, w, tones, h = 17, gap = 5 }: { cx: number; foot: number; w: number; tones: readonly Tone[]; h?: number; gap?: number }) {
  const [rx, ry] = [w / 2, w * 0.11];
  return (
    <>
      {tones.map((tone, i) => {
        const bottom = foot - ry - i * (h + gap);
        const top = bottom - h;
        return (
          <React.Fragment key={i}>
            <Print tone={tone} d={`M${cx - rx} ${top}V${bottom}A${rx} ${ry} 0 0 0 ${cx + rx} ${bottom}V${top}Z`} />
            <Fill tone={deep(tone)} d={`M${cx + rx * 0.3} ${top}V${bottom + ry * 0.95}A${rx} ${ry} 0 0 0 ${cx + rx} ${bottom}V${top}Z`} />
            <Fill tone="cream" d={ellipse(cx, top, rx, ry)} />
            <Fill tone={tone} d={ellipse(cx, top, rx * 0.32, ry * 0.32)} />
            <Fill tone="mustard" d={ellipse(cx - rx * 0.68, bottom - h * 0.3, 2.8)} />
          </React.Fragment>
        );
      })}
    </>
  );
}

/** A screen on a tapered pedestal, with what it shows drawn by the caller. */
export function Monitor({ tone = "indigo", children }: { tone?: Tone; children?: React.ReactNode }) {
  return (
    <>
      <Fill tone="wood" d={poly([72, 84], [88, 84], [96, FLOOR], [64, FLOOR])} />
      <Fill tone="wood" d={rect(52, FLOOR - 5, 56, 5, 2.5)} />
      <Print tone={tone} d={rect(20, 14, 120, 76, 7)} />
      <Fill tone={deep(tone)} d="M140 21V83A7 7 0 0 1 133 90H60Z" />
      <Fill tone="cream" d="M30 25C62 21 98 21 130 25C132.5 42 132.5 62 130 79C98 83 62 83 30 79C27.5 62 27.5 42 30 25Z" />
      {children}
    </>
  );
}

/** A turntable. The arm rests on the record while it plays and beside it when it does not. */
export function RecordPlayer({ playing }: { playing: boolean }) {
  return (
    <>
      <Legs x={18} w={124} y={FLOOR - 10} h={10} />
      <Print tone="wood" d={rect(16, 82, 128, 19, 3)} />
      <Fill tone="cream" d={ellipse(118, 91.5, 4) + ellipse(131, 91.5, 4)} />
      <Fill tone={playing ? "indigo" : "cream-deep"} d={ellipse(68, 46, 42)} />
      <Fill tone={playing ? "indigo-deep" : "blush"} d={halfDisc(68, 46, 42, -60)} />
      <Line kind={playing ? "cream" : "mark"} d={ellipse(68, 46, 35) + ellipse(68, 46, 29)} fine />
      <Fill tone={playing ? "mustard" : "terracotta"} d={ellipse(68, 46, 23)} />
      {playing ? (
        <Fill tone="mark" d={poly([61, 34], [61, 58], [81, 46])} />
      ) : (
        <Fill tone="cream" d={rect(58.5, 35, 7, 22, 1.5) + rect(70.5, 35, 7, 22, 1.5)} />
      )}
      <Fill tone="teal" d={ellipse(128, 18, 9)} />
      <Fill tone="cream" d={ellipse(128, 18, 3.5)} />
      <Fill tone="teal-deep" d={playing ? poly([125, 25], [131, 25], [113, 71], [100, 65], [102.5, 60], [111, 63]) : poly([125, 25], [131, 25], [132, 74], [135, 80], [121, 80], [124, 74])} />
    </>
  );
}

/** A head-and-shoulders figure, `s` times its drawn size, cut off at `foot`. */
export function Person({ x, foot, s, tone, hair, skin }: { x: number; foot: number; s: number; tone: Tone; hair: Tone; skin: Tone }) {
  const y = foot - 74 * s;
  return (
    <>
      <Print tone={tone} d={`M${x - 24 * s} ${foot}C${x - 24 * s} ${foot - 26 * s} ${x - 16 * s} ${foot - 36 * s} ${x} ${foot - 36 * s}S${x + 24 * s} ${foot - 26 * s} ${x + 24 * s} ${foot}Z`} />
      <Fill tone={deep(tone)} d={`M${x} ${foot}V${foot - 36 * s}C${x + 16 * s} ${foot - 36 * s} ${x + 24 * s} ${foot - 26 * s} ${x + 24 * s} ${foot}Z`} />
      <Fill tone="cream" d={poly([x - 8 * s, foot - 35 * s], [x + 8 * s, foot - 35 * s], [x, foot - 22 * s])} />
      <Fill tone={skin} d={rect(x - 5 * s, y + 28 * s, 10 * s, 13 * s) + ellipse(x, y + 18 * s, 14 * s, 16 * s)} />
      <Fill tone={hair} d={`M${x - 15 * s} ${y + 18 * s}C${x - 18 * s} ${y - 6 * s} ${x + 18 * s} ${y - 6 * s} ${x + 15 * s} ${y + 18 * s}C${x + 8 * s} ${y + 14 * s} ${x + 2 * s} ${y + 10 * s} ${x - 2 * s} ${y + 6 * s}C${x - 6 * s} ${y + 12 * s} ${x - 10 * s} ${y + 15 * s} ${x - 15 * s} ${y + 18 * s}Z`} />
    </>
  );
}
