import * as React from "react";
import { ellipse, FLOOR, halfDisc, poly, polar, rect } from "../flat/geometry";
import { Cabinet, Certificate, Key, Legs, Monitor, RecordPlayer, StatusToken, type TokenGlyph } from "../flat/parts";
import { Fill, Line, Print, Shadow } from "../flat/shapes";
import { IllustrationFrame, type IllustrationProps } from "../illustration-frame";

// Data tiles show these at 88px, so each is one or two large forms and its fine lines drop out. A
// scene names the tile's subject; the number beside it is the only thing that changes.

export function ClustersIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="aqua">
      <Shadow cx={80} w={120} />
      <Cabinet x={24} w={56} units={4} unit={20} tone="indigo" />
      <Cabinet x={86} w={50} units={2} unit={20} tone="terracotta" />
    </IllustrationFrame>
  );
}

/** A console set, screen lit, with a container standing on it: machines and containers together. */
export function InstancesIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mustard">
      <Shadow cx={80} w={124} />
      <Legs x={22} w={116} y={FLOOR - 12} h={12} />
      <Print tone="teal" d={rect(20, 38, 120, 60, 6)} />
      <Fill tone="teal-deep" d={rect(110, 38, 30, 60, 6)} />
      <Fill tone="cream" d="M30 50C50 46 82 46 102 50C105 60 105 76 102 86C82 90 50 90 30 86C27 76 27 60 30 50Z" />
      <Line kind="mark" bold d="M42 60L52 68L42 76M58 77H74" />
      <Fill tone="mustard" d={ellipse(125, 56, 6) + ellipse(125, 74, 6)} />
      <Print tone="indigo" d={rect(34, 10, 30, 28, 2)} />
      <Fill tone="indigo-deep" d={rect(49, 10, 15, 28, 2)} />
      <Print tone="terracotta" d={rect(68, 18, 22, 20, 2)} />
      <Fill tone="terracotta-deep" d={poly([79, 18], [90, 18], [90, 38], [79, 38])} />
    </IllustrationFrame>
  );
}

/** The needle is down: something is playing. */
export function RunningIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="blush">
      <Shadow cx={80} w={130} />
      <RecordPlayer playing />
    </IllustrationFrame>
  );
}

/** The same turntable at rest, its arm parked. */
export function StoppedIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="aqua">
      <Shadow cx={80} w={130} />
      <RecordPlayer playing={false} />
    </IllustrationFrame>
  );
}

/** A roadside warning sign. */
export function WarningsIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="blush">
      <Shadow cx={80} w={84} />
      <Fill tone="wood" d={poly([48, 82], [56, 82], [44, FLOOR], [40, FLOOR]) + poly([104, 82], [112, 82], [120, FLOOR], [116, FLOOR])} />
      <Print tone="indigo" d="M74 9C77 4 83 4 86 9L134 84C137 90 134 95 128 95H32C26 95 23 90 26 84Z" />
      <Fill tone="mustard" d="M80 19L122 86H38Z" />
      <Fill tone="mustard-deep" d="M80 19L122 86H80Z" />
      <Fill tone="mark" d={poly([75, 40], [85, 40], [82.5, 66], [77.5, 66]) + ellipse(80, 75, 4.6)} />
    </IllustrationFrame>
  );
}

// Key and certificate tiles: the thing itself, and for a status tile a seal in front of it.

function KeyStatus({ glyph }: { glyph: TokenGlyph }) {
  return (
    <>
      <Key cx={46} cy={31} length={52} radius={28} shaft={14} />
      <StatusToken cx={110} cy={74} glyph={glyph} radius={35} />
    </>
  );
}

export function KeysActiveIllustration(props: IllustrationProps) {
  return <IllustrationFrame {...props} field="blush"><KeyStatus glyph="check" /></IllustrationFrame>;
}

export function KeysExpiredIllustration(props: IllustrationProps) {
  return <IllustrationFrame {...props} field="aqua"><KeyStatus glyph="clock" /></IllustrationFrame>;
}

export function KeysRevokedIllustration(props: IllustrationProps) {
  return <IllustrationFrame {...props} field="mustard"><KeyStatus glyph="cross" /></IllustrationFrame>;
}

