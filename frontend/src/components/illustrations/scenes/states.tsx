import * as React from "react";
import { ellipse, FLOOR, poly, rect, star } from "../flat/geometry";
import { Fill, Line, Print, Shadow } from "../flat/shapes";
import { IllustrationFrame, type IllustrationProps } from "../illustration-frame";

// Gates and failures, drawn calm: the message and the next step are in the text, and the scene
// only names the situation (a closed door, or a connection that did not hold).

/** A front door, closed, in a breeze-block wall. */
export function AccessGateIllustration(props: IllustrationProps) {
  const block = 22;
  return (
    <IllustrationFrame {...props} field="aqua">
      <Shadow cx={80} w={168} />
      <Fill tone="cream" d={rect(2, FLOOR - block * 4, block * 2, block * 4) + rect(114, FLOOR - block * 4, block * 2, block * 4)} />
      {[2, 24, 114, 136].flatMap((x) => [0, 1, 2, 3].map((row) => {
        const [cx, cy] = [x + block / 2, FLOOR - block * (row + 0.5)];
        return (
          <React.Fragment key={`${x}:${row}`}>
            <Fill tone="terracotta" d={ellipse(cx, cy, 8.6)} />
            <Fill tone="cream" d={star(cx, cy, 9, 4, 0.42)} />
          </React.Fragment>
        );
      }))}
      <Fill tone="indigo-deep" d={rect(46, 6, 68, FLOOR - 6)} />
      <Print tone="mustard" d={rect(53, 13, 54, FLOOR - 13)} />
      <Fill tone="mustard-deep" d={rect(80, 13, 27, FLOOR - 13)} />
      {[22, 42, 62].map((y) => (
        <React.Fragment key={y}>
          <Fill tone="indigo" d={rect(61, y, 15, 15)} />
          <Fill tone="indigo-soft" d={poly([61, y], [76, y], [61, y + 15])} />
        </React.Fragment>
      ))}
      <Fill tone="cream" d={star(95, 66, 14, 8, 0.5)} />
      <Fill tone="mark" d={ellipse(95, 64, 2.6) + poly([93.8, 65], [96.2, 65], [98, 71.5], [92, 71.5])} />
      <Print tone="teal" d={poly([-14, 92], [4, 92], [0, FLOOR], [-10, FLOOR])} />
      <Fill tone="teal-deep" d="M-5 92C-20 84 -24 68 -21 58C-10 66 -5 78 -5 92ZM-5 92C-6 74 0 60 10 54C13 70 8 84 -5 92Z" />
      <Line d="M-28 110H188" />
    </IllustrationFrame>
  );
}

/** A plug pulled from its socket. */
export function DisconnectedIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="blush" patch={1}>
      <Line bold d="M-26 96C-6 110 20 108 22 84C23 70 30 60 42 60" />
      <Print tone="terracotta" d="M40 40H62C70 40 74 46 74 52V68C74 74 70 80 62 80H40C32 76 32 44 40 40Z" />
      <Fill tone="terracotta-deep" d="M34 60H74V68C74 74 70 80 62 80H40C36 78 34 70 34 60Z" />
      <Fill tone="wood" d={rect(74, 47, 15, 5, 1.5) + rect(74, 68, 15, 5, 1.5)} />
      <Print tone="indigo" d={rect(108, 20, 44, 80, 6)} />
      <Fill tone="indigo-deep" d={poly([152, 26], [152, 94], [146, 100], [112, 100])} />
      <Fill tone="cream" d={ellipse(130, 60, 17)} />
      <Fill tone="mark" d={rect(121, 50, 5, 9, 1.5) + rect(134, 50, 5, 9, 1.5) + ellipse(130, 68, 3)} />
      <Fill tone="mustard" d={star(98, 34, 8) + star(100, 86, 6)} />
    </IllustrationFrame>
  );
}
