import * as React from "react";
import { band, ellipse, FLOOR, halfDisc, poly, r2, rect, run, times, type Pt } from "./geometry";
import { Fill, Line, type Tone } from "./shapes";

// Objects that appear in more than one scene, so a server or a key looks the same everywhere.

/** What an object is made of, and the tone of its shaded side. */
export type Body = "indigo" | "slate" | "indigo-mid";
export const SHADE: Record<Body, Tone> = { indigo: "indigo-deep", slate: "slate-deep", "indigo-mid": "indigo" };

/** A server rack: frame, dark bay and light units. `lit` is the unit whose status light is on. */
export function Rack({ x, w, h, body = "indigo", lit }: { x: number; w: number; h: number; body?: Body; lit?: number }) {
  const y = FLOOR - h;
  const count = Math.floor((h - 10) / 9);
  const top = y + 5 + (h - 10 - (count * 9 - 3)) / 2;
  const each = (draw: (unit: number) => string) => times(count).map((i) => draw(top + i * 9)).join("");
  return (
    <>
      <Fill tone={body} d={rect(x, y, w, h, 2)} />
      <Fill tone={SHADE[body]} d={rect(x + 4, y + 4, w - 8, h - 8, 1)} />
      <Fill tone="paper" d={each((unit) => rect(x + 6, unit, w - 12, 6, 0.6))} />
      <Fill fine tone="slate-soft" d={each((unit) => rect(x + 9, unit + 2.3, (w - 12) * 0.42, 1.4, 0.7) + ellipse(x + w - 10, unit + 3, 1.3))} />
      {lit !== undefined && <Fill tone="ochre" d={ellipse(x + w - 10, top + lit * 9 + 3, 1.5)} />}
    </>
  );
}

/** The outline of something not there yet. */
export function OpenSlot({ x, y, w, h, tone = "slate" }: { x: number; y: number; w: number; h: number; tone?: Tone }) {
  return <Line open tone={tone} w={1.6} d={rect(x + 0.8, y + 0.8, w - 1.6, h - 1.6, 1.5)} />;
}

/** A machine's window: title bar and a light pane. */
export function Pane({ x, y, w, h, children }: { x: number; y: number; w: number; h: number; children?: React.ReactNode }) {
  return (
    <>
      <Fill tone="indigo" d={rect(x, y, w, h, 3)} />
      <Fill tone="paper" d={rect(x + 3, y + 11, w - 6, h - 14, 1)} />
      <Fill tone="ochre" d={ellipse(x + 7, y + 5.6, 1.5)} />
      <Fill fine tone="indigo-mid" d={ellipse(x + 12, y + 5.6, 1.5) + ellipse(x + 17, y + 5.6, 1.5)} />
      {children}
    </>
  );
}

/** A display on its stand. */
export function Screen({ children }: { children?: React.ReactNode }) {
  return (
    <>
      <Fill tone="slate-deep" d={rect(74, 92, 12, 8)} />
      <Fill tone="slate" d={rect(56, 97, 48, 3, 1)} />
      <Fill tone="indigo" d={rect(14, 16, 132, 78, 3)} />
      <Fill tone="paper" d={rect(18, 20, 124, 70, 1)} />
      {children}
    </>
  );
}

/** One disk of a storage stack. `y` is the centre of its top face. */
export function Disk({ cx, y, rx, h, body, lit }: { cx: number; y: number; rx: number; h: number; body: Body; lit?: boolean }) {
  const ry = r2(rx * 0.2);
  return (
    <>
      <Fill tone={body} d={`M${cx - rx} ${y}V${y + h}A${rx} ${ry} 0 0 0 ${cx + rx} ${y + h}V${y}Z`} />
      <Fill tone={SHADE[body]} d={`M${cx} ${y}V${r2(y + h + ry)}A${rx} ${ry} 0 0 0 ${cx + rx} ${y + h}V${y}Z`} />
      <Fill tone="indigo-tint" d={ellipse(cx, y, rx, ry)} />
      <Fill tone={lit ? "ochre" : "paper"} d={ellipse(cx - rx + 8, y + h / 2 + 5, 1.9)} />
    </>
  );
}

/** A disk's place in the stack, still free. */
export function OpenDisk({ cx, y, rx, h }: { cx: number; y: number; rx: number; h: number }) {
  const ry = r2(rx * 0.2);
  return (
    <Line open tone="slate" w={1.6} d={`${ellipse(cx, y, rx, ry)}M${cx - rx} ${y}V${y + h}A${rx} ${ry} 0 0 0 ${cx + rx} ${y + h}V${y}`} />
  );
}

