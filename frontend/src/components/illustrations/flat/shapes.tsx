import * as React from "react";
import { ellipse, polar, r2, star } from "./geometry";

// Cut-paper shapes. A shape names its ink by tone; illustrations.css owns every colour.

export type Tone =
  | "indigo"
  | "indigo-deep"
  | "indigo-soft"
  | "mustard"
  | "mustard-deep"
  | "terracotta"
  | "terracotta-deep"
  | "teal"
  | "teal-deep"
  | "aqua"
  | "blush"
  | "cream"
  | "cream-deep"
  | "wood"
  | "mark";

/** A flat field of one tone. `fine` marks detail that drops out at the smallest size. */
export function Fill({ tone, d, fine }: { tone: Tone; d: string; fine?: boolean }) {
  return <path className={`illo-fill illo-${tone}${fine ? " illo-fine" : ""}`} d={d} />;
}

type LineKind = "ink" | "mark" | "cream" | "dash";

/** A pen line. `ink` follows the theme, `mark` is for cream surfaces, `cream` for dark ones. */
export function Line({ d, kind = "ink", bold, fine }: { d: string; kind?: LineKind; bold?: boolean; fine?: boolean }) {
  return <path className={`illo-line illo-line-${kind}${bold ? " illo-bold" : ""}${fine ? " illo-fine" : ""}`} d={d} />;
}

/**
 * A fill with its key line printed slightly out of register, the way a two-pass screen print lands.
 * It gives every silhouette an edge on any ground without an outline drawn around it.
 */
export function Print({ tone, d }: { tone: Tone; d: string }) {
  return (
    <>
      <Fill tone={tone} d={d} />
      <g transform="translate(1.6 -1.4)">
        <Line d={d} fine />
      </g>
    </>
  );
}

/** The patch of floor under an object; decoration, so it never counts towards the ground line. */
export function Shadow({ cx, w, y = 110 }: { cx: number; w: number; y?: number }) {
  return <path className="illo-shadow" d={ellipse(cx, y, r2(w / 2), 2.4)} />;
}

/** Twinkles scattered in a backdrop. */
export function Stars({ at, tone = "cream" }: { at: ReadonlyArray<readonly [number, number, number]>; tone?: Tone }) {
  return (
    <>
      {at.map(([x, y, size]) => (
        <Fill key={`${x}:${y}`} tone={tone} d={star(x, y, size)} />
      ))}
    </>
  );
}

/** Thin spokes ending in balls, the Sputnik lamp. */
export function Sputnik({ cx, cy, inner, outer, count, tone, ball = 2, turn = 0 }: {
  cx: number; cy: number; inner: number; outer: number; count: number; tone: Tone; ball?: number; turn?: number;
}) {
  return (
    <>
      {Array.from({ length: count }, (_, i) => {
        const angle = turn + (360 / count) * i;
        const [ax, ay] = polar(cx, cy, inner, angle);
        const [bx, by] = polar(cx, cy, outer, angle);
        return (
          <React.Fragment key={i}>
            <Line d={`M${ax} ${ay}L${bx} ${by}`} />
            <Fill tone={tone} d={ellipse(bx, by, ball)} />
          </React.Fragment>
        );
      })}
    </>
  );
}

/** An electron path: a tilted ellipse. */
export function Orbit({ cx, cy, rx, ry, tilt, kind = "ink" }: { cx: number; cy: number; rx: number; ry: number; tilt: number; kind?: LineKind }) {
  return (
    <g transform={`rotate(${tilt} ${cx} ${cy})`}>
      <Line d={ellipse(cx, cy, rx, ry)} kind={kind} />
    </g>
  );
}
