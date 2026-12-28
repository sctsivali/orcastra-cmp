import * as React from "react";
import { band, ellipse, halfDisc, poly, polar, rect, run, type Pt } from "../flat/geometry";
import { Disk, OpenSlot, Screen, SHADE } from "../flat/parts";
import { Fill, Line } from "../flat/shapes";
import { IllustrationFrame, type IllustrationProps } from "../illustration-frame";

// Settings, Solutions and Service Providers.

const PARTNERS: readonly Pt[] = [[24, 30], [136, 30], [22, 80], [138, 80], [80, 8]];

/** A catalogue with one place still open. */
export function PortfolioIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="bars">
      <Fill tone="slate" d={rect(14, 14, 132, 86, 3)} />
      <Fill tone="slate-deep" d={rect(19, 19, 122, 76, 1.5)} />
      <Fill tone="paper" d={rect(24, 24, 34, 31, 1) + rect(102, 24, 34, 31, 1) + rect(63, 60, 34, 31, 1)} />
      <Fill tone="indigo" d={rect(63, 24, 34, 31, 1) + rect(24, 60, 34, 31, 1)} />
      <Fill tone="slate" d={rect(31, 41, 5, 8) + rect(38.5, 35, 5, 14) + rect(46, 30, 5, 19)} />
      <Fill tone="indigo-tint" d={ellipse(80, 39.5, 9)} />
      <Fill tone="indigo-mid" d={halfDisc(80, 39.5, 9)} />
      <Fill tone="indigo" d={rect(108, 31, 22, 3.4, 1)} />
      <Fill tone="slate-soft" d={rect(108, 38, 22, 3, 1) + rect(108, 44, 14, 3, 1)} />
      <Fill tone="indigo-tint" d={poly([41, 67], [50, 83], [32, 83])} />
      <Fill tone="indigo-mid" d={band(80, 75.5, 5, 10, 0, 270)} />
      <Fill tone="ochre" d={band(80, 75.5, 5, 10, 270, 360)} />
      <OpenSlot x={102} y={60} w={34} h={31} tone="slate-soft" />
      <Line tone="paper" w={2.4} d="M119 70V81M113.5 75.5H124.5" />
    </IllustrationFrame>
  );
}

/** Providers joined to one platform. */
export function EcosystemIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="target">
      <Line tone="slate" w={2.4} d={PARTNERS.map((at) => run([80, 57], at)).join("")} />
      {PARTNERS.map(([x, y], i) => (
        <React.Fragment key={x}>
          <Fill tone={i % 2 ? "slate" : "indigo-mid"} d={ellipse(x, y, 13)} />
          <Fill tone={i % 2 ? "slate-deep" : "indigo"} d={halfDisc(x, y, 13)} />
          <Fill tone="paper" d={ellipse(x, y, 5)} />
        </React.Fragment>
      ))}
      <Fill tone="paper" d={ellipse(80, 57, 23)} />
      <Fill tone="indigo" d={ellipse(80, 57, 19)} />
      <Fill tone="indigo-deep" d={halfDisc(80, 57, 19)} />
      <Fill tone="ochre" d={ellipse(80, 57, 5)} />
    </IllustrationFrame>
  );
}

/** A module on its way into the free place. */
export function ExtensionsIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="dots">
      <Fill tone="slate-deep" d={rect(24, 94, 112, 6, 1)} />
      {([[30, 62, "indigo"], [66, 62, "slate"], [30, 28, "slate"]] as const).map(([x, y, body]) => (
        <React.Fragment key={`${x}:${y}`}>
          <Fill tone={body} d={rect(x, y, 32, 32, 2)} />
          <Fill tone={SHADE[body]} d={rect(x + 16, y, 16, 32, 2)} />
          <Fill tone="paper" d={rect(x + 7, y + 12, 18, 8, 1)} />
        </React.Fragment>
      ))}
      <Fill tone="indigo-tint" d={rect(102, 62, 32, 32, 2)} />
      <Fill tone="paper" d={rect(109, 74, 18, 8, 1)} />
      <OpenSlot x={66} y={28} w={32} h={32} />
      <Fill tone="indigo-mid" d={rect(110, 12, 32, 32, 2)} />
      <Fill tone="paper" d={rect(117, 24, 18, 8, 1)} />
      <Line tone="ochre" w={2.6} d="M106 28H88V42M83.5 38L88 43L92.5 38" />
    </IllustrationFrame>
  );
}

export function KeyVaultIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="arc">
      <g transform="translate(8 10) scale(0.9)">
        <Fill tone="slate-deep" d={rect(32, 94, 14, 6) + rect(114, 94, 14, 6)} />
        <Fill tone="slate" d={rect(22, 14, 116, 82, 3)} />
        <Fill tone="slate-deep" d={rect(29, 21, 102, 68, 2)} />
        <Fill tone="slate" d={rect(37, 34, 6, 11, 1) + rect(37, 66, 6, 11, 1) + rect(112, 38, 13, 35, 1.5)} />
        <Fill tone="indigo" d={ellipse(76, 55, 30)} />
        <Fill tone="indigo-deep" d={halfDisc(76, 55, 30)} />
        <Fill tone="paper" d={ellipse(76, 55, 22) + rect(115, 42, 7, 9, 0.8)} />
        <Line tone="indigo" w={3.6} d={[0, 60, 120].map((turn) => run(polar(76, 55, 15.5, turn), polar(76, 55, 15.5, turn + 180))).join("")} />
        <Fill tone="indigo" d={ellipse(76, 55, 6.4)} />
        <Fill tone="ochre" d={ellipse(76, 55, 2.6) + ellipse(118.5, 59, 1.8)} />
      </g>
    </IllustrationFrame>
  );
}

/** Data lifted to the fastest layer. */
export function CacheIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      <Disk cx={66} y={76} rx={41} h={15} body="slate" />
      <Disk cx={66} y={54} rx={41} h={15} body="indigo" />
      <Disk cx={66} y={32} rx={41} h={15} body="indigo-mid" lit />
      <Line tone="ochre" w={3.6} d="M125 88V32M113 44L125 31L137 44" />
    </IllustrationFrame>
  );
}

export function DesktopIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="bars">
      <Screen>
        <Fill tone="indigo-tint" d={rect(28, 30, 62, 42, 1.5)} />
        <Fill tone="indigo" d={rect(28, 30, 62, 9, 1.5)} />
        <Fill tone="paper" d={rect(35, 46, 34, 4, 1) + rect(35, 55, 24, 4, 1)} />
        <Fill tone="slate" d="M88 44L122 58L107 63.5L101 79Z" />
        <Fill tone="slate-deep" d="M88 44L107 63.5L101 79Z" />
        <Fill tone="ochre" d={ellipse(134, 82, 2.4)} />
      </Screen>
    </IllustrationFrame>
  );
}
