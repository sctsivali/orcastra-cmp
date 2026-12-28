import * as React from "react";
import { ellipse, halfDisc, poly, polar, rect, run, times } from "../flat/geometry";
import { arrow, Certificate, Key, Pane, Rack, Screen, Seal, type SealGlyph } from "../flat/parts";
import { Fill, Line } from "../flat/shapes";
import { IllustrationFrame, type IllustrationProps } from "../illustration-frame";

// Data tiles show these at 88px, so each is one or two large forms and its fine marks drop out. A
// scene names the tile's subject; the number beside it is the only thing that changes.

export function ClustersIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      <Rack x={26} w={48} h={86} lit={2} />
      <Rack x={82} w={48} h={59} body="slate" />
    </IllustrationFrame>
  );
}

export function InstancesIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="quarter">
      <Pane x={18} y={18} w={124} h={82}>
        <Line tone="indigo" w={5.5} d="M37 47L52 60L37 73" />
        <Line tone="slate" w={5.5} d="M63 75H88" />
      </Pane>
    </IllustrationFrame>
  );
}

export function RunningIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      <Rack x={18} w={62} h={74} body="slate" />
      <Fill tone="indigo" d={ellipse(106, 62, 38)} />
      <Fill tone="indigo-deep" d={halfDisc(106, 62, 38)} />
      <Fill tone="paper" d={poly([94, 43], [128, 62], [94, 81])} />
    </IllustrationFrame>
  );
}

export function StoppedIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="half">
      <Rack x={18} w={62} h={74} body="indigo" />
      <Fill tone="slate" d={ellipse(106, 62, 38)} />
      <Fill tone="slate-deep" d={halfDisc(106, 62, 38)} />
      <Fill tone="paper" d={rect(92, 48, 28, 28, 1.5)} />
    </IllustrationFrame>
  );
}

export function WarningsIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="quarter">
      <Fill tone="indigo" d="M75 14A6 6 0 0 1 85 14L137 91A6 6 0 0 1 132 100H28A6 6 0 0 1 23 91Z" />
      <Fill tone="indigo-deep" d="M80 11.4A6 6 0 0 1 85 14L137 91A6 6 0 0 1 132 100H80Z" />
      <Fill tone="paper" d={poly([80, 28], [121, 90], [39, 90])} />
      <Fill tone="ochre" d={poly([75, 46], [85, 46], [83, 70], [77, 70]) + ellipse(80, 79, 4.6)} />
    </IllustrationFrame>
  );
}

function KeyState({ glyph }: { glyph: SealGlyph }) {
  return (
    <>
      <Key cx={48} cy={40} radius={28} />
      <Seal cx={109} cy={67} radius={33} glyph={glyph} />
    </>
  );
}

export function KeysActiveIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="quarter">
      <KeyState glyph="check" />
    </IllustrationFrame>
  );
}

export function KeysExpiredIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="quarter">
      <KeyState glyph="clock" />
    </IllustrationFrame>
  );
}

export function KeysRevokedIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="quarter">
      <KeyState glyph="cross" />
    </IllustrationFrame>
  );
}

export function CertificatesIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="bars">
      <Certificate x={44} y={16} w={100} h={68} body="slate" />
      <Certificate x={16} y={32} w={100} h={68} />
      <Fill tone="ochre" d={ellipse(98, 82, 6)} />
    </IllustrationFrame>
  );
}

function CertificateState({ glyph }: { glyph: SealGlyph }) {
  return (
    <>
      <Certificate x={16} y={18} w={106} h={74} />
      <Seal cx={118} cy={72} radius={28} glyph={glyph} />
    </>
  );
}

export function CertificatesValidIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="bars">
      <CertificateState glyph="check" />
    </IllustrationFrame>
  );
}

export function CertificatesExpiringIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="bars">
      <CertificateState glyph="clock" />
    </IllustrationFrame>
  );
}

export function CertificatesExpiredIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="bars">
      <CertificateState glyph="cross" />
    </IllustrationFrame>
  );
}

export function SessionsActiveIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="half">
      <Screen>
        <Line tone="indigo" w={5} d="M34 38L48 50L34 62" />
        <Line tone="slate" w={5} d="M58 64H82" />
        <Fill tone="ochre" d={ellipse(128, 34, 5)} />
      </Screen>
    </IllustrationFrame>
  );
}

/** The tray both transfers share; the arrow tells them apart. */
function Tray() {
  return (
    <>
      <Fill tone="slate" d="M18 66H40V80H120V66H142V97A3 3 0 0 1 139 100H21A3 3 0 0 1 18 97Z" />
      <Fill tone="slate-deep" d="M80 80H120V66H142V97A3 3 0 0 1 139 100H80Z" />
      <Fill tone="ochre" d={ellipse(130, 90, 2.8)} />
    </>
  );
}

export function DownloadIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      <Tray />
      <Fill tone="indigo" d={arrow(80, 8, 74, 28, 12)} />
      <Fill tone="indigo-deep" d={poly([80, 8], [92, 8], [92, 46], [108, 46], [80, 74])} />
    </IllustrationFrame>
  );
}

export function UploadIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="half">
      <Tray />
      <Fill tone="indigo" d={arrow(80, 74, 8, 28, 12)} />
      <Fill tone="indigo-deep" d={poly([80, 74], [92, 74], [92, 36], [108, 36], [80, 8])} />
    </IllustrationFrame>
  );
}

export function DurationIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="quarter">
      <Fill tone="indigo" d={ellipse(80, 54, 46)} />
      <Fill tone="indigo-deep" d={halfDisc(80, 54, 46)} />
      <Fill tone="paper" d={ellipse(80, 54, 37)} />
      <Line fine tone="slate" w={2} d={times(12).map((i) => run(polar(80, 54, 32, i * 30), polar(80, 54, i % 3 ? 29.5 : 26, i * 30))).join("")} />
      <Line tone="indigo" w={4.6} d="M80 30V54L97 64" />
      <Fill tone="ochre" d={ellipse(80, 54, 4)} />
    </IllustrationFrame>
  );
}
