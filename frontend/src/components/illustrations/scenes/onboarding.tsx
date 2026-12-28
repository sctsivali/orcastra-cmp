import * as React from "react";
import { ellipse, halfDisc, poly, rect, times } from "../flat/geometry";
import { Block, Disk, OpenDisk, OpenSlot, Pane, Person, Rack } from "../flat/parts";
import { Fill, Line } from "../flat/shapes";
import { IllustrationFrame, type IllustrationProps } from "../illustration-frame";

// First-run lists. A list with nothing in it shows one thing in place and the rest still open.

const SWITCHED = [32, 80, 128] as const;
const TAKEN = 13;

export function EmptyInstancesIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      <Fill tone="slate" d={rect(22, 20, 116, 80, 3)} />
      <Fill tone="slate-deep" d={rect(28, 26, 104, 68, 1)} />
      <OpenSlot x={32} y={30} w={96} h={18} tone="slate-soft" />
      <OpenSlot x={32} y={51} w={96} h={18} tone="slate-soft" />
      <Line tone="paper" w={2.4} d="M80 55.5V64.5M75.5 60H84.5" />
      <Fill tone="indigo" d={rect(32, 72, 96, 18, 1)} />
      <Fill tone="indigo-tint" d={rect(39, 77, 38, 2.6, 1)} />
      <Fill tone="indigo-mid" d={rect(39, 82.5, 24, 2.6, 1)} />
      <Fill tone="ochre" d={ellipse(119, 81, 2.6)} />
    </IllustrationFrame>
  );
}

export function EmptyClustersIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="quarter">
      <OpenSlot x={18} y={42} w={36} h={58} />
      <Rack x={60} w={40} h={82} lit={1} />
      <OpenSlot x={106} y={42} w={36} h={58} />
      <Line tone="slate" w={2.4} d="M36 66V76M31 71H41M124 66V76M119 71H129" />
    </IllustrationFrame>
  );
}

/** Earlier states kept behind the current one. */
export function SnapshotsIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="bars">
      <Fill tone="slate-soft" d={rect(46, 12, 98, 62, 2)} />
      <Fill tone="indigo-mid" d={rect(31, 24, 98, 62, 2)} />
      <Pane x={16} y={36} w={98} h={64}>
        <Fill tone="indigo-tint" d={rect(26, 55, 44, 5, 1) + rect(26, 66, 30, 5, 1)} />
      </Pane>
      <Fill tone="paper" d={ellipse(116, 76, 24)} />
      <Line tone="indigo" w={3.6} d="M99.5 70A17.5 17.5 0 1 1 99.5 82M98 60V71H109" />
      <Line tone="ochre" w={3.6} d="M116 66V77L124 81" />
    </IllustrationFrame>
  );
}

export function PoliciesIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="half">
      <Fill tone="slate" d={rect(24, 10, 84, 90, 3)} />
      <Fill tone="paper" d={rect(30, 16, 72, 78, 1)} />
      {[27, 45, 63].map((y) => (
        <React.Fragment key={y}>
          <Line tone="indigo" w={3} d={`M38 ${y + 3}L42 ${y + 7}L49 ${y - 1}`} />
          <Fill tone="slate-soft" d={rect(56, y + 1, 36, 4, 1)} />
        </React.Fragment>
      ))}
      <Fill tone="paper" d="M110 42L141 52V72C141 87 128 97 110 104C92 97 79 87 79 72V52Z" />
      <Fill tone="indigo" d="M110 47V98C94 92 84 84 84 71V55.5Z" />
      <Fill tone="indigo-deep" d="M110 47L136 55.5V71C136 84 126 92 110 98Z" />
      <Line tone="paper" w={4} d="M100 72L107.5 79.5L121 65" />
    </IllustrationFrame>
  );
}

export function UsersIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      <Person cx={38} top={30} k={0.92} body="slate" />
      <Person cx={122} top={30} k={0.92} body="slate" />
      <Fill tone="mist-soft" d={ellipse(80, 28, 18)} />
      <Person cx={80} top={13} k={1.16} body="indigo" />
    </IllustrationFrame>
  );
}

/** Two houses on one platform. */
export function OrganizationsIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="quarter">
      <Block x={16} y={34} w={46} body="slate" rows={5} cols={4} />
      <Block x={96} y={12} w={48} body="indigo" rows={7} cols={4} />
      <Fill tone="slate-deep" d={rect(62, 70, 34, 5)} />
      <Fill tone="indigo-tint" d={rect(62, 75, 34, 9)} />
      <Fill tone="ochre" d={rect(116, 90, 8, 10)} />
    </IllustrationFrame>
  );
}

export function RegionsIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      <Fill tone="indigo" d={ellipse(74, 54, 46)} />
      <Fill tone="indigo-deep" d={halfDisc(74, 54, 46)} />
      <Line tone="indigo-mid" w={2} d={`${ellipse(74, 54, 20, 46)}M74 8V100M28 54H120M34.5 31H113.5M34.5 77H113.5`} />
      <Fill tone="paper" d="M114 74C100 56 94 49 94 38A20 20 0 0 1 134 38C134 49 128 56 114 74Z" />
      <Fill tone="ochre" d="M114 67C103 53 98 47 98 38A16 16 0 0 1 130 38C130 47 125 53 114 67Z" />
      <Fill tone="paper" d={ellipse(114, 38, 6.4)} />
    </IllustrationFrame>
  );
}

