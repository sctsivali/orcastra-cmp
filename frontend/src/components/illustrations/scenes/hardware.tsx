import * as React from "react";
import { ellipse, FLOOR, halfDisc, poly, rect } from "../flat/geometry";
import { Drums } from "../flat/parts";
import { Fill, Line, Print, Shadow, type Tone } from "../flat/shapes";
import { IllustrationFrame, type IllustrationProps } from "../illustration-frame";

// Host hardware, for the Technologies summary cards and the Regions counters.

const PINS = [48, 64, 80, 96, 112].map((at) => rect(at - 3, 8, 6, 104, 3) + rect(28, at - 23, 104, 6, 3)).join("");

export function CpuIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="blush">
      <Fill tone="mustard" d={PINS} />
      <Print tone="indigo" d={rect(38, 18, 84, 84, 5)} />
      <Fill tone="indigo-deep" d={poly([122, 20], [122, 102], [40, 102])} />
      <Fill tone="cream" d={rect(53, 33, 54, 54, 3)} />
      <Fill tone="terracotta" d={poly([80, 38], [102, 60], [80, 82], [58, 60])} />
      <Fill tone="terracotta-deep" d={poly([80, 38], [102, 60], [80, 82])} />
      <Fill tone="mustard" d={ellipse(80, 60, 8)} />
    </IllustrationFrame>
  );
}

function MemoryStick({ x, y, tone, shade }: { x: number; y: number; tone: Tone; shade: Tone }) {
  return (
    <>
      <Fill tone="mustard" d={rect(x + 6, y + 34, 48, 8) + rect(x + 60, y + 34, 44, 8)} />
      <Print tone={tone} d={rect(x, y, 110, 36, 3)} />
      <Fill tone={shade} d={poly([x + 78, y], [x + 108, y], [x + 110, y + 2], [x + 110, y + 34], [x + 108, y + 36], [x + 60, y + 36])} />
      <Fill tone="cream" d={[8, 33, 58, 83].map((dx) => rect(x + dx, y + 8, 19, 19, 1.5)).join("")} />
      <Line kind="mark" d={[8, 33, 58, 83].map((dx) => `M${x + dx + 5} ${y + 14}H${x + dx + 14}M${x + dx + 5} ${y + 20}H${x + dx + 11}`).join("")} fine />
    </>
  );
}

export function MemoryIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="aqua">
      <MemoryStick x={32} y={18} tone="terracotta" shade="terracotta-deep" />
      <MemoryStick x={16} y={68} tone="indigo" shade="indigo-deep" />
    </IllustrationFrame>
  );
}

export function StorageIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mustard">
      <Shadow cx={80} w={112} />
      <Drums cx={80} foot={FLOOR - 1} w={94} h={18} gap={8} tones={["indigo", "teal", "terracotta"]} />
    </IllustrationFrame>
  );
}

function Fan({ cx }: { cx: number }) {
  return (
    <>
      <Fill tone="cream" d={ellipse(cx, 60, 23)} />
      <Fill tone="cream-deep" d={halfDisc(cx, 60, 23, -45)} />
      {[0, 60, 120, 180, 240, 300].map((turn) => (
        <g key={turn} transform={`rotate(${turn} ${cx} 60)`}>
          <Fill tone={turn % 120 === 0 ? "terracotta" : "mustard"} d={`M${cx} 60C${cx - 9} 54 ${cx - 7} 43 ${cx + 2} 40C${cx + 5} 47 ${cx + 4} 54 ${cx} 60Z`} />
        </g>
      ))}
      <Fill tone="mark" d={ellipse(cx, 60, 4.5)} />
    </>
  );
}

export function GpuIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="blush">
      <Fill tone="mustard" d={rect(38, 92, 64, 10)} />
      <Fill tone="cream-deep" d={rect(10, 16, 7, 94, 2)} />
      <Print tone="teal" d={rect(16, 26, 128, 68, 5)} />
      <Fill tone="teal-deep" d={poly([144, 31], [144, 91], [141, 94], [80, 94])} />
      <Fan cx={49} />
      <Fan cx={108} />
      <Fill tone="indigo" d={rect(134, 38, 5, 44, 2.5)} />
    </IllustrationFrame>
  );
}
