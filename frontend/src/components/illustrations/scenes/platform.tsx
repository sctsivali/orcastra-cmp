import * as React from "react";
import { band, ellipse, halfDisc, poly, polar, rect, run, times } from "../flat/geometry";
import { Block, Pane, Rack, Screen, SHADE, type Body } from "../flat/parts";
import { Fill, Line } from "../flat/shapes";
import { IllustrationFrame, type IllustrationProps } from "../illustration-frame";

// Home's feature cards, its totals and its call to action.

const LOAD: ReadonlyArray<readonly [number, number]> = [[98, 4], [115, 3], [132, 2]];
const LOAD_BODY: readonly Body[] = ["indigo", "slate", "indigo-mid"];

/** A control plane between the clusters it runs. */
export function MultiClusterIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      <Line tone="slate" d="M36 50V36H60M100 36H124V50" />
      <Rack x={20} w={32} h={50} body="slate" />
      <Rack x={60} w={40} h={80} lit={2} />
      <Rack x={108} w={32} h={50} body="slate" />
      <Fill tone="ochre" d={ellipse(36, 36, 3.4) + ellipse(124, 36, 3.4)} />
    </IllustrationFrame>
  );
}

/** A virtual machine beside stacked containers. */
export function WorkloadsIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="quarter">
      <Pane x={14} y={38} w={76} h={62}>
        <Line tone="indigo" w={3} d="M27 62L35 69L27 76" />
        <Line tone="slate" w={3} d="M41 77H54" />
      </Pane>
      {LOAD.map(([x, count], column) =>
        times(count).map((i) => {
          const y = 85 - i * 17;
          const body = LOAD_BODY[(i + column) % 3];
          return (
            <React.Fragment key={`${x}:${i}`}>
              <Fill tone={body} d={rect(x, y, 15, 15, 1)} />
              <Line fine tone={SHADE[body]} w={1.3} d={[4.5, 7.5, 10.5].map((dx) => `M${x + dx} ${y + 4}V${y + 11}`).join("")} />
            </React.Fragment>
          );
        }),
      )}
    </IllustrationFrame>
  );
}

export function PerformanceIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      {(["indigo-tint", "indigo-tint", "indigo-mid", "indigo", "indigo-deep"] as const).map((tone, i) => (
        <Fill key={i} tone={tone} d={band(80, 92, 42, 60, 181 + i * 36, 215 + i * 36)} />
      ))}
      <Line fine tone="slate" w={1.1} d={times(21).map((i) => run(polar(80, 92, 38, 183 + i * 8.7), polar(80, 92, i % 5 ? 35.5 : 33, 183 + i * 8.7))).join("")} />
      <Fill tone="ochre" d={poly(polar(80, 92, 4, -140), polar(80, 92, 50, -46), polar(80, 92, 4, 48))} />
      <Fill tone="indigo-deep" d={ellipse(80, 92, 8)} />
      <Fill tone="paper" d={ellipse(80, 92, 3)} />
      <Fill tone="slate-deep" d={rect(18, 96, 124, 4, 1)} />
    </IllustrationFrame>
  );
}

/** Capacity added one unit at a time. */
export function ScaleIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="bars">
      {times(4).map((column) =>
        times(column + 1).map((i) => {
          const x = 20 + column * 31;
          const y = 82 - i * 20;
          const newest = column === 3 && i === 3;
          const body = newest ? "indigo-mid" : column % 2 ? "indigo" : "slate";
          return (
            <React.Fragment key={`${column}:${i}`}>
              <Fill tone={body} d={rect(x, y, 27, 18, 1.5)} />
              <Fill tone="paper" d={rect(x + 4, y + 5, 14, 2.4, 1)} />
              <Fill fine tone={newest ? "indigo-tint" : column % 2 ? "indigo-mid" : "slate-soft"} d={rect(x + 4, y + 10, 9, 2.4, 1)} />
              <Fill tone={newest ? "ochre" : "paper"} d={ellipse(x + 21.5, y + 6.2, 1.7)} />
            </React.Fragment>
          );
        }),
      )}
    </IllustrationFrame>
  );
}

export function ProjectsIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="bars">
      <Fill tone="indigo-deep" d="M20 24H62L70 34H136A3 3 0 0 1 139 37V90H20Z" />
      <Fill tone="paper" d={rect(30, 40, 100, 40, 1)} />
      <Fill tone="slate-soft" d={rect(38, 47, 44, 3.4, 1)} />
      <Fill tone="indigo" d="M14 54H146L139 97A3 3 0 0 1 136 100H24A3 3 0 0 1 21 97Z" />
      <Fill tone="indigo-tint" d={rect(30, 66, 34, 6, 1)} />
      <Fill tone="ochre" d={ellipse(128, 69, 3)} />
    </IllustrationFrame>
  );
}

export function MonitoringIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="bars">
      <Screen>
        <Line fine tone="indigo-tint" w={0.8} d="M26 34H102M26 50H102M26 66H102" />
        <Fill tone="indigo-tint" d="M26 82V66L40 58L52 64L66 44L80 50L102 32V82Z" />
        <Line tone="indigo" w={2.6} d="M26 66L40 58L52 64L66 44L80 50L102 32" />
        <Fill tone="ochre" d={ellipse(102, 32, 3.6)} />
        <Fill tone="slate" d={rect(111, 58, 5, 24) + rect(118, 46, 5, 36) + rect(125, 52, 5, 30) + rect(132, 36, 5, 46)} />
      </Screen>
    </IllustrationFrame>
  );
}

export function SecurityIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="target">
      <Fill tone="paper" d="M80 10L124 24V58C124 82 104 98 80 108C56 98 36 82 36 58V24Z" />
      <Fill tone="indigo" d="M80 16V102C58 92 42 78 42 57V28Z" />
      <Fill tone="indigo-deep" d="M80 16L118 28V57C118 78 102 92 80 102Z" />
      <Fill tone="paper" d={ellipse(80, 52, 13)} />
      <Fill tone="indigo-deep" d={`${ellipse(80, 49.5, 4.4)}M78 50H82L84.4 60H75.6Z`} />
    </IllustrationFrame>
  );
}

/** A data centre campus: the office tower and its machine hall. */
export function GetStartedIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="horizon">
      <Block x={22} y={17} w={34} body="slate" rows={7} cols={4} />
      <Fill tone="ochre" d={rect(33.5, 46, 5, 6) + rect(40.5, 68, 5, 6)} />
      <Fill tone="indigo-deep" d={rect(56, 48, 104, 52)} />
      <Fill tone="indigo-tint" d={times(13).map((i) => rect(58 + i * 7.8, 54, 5, 19)).join("")} />
      <Fill tone="indigo" d={times(13).map((i) => rect(58 + i * 7.8, 79, 5, 21)).join("")} />
      <Fill tone="ochre" d={rect(104.8, 79, 5, 21)} />
      <Fill tone="paper" d={rect(52, 44, 112, 5) + rect(52, 73.5, 112, 4) + rect(20, 13, 38, 4)} />
      {[-22, -6, 176, 192].map((x) => (
        <React.Fragment key={x}>
          <Fill tone="slate-deep" d={rect(x - 0.9, 78, 1.8, 22)} />
          <Fill tone="slate" d={ellipse(x, 72, 9)} />
          <Fill tone="slate-deep" d={halfDisc(x, 72, 9)} />
        </React.Fragment>
      ))}
    </IllustrationFrame>
  );
}