/** Installation media, half out of its sleeve. */
export function IsoImagesIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="bars">
      <Fill tone="slate-soft" d={ellipse(102, 56, 43)} />
      <Fill tone="slate" d={halfDisc(102, 56, 43)} />
      <Fill tone="paper" d={ellipse(102, 56, 15)} />
      <Fill tone="ochre" d={ellipse(102, 56, 5)} />
      <Fill tone="indigo" d={rect(14, 12, 78, 88, 3)} />
      <Fill tone="indigo-deep" d={rect(84, 12, 8, 88, 3)} />
      <Fill tone="paper" d={rect(24, 26, 48, 26, 1)} />
      <Fill tone="slate-soft" d={rect(30, 33, 28, 4, 1) + rect(30, 41, 18, 4, 1)} />
      <Fill tone="indigo-mid" d={rect(24, 80, 24, 5, 1)} />
    </IllustrationFrame>
  );
}

/** Machines on one switch. */
export function NetworksIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="dots">
      <Line tone="slate" w={2.6} d="M32 38V54H128V38M80 38V70" />
      {SWITCHED.map((x, i) => (
        <React.Fragment key={x}>
          <Fill tone={i === 1 ? "indigo" : "slate"} d={rect(x - 17, 12, 34, 28, 2)} />
          <Fill tone="paper" d={rect(x - 12, 17, 24, 18, 1)} />
          <Fill tone={i === 1 ? "indigo-mid" : "slate-soft"} d={rect(x - 8, 24, 16, 4, 1)} />
        </React.Fragment>
      ))}
      <Fill tone="indigo" d={rect(14, 68, 132, 32, 3)} />
      <Fill tone="indigo-deep" d={rect(20, 74, 120, 20, 1)} />
      <Fill tone="paper" d={times(6).map((i) => rect(26 + i * 15, 79, 10, 10, 1)).join("")} />
      <Fill tone="ochre" d={ellipse(127, 84, 3)} />
    </IllustrationFrame>
  );
}

export function EmptyVolumesIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="arc">
      <Fill tone="slate" d={rect(16, 16, 128, 84, 3)} />
      <Fill tone="slate-deep" d={rect(22, 22, 116, 72, 1)} />
      <Fill tone="indigo" d={rect(27, 27, 32, 62, 1.5)} />
      <Fill tone="indigo-tint" d={rect(33, 34, 20, 4, 1) + rect(33, 42, 13, 4, 1)} />
      <Fill tone="indigo-deep" d={rect(33, 72, 20, 10, 1)} />
      <Fill tone="ochre" d={ellipse(48, 77, 2.4)} />
      <OpenSlot x={64} y={27} w={32} h={62} tone="slate-soft" />
      <OpenSlot x={101} y={27} w={32} h={62} tone="slate-soft" />
      <Line tone="paper" w={2.4} d="M80 53V63M75 58H85" />
    </IllustrationFrame>
  );
}

export function EmptyPoolsIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="quarter">
      <OpenDisk cx={80} y={28} rx={46} h={17} />
      <OpenDisk cx={80} y={51} rx={46} h={17} />
      <Disk cx={80} y={74} rx={46} h={17} body="indigo" lit />
    </IllustrationFrame>
  );
}

/** A sealed package, ready to be deployed. */
export function ImagesIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="half">
      <Fill tone="indigo" d={poly([30, 14], [130, 14], [144, 38], [16, 38])} />
      <Fill tone="indigo-deep" d={poly([80, 14], [130, 14], [144, 38], [80, 38])} />
      <Fill tone="slate" d={rect(16, 38, 128, 62)} />
      <Fill tone="slate-deep" d={rect(80, 38, 64, 62)} />
      <Fill tone="indigo-tint" d={poly([71, 14], [89, 14], [91, 38], [91, 54], [69, 54], [69, 38])} />
      <Fill tone="paper" d={rect(26, 72, 38, 20, 1)} />
      <Fill tone="slate-soft" d={rect(31, 77, 22, 3, 1) + rect(31, 84, 14, 3, 1)} />
      <Fill tone="ochre" d={ellipse(132, 88, 3)} />
    </IllustrationFrame>
  );
}

/** An address block: the taken range, the next free address, and the rest. */
export function IpamIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="bars">
      <Fill tone="slate" d={rect(12, 14, 136, 86, 3)} />
      <Fill tone="slate-deep" d={rect(17, 19, 126, 76, 1.5)} />
      {times(32).map((i) => (
        <Fill
          key={i}
          tone={i < TAKEN ? "indigo-mid" : i === TAKEN ? "ochre" : "slate-soft"}
          d={rect(21.5 + (i % 8) * 14.9, 23 + Math.floor(i / 8) * 17.6, 12.7, 14.6, 1)}
        />
      ))}
    </IllustrationFrame>
  );
}

export function ProfilesIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="half">
      <Fill tone="indigo" d={rect(18, 12, 124, 88, 3)} />
      <Fill tone="paper" d={rect(23, 17, 114, 78, 1)} />
      {([[34, 98], [56, 58], [78, 82]] as const).map(([y, x], i) => (
        <React.Fragment key={y}>
          <Fill tone="indigo-tint" d={rect(34, y - 2.5, 92, 5, 2.5)} />
          <Fill tone="indigo" d={rect(34, y - 2.5, x - 34, 5, 2.5)} />
          <Fill tone={i === 1 ? "ochre" : "slate"} d={ellipse(x, y, 7.6)} />
          <Fill tone="paper" d={ellipse(x, y, 2.8)} />
        </React.Fragment>
      ))}
    </IllustrationFrame>
  );
}