/** Certificates held for the fleet: one framed behind another. */
export function CertificatesIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mustard">
      <Certificate x={18} y={10} w={86} h={62} tone="teal" />
      <Certificate x={50} y={36} w={92} h={66} />
    </IllustrationFrame>
  );
}

function CertificateStatus({ glyph }: { glyph: TokenGlyph }) {
  return (
    <>
      <Certificate x={18} y={14} w={100} h={74} />
      <StatusToken cx={112} cy={78} glyph={glyph} radius={31} />
    </>
  );
}

export function CertificatesValidIllustration(props: IllustrationProps) {
  return <IllustrationFrame {...props} field="blush"><CertificateStatus glyph="check" /></IllustrationFrame>;
}

export function CertificatesExpiringIllustration(props: IllustrationProps) {
  return <IllustrationFrame {...props} field="aqua"><CertificateStatus glyph="clock" /></IllustrationFrame>;
}

export function CertificatesExpiredIllustration(props: IllustrationProps) {
  return <IllustrationFrame {...props} field="mustard"><CertificateStatus glyph="cross" /></IllustrationFrame>;
}

// Session tiles: a console open on a screen, time spent in it, and data leaving or arriving.

export function SessionsActiveIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mustard">
      <Shadow cx={80} w={90} />
      <Monitor>
        <Line kind="mark" bold d="M46 42L58 52L46 62M66 62H86" />
        <Fill tone="teal" d={ellipse(115, 38, 5)} />
      </Monitor>
    </IllustrationFrame>
  );
}

function Tray({ down }: { down: boolean }) {
  const tone = down ? "indigo" : "terracotta";
  const arrow = down
    ? poly([60, 6], [100, 6], [100, 40], [124, 40], [80, 82], [36, 40], [60, 40])
    : poly([80, 4], [124, 46], [100, 46], [100, 82], [60, 82], [60, 46], [36, 46]);
  const shade = down
    ? poly([80, 6], [100, 6], [100, 40], [124, 40], [80, 82])
    : poly([80, 4], [124, 46], [100, 46], [100, 82], [80, 82]);
  return (
    <>
      <Shadow cx={80} w={124} />
      <Fill tone="cream-deep" d={poly([28, 66], [132, 66], [142, 80], [18, 80])} />
      <Print tone={tone} d={arrow} />
      <Fill tone={down ? "indigo-deep" : "terracotta-deep"} d={shade} />
      <Print tone="teal" d={poly([18, 78], [142, 78], [136, 102], [24, 102])} />
      <Fill tone="teal-deep" d={poly([92, 78], [142, 78], [136, 102], [76, 102])} />
      <Fill tone="mustard" d={rect(66, 86, 28, 7, 3.5)} />
      <Fill tone="wood" d={poly([32, 102], [40, 102], [36, FLOOR], [33, FLOOR]) + poly([120, 102], [128, 102], [127, FLOOR], [124, FLOOR])} />
    </>
  );
}

export function DownloadIllustration(props: IllustrationProps) {
  return <IllustrationFrame {...props} field="mustard"><Tray down /></IllustrationFrame>;
}

export function UploadIllustration(props: IllustrationProps) {
  return <IllustrationFrame {...props} field="aqua"><Tray down={false} /></IllustrationFrame>;
}

/** A desk clock on splayed legs. */
export function DurationIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="blush">
      <Shadow cx={80} w={90} />
      <Fill tone="wood" d={poly([48, 80], [58, 88], [42, FLOOR], [38, FLOOR]) + poly([112, 80], [102, 88], [118, FLOOR], [122, FLOOR])} />
      <Print tone="indigo" d={ellipse(80, 54, 46)} />
      <Fill tone="indigo-deep" d={halfDisc(80, 54, 46)} />
      <Fill tone="cream" d={ellipse(80, 54, 35)} />
      {Array.from({ length: 12 }, (_, i) => {
        const [cx, cy] = polar(80, 54, 28, i * 30);
        return <Fill key={i} tone={i % 3 === 0 ? "terracotta" : "mustard"} d={ellipse(cx, cy, i % 3 === 0 ? 3.4 : 2)} />;
      })}
      <Line kind="mark" bold d="M80 54V33M80 54L96 63" />
      <Fill tone="mark" d={ellipse(80, 54, 4)} />
    </IllustrationFrame>
  );
}
