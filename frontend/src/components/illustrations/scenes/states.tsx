import * as React from "react";
import { ellipse, halfDisc, poly, rect } from "../flat/geometry";
import { Rack } from "../flat/parts";
import { Fill, Line } from "../flat/shapes";
import { IllustrationFrame, type IllustrationProps } from "../illustration-frame";

// Gates and failures, drawn large on a page of their own.

/** A closed door and its card reader. */
export function AccessGateIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="rings">
      <Fill tone="slate-soft" d={rect(6, 14, 148, 86, 1)} />
      <Fill tone="stone-firm" d={[12, 25, 38, 130, 142].map((x) => rect(x, 20, 7, 80)).join("")} />
      <Fill tone="slate-deep" d={rect(52, 8, 58, 92, 1)} />
      <Fill tone="indigo" d={rect(57, 13, 48, 87)} />
      <Fill tone="indigo-deep" d={rect(81, 13, 24, 87)} />
      <Fill tone="indigo-tint" d={rect(65, 24, 11, 34, 1)} />
      <Fill tone="paper" d={rect(95, 55, 4, 14, 1)} />
      <Fill tone="indigo-deep" d={rect(116, 47, 11, 21, 1.5)} />
      <Fill tone="ochre" d={ellipse(121.5, 53, 2.2)} />
      <Fill tone="indigo-tint" d={rect(118.5, 59, 6, 1.6, 0.8) + rect(118.5, 62.5, 6, 1.6, 0.8)} />
    </IllustrationFrame>
  );
}

/** Two sides of a link that has come apart. */
export function DisconnectedIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      <Rack x={8} w={42} h={78} body="slate" />
      <Rack x={110} w={42} h={78} />
      <Line tone="slate" w={3} d="M50 60H60M100 60H110" />
      <Fill tone="slate" d={rect(58, 53, 10, 14, 1.5)} />
      <Fill tone="slate-deep" d={rect(68, 55.5, 5, 2.6) + rect(68, 62, 5, 2.6)} />
      <Fill tone="indigo" d={rect(88, 51, 13, 18, 1.5)} />
      <Line tone="ochre" w={2.6} d="M80.5 37V44M73 39L76 45M88 39L85 45" />
    </IllustrationFrame>
  );
}

/** A list read closely, with nothing under the glass. */
export function NoMatchIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      <Fill tone="slate" d={rect(20, 16, 96, 84, 3)} />
      <Fill tone="paper" d={rect(25, 21, 86, 74, 1)} />
      <Fill tone="slate-soft" d={[30, 47, 64, 81].map((y) => rect(33, y, 10, 7, 1) + rect(48, y + 2, 46, 3.4, 1)).join("")} />
      <Line tone="indigo-deep" w={9} d="M122 82L138 98" />
      <Fill tone="indigo" d={ellipse(104, 62, 28)} />
      <Fill tone="indigo-deep" d={halfDisc(104, 62, 28)} />
      <Fill tone="paper" d={ellipse(104, 62, 21)} />
      <Line open tone="slate" w={2} d="M92 62H116" />
    </IllustrationFrame>
  );
}

/** Every machine checked, nothing to report. */
export function AllClearIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      <Rack x={14} w={38} h={68} body="slate" />
      <Rack x={108} w={38} h={68} body="slate" />
      <Fill tone="paper" d="M80 8L120 21V54C120 78 102 92 80 101C58 92 40 78 40 54V21Z" />
      <Fill tone="indigo" d="M80 14V95C61 87 46 74 46 53V25Z" />
      <Fill tone="indigo-deep" d="M80 14L114 25V53C114 74 99 87 80 95Z" />
      <Line tone="paper" w={6.5} d="M64 54L76 66L98 42" />
    </IllustrationFrame>
  );
}

/** A signpost whose second arm names no place. */
export function NotFoundIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="half">
      <Fill tone="slate-deep" d={rect(76, 8, 8, 92, 1)} />
      <Fill tone="slate" d={rect(58, 96, 44, 4, 1)} />
      <Fill tone="indigo" d={poly([28, 18], [116, 18], [132, 31], [116, 44], [28, 44])} />
      <Fill tone="paper" d={rect(38, 28, 52, 5, 1)} />
      <Fill tone="ochre" d={ellipse(110, 31, 3)} />
      <Fill tone="slate" d={poly([132, 52], [44, 52], [28, 65], [44, 78], [132, 78])} />
      <Line open tone="paper" w={2.4} d="M56 65H120" />
    </IllustrationFrame>
  );
}
