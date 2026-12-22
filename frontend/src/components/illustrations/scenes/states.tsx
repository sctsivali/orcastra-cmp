import * as React from "react";
import { ellipse, rect } from "../flat/geometry";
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
