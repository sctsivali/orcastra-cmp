import * as React from "react";
import { band, ellipse, rect, times } from "../flat/geometry";
import { Disk, SHADE } from "../flat/parts";
import { Fill } from "../flat/shapes";
import { IllustrationFrame, type IllustrationProps } from "../illustration-frame";

// Technologies and Regions: what the fleet is made of.

export function CpuIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="quarter">
      <Fill
        tone="slate"
        d={times(6).map((i) => rect(49 + i * 11, 12, 6, 88, 1) + rect(36, 25 + i * 11, 88, 6, 1)).join("")}
      />
      <Fill tone="indigo" d={rect(42, 18, 76, 76, 3)} />
      <Fill tone="indigo-deep" d="M118 21V91A3 3 0 0 1 115 94H42Z" />
      <Fill tone="paper" d={rect(57, 33, 46, 46, 1.5)} />
      <Fill tone="indigo-tint" d={rect(62, 38, 16, 16) + rect(82, 38, 16, 16) + rect(62, 58, 16, 16)} />
      <Fill tone="ochre" d={rect(82, 58, 16, 16)} />
    </IllustrationFrame>
  );
}

export function MemoryIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="half">
      {([[24, "slate"], [66, "indigo"]] as const).map(([y, body]) => (
        <React.Fragment key={y}>
          <Fill tone="slate-soft" d={times(12).map((i) => rect(18 + i * 10.4, y + 26, 7, 8)).join("")} />
          <Fill tone={body} d={rect(14, y, 132, 29, 2)} />
          <Fill tone={SHADE[body]} d={rect(80, y, 66, 29, 2)} />
          <Fill tone="paper" d={times(6).map((i) => rect(22 + i * 20, y + 7, 14, 15, 1)).join("")} />
        </React.Fragment>
      ))}
      <Fill tone="ochre" d={ellipse(141, 72, 2)} />
    </IllustrationFrame>
  );
}

export function StorageIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      <Disk cx={80} y={74} rx={46} h={17} body="slate" />
      <Disk cx={80} y={51} rx={46} h={17} body="indigo" />
      <Disk cx={80} y={28} rx={46} h={17} body="indigo-mid" lit />
    </IllustrationFrame>
  );
}

export function GpuIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="quarter">
      <Fill tone="slate-soft" d={rect(12, 20, 6, 80, 1)} />
      <Fill tone="slate-deep" d={rect(40, 88, 64, 9, 1)} />
      <Fill tone="slate" d={rect(18, 26, 130, 62, 3)} />
      <Fill tone="slate-deep" d={rect(26, 33, 106, 48, 2)} />
      {[54, 104].map((cx) => (
        <React.Fragment key={cx}>
          <Fill tone="paper" d={ellipse(cx, 56, 20)} />
          <Fill tone="indigo" d={times(6).map((i) => band(cx, 56, 6, 17, i * 60, i * 60 + 36)).join("")} />
          <Fill tone="indigo-deep" d={ellipse(cx, 56, 5)} />
        </React.Fragment>
      ))}
      <Fill tone="ochre" d={rect(138, 40, 4, 12, 1)} />
    </IllustrationFrame>
  );
}
