import * as React from "react";
import { ellipse, rect, times } from "../flat/geometry";
import { OpenSlot, Rack, SHADE } from "../flat/parts";
import { Fill, Line } from "../flat/shapes";
import { IllustrationFrame, type IllustrationProps } from "../illustration-frame";

// Records and work over time: activity logs, the task list, schedules and migrations.

/** A dated record, newest entry first. */
export function ActivityIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="bars">
      <Fill tone="slate" d={rect(26, 10, 108, 90, 3)} />
      <Fill tone="paper" d={rect(31, 15, 98, 80, 1)} />
      <Line tone="indigo-tint" w={3} d="M46 27V83" />
      {[27, 45.7, 64.3, 83].map((y, i) => (
        <React.Fragment key={y}>
          <Fill tone={i === 0 ? "ochre" : "indigo"} d={ellipse(46, y, 5)} />
          <Fill tone={i === 0 ? "indigo" : "slate-soft"} d={rect(59, y - 2.2, i % 2 ? 42 : 58, 4.4, 1)} />
        </React.Fragment>
      ))}
    </IllustrationFrame>
  );
}

/** Work in a queue: nearly done, under way, waiting. */
export function TasksIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="half">
      {([[16, "indigo", 78], [45, "indigo", 46], [74, "slate", 0]] as const).map(([y, body, done]) => (
        <React.Fragment key={y}>
          <Fill tone={body} d={rect(18, y, 124, 26, 2)} />
          <Fill tone={SHADE[body]} d={rect(23, y + 5, 16, 16, 1)} />
          <Fill tone="indigo-tint" d={rect(48, y + 10, 84, 6, 1)} />
          {done > 0 && <Fill tone="ochre" d={rect(48, y + 10, done, 6, 1)} />}
        </React.Fragment>
      ))}
      <Line tone="paper" w={2.6} d="M27 29L30.5 32.5L36 25.5" />
    </IllustrationFrame>
  );
}

export function ScheduleIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="quarter">
      <Fill tone="indigo" d={rect(22, 16, 116, 84, 3)} />
      <Fill tone="paper" d={rect(27, 38, 106, 57, 1)} />
      <Fill tone="slate-deep" d={rect(44, 8, 7, 16, 1) + rect(109, 8, 7, 16, 1)} />
      {times(15).map((i) => (
        <Fill key={i} tone={i === 8 ? "ochre" : i < 8 ? "indigo-mid" : "indigo-tint"} d={rect(33 + (i % 5) * 19.6, 43 + Math.floor(i / 5) * 16.4, 15.4, 12.4, 1)} />
      ))}
    </IllustrationFrame>
  );
}

/** A workload leaving one rack for its place in another. */
export function MigrationIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      <Rack x={12} w={42} h={78} body="slate" />
      <OpenSlot x={106} y={22} w={42} h={78} />
      <Fill tone="indigo" d={rect(110, 60, 34, 36, 1)} />
      <Fill tone="paper" d={[65, 74, 83].map((y) => rect(115, y, 24, 5, 0.6)).join("")} />
      <Line tone="ochre" w={4} d="M62 58H97M86 47L97 58L86 69" />
    </IllustrationFrame>
  );
}
