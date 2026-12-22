import * as React from "react";
import { ellipse, FLOOR, rect, times } from "./geometry";

// Flat shapes. A shape names its ink by tone; illustrations.css owns every colour.

export type Tone =
  | "indigo"
  | "indigo-deep"
  | "indigo-mid"
  | "indigo-tint"
  | "slate"
  | "slate-deep"
  | "slate-soft"
  | "paper"
  | "ochre"
  | "mist"
  | "mist-soft"
  | "mist-firm"
  | "stone"
  | "stone-soft"
  | "stone-firm";

/** A flat field of one tone. `fine` marks detail that drops out at the smallest size. */
export function Fill({ tone, d, fine }: { tone: Tone; d: string; fine?: boolean }) {
  return <path className={`illo-fill illo-${tone}${fine ? " illo-fine" : ""}`} d={d} />;
}

/** A line of one tone. `open` dashes it: a place that is still free. */
export function Line({ tone, d, w = 2, open, fine }: { tone: Tone; d: string; w?: number; open?: boolean; fine?: boolean }) {
  return (
    <path className={`illo-line illo-${tone}${open ? " illo-open" : ""}${fine ? " illo-fine" : ""}`} strokeWidth={w} d={d} />
  );
}

/** The ground a scene is printed on: a cool or a warm neutral, each in three steps. */
export type Ground = "mist" | "stone";

/** The one large form behind an object. All but `target` stand on a floor. */
export type BackdropKind = "half" | "quarter" | "arc" | "bars" | "dots" | "rings" | "target" | "horizon";

// Forms and floor run far past the canvas, so a panel of any shape is covered to its edges.
const FORM: Record<BackdropKind, string> = {
  half: `M-8 ${FLOOR}A88 88 0 0 1 168 ${FLOOR}Z`,
  quarter: `M-20 ${FLOOR}V-20A120 120 0 0 1 100 ${FLOOR}Z`,
  arc: "M-1500 -30H60A130 130 0 0 1 190 100V-900H-1500Z",
  bars: times(40).map((i) => rect(-840 + i * 46, -900, 23, 1000)).join(""),
  dots: times(24).flatMap((i) => times(56).map((j) => ellipse(-184 + i * 22, -786 + j * 16, 1.7))).join(""),
  rings: "",
  target: "",
  horizon: `${rect(-1500, 84, 3160, 16)}M62 ${FLOOR}A66 66 0 0 1 194 ${FLOOR}Z`,
};

export function Backdrop({ kind, ground }: { kind: BackdropKind; ground: Ground }) {
  const soft: Tone = `${ground}-soft`;
  const firm: Tone = `${ground}-firm`;
  return (
    <>
      <Fill tone={ground} d={rect(-1500, -900, 3160, 1920)} />
      {kind === "rings" || kind === "target" ? (
        [96, 72, 48].map((radius, i) => <Fill key={radius} tone={i % 2 ? ground : soft} d={ellipse(80, 58, radius)} />)
      ) : (
        <Fill tone={kind === "dots" ? firm : soft} d={FORM[kind]} />
      )}
      {kind !== "target" && <Fill tone={firm} d={rect(-1500, FLOOR, 3160, 920)} />}
    </>
  );
}