export type SealGlyph = "check" | "clock" | "cross";

// Drawn for a seal of radius 29 and scaled with it. The glyph, not the colour, tells states apart.
const GLYPH: Record<SealGlyph, ReadonlyArray<ReadonlyArray<Pt>>> = {
  check: [[[-12, 1], [-3, 10], [13, -9]]],
  clock: [[[0, -13], [0, 1], [10, 7]]],
  cross: [[[-9, -9], [9, 9]], [[9, -9], [-9, 9]]],
};

/** A round seal carrying a state. */
export function Seal({ cx, cy, radius, glyph }: { cx: number; cy: number; radius: number; glyph: SealGlyph }) {
  const k = radius / 29;
  return (
    <>
      <Fill tone="slate" d={ellipse(cx, cy, radius)} />
      <Fill tone="paper" d={ellipse(cx, cy, r2(radius - 4 * k))} />
      <Line tone="indigo" w={r2(4.4 * k)} d={GLYPH[glyph].map((points) => run(...points.map(([x, y]): Pt => [cx + x * k, cy + y * k]))).join("")} />
    </>
  );
}

/** A key, bow up, standing on the floor. */
export function Key({ cx, cy, radius }: { cx: number; cy: number; radius: number }) {
  const hole = r2(radius * 0.45);
  const top = cy + radius - 2;
  return (
    <>
      <Fill tone="indigo" d={rect(cx - 4.5, top, 9, FLOOR - top, 1) + rect(cx + 4, FLOOR - 9, 10, 5, 0.5) + rect(cx + 4, FLOOR - 19, 7, 5, 0.5)} />
      <Fill tone="indigo-deep" d={rect(cx, top, 4.5, FLOOR - top)} />
      <Fill tone="indigo" d={band(cx, cy, hole, radius, 90, 270)} />
      <Fill tone="indigo-deep" d={band(cx, cy, hole, radius, -90, 90)} />
    </>
  );
}

/** A certificate: a framed sheet with its lines of text. */
export function Certificate({ x, y, w, h, body = "indigo" }: { x: number; y: number; w: number; h: number; body?: Body }) {
  return (
    <>
      <Fill tone={body} d={rect(x, y, w, h, 2)} />
      <Fill tone="paper" d={rect(x + 5, y + 5, w - 10, h - 10, 1)} />
      <Fill tone={body} d={rect(x + 13, y + 14, w * 0.42, 5, 1)} />
      <Fill tone="slate-soft" d={rect(x + 13, y + 25, w - 30, 3, 1) + rect(x + 13, y + 33, w - 44, 3, 1)} />
    </>
  );
}

/** Head and shoulders. */
export function Person({ cx, top, k, body }: { cx: number; top: number; k: number; body: Body }) {
  const head = r2(13 * k);
  const neck = r2(top + 31 * k);
  const half = r2(25 * k);
  const round = r2(20 * k);
  return (
    <>
      <Fill tone={body} d={ellipse(cx, r2(top + head), head)} />
      <Fill tone={SHADE[body]} d={halfDisc(cx, r2(top + head), head)} />
      <Fill tone={body} d={`M${r2(cx - half)} ${FLOOR}V${r2(neck + round)}A${round} ${round} 0 0 1 ${r2(cx - half + round)} ${neck}H${cx}V${FLOOR}Z`} />
      <Fill tone={SHADE[body]} d={`M${r2(cx + half)} ${FLOOR}V${r2(neck + round)}A${round} ${round} 0 0 0 ${r2(cx + half - round)} ${neck}H${cx}V${FLOOR}Z`} />
    </>
  );
}

/** An office block with a grid of windows. */
export function Block({ x, y, w, body, rows, cols }: { x: number; y: number; w: number; body: Body; rows: number; cols: number }) {
  const gap = (w - 6) / cols;
  return (
    <>
      <Fill tone={body} d={rect(x, y, w, FLOOR - y)} />
      <Fill tone={SHADE[body]} d={rect(x + w / 2, y, w / 2, FLOOR - y)} />
      <Fill tone="indigo-tint" d={times(rows).flatMap((r) => times(cols).map((c) => rect(x + 3 + c * gap + (gap - 5) / 2, y + 7 + r * 11, 5, 6))).join("")} />
    </>
  );
}

/** An arrow with a square-cut shaft, pointing at `to`. */
export function arrow(cx: number, from: number, to: number, half = 24, shaft = 10): string {
  const neck = to + Math.sign(from - to) * half;
  return poly([cx, to], [cx + half, neck], [cx + shaft, neck], [cx + shaft, from], [cx - shaft, from], [cx - shaft, neck], [cx - half, neck]);
}
