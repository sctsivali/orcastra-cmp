import * as React from "react";
import { ellipse, poly, rect, times } from "../flat/geometry";
import { Fill, Line } from "../flat/shapes";
import { IllustrationFrame, type IllustrationProps } from "../illustration-frame";

// Settings: the account's own cards.

/** Two lengths read against one rule. */
export function UnitsIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="stone" backdrop="bars">
      <Fill tone="indigo" d={rect(16, 20, 128, 22, 2)} />
      <Fill tone="indigo-deep" d={rect(110, 20, 34, 22, 2)} />
      <Fill tone="slate" d={rect(16, 46, 112, 16, 2)} />
      <Fill tone="slate-deep" d={rect(12, 68, 136, 32, 2)} />
      <Line tone="paper" w={2} d={times(13).map((i) => `M${20 + i * 10} 68V${i % 4 ? 77 : 84}`).join("")} />
      <Fill tone="ochre" d={poly([128, 68], [134, 60], [122, 60])} />
    </IllustrationFrame>
  );
}

/** A staff badge on its strap. */
export function ProfileIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      <Fill tone="slate" d={poly([68, 2], [92, 2], [86, 22], [74, 22])} />
      <Fill tone="slate-deep" d={rect(70, 18, 20, 12, 2)} />
      <Fill tone="indigo" d={rect(42, 26, 76, 74, 4)} />
      <Fill tone="indigo-deep" d={rect(68, 31, 24, 4, 2)} />
      <Fill tone="paper" d={rect(47, 40, 66, 55, 1)} />
      <Fill tone="slate" d={ellipse(80, 54, 8.5)} />
      <Fill tone="slate" d="M63 80V78A12 12 0 0 1 75 66H85A12 12 0 0 1 97 78V80Z" />
      <Fill tone="indigo" d={rect(58, 84, 34, 5, 1)} />
      <Fill tone="ochre" d={ellipse(101, 86.5, 3)} />
    </IllustrationFrame>
  );
}

/** The way in. */
export function SignInIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mist" backdrop="half">
      <Fill tone="slate" d={rect(72, 10, 70, 90, 2)} />
      <Fill tone="slate-deep" d={rect(79, 17, 56, 83)} />
      <Fill tone="indigo" d={poly([79, 17], [112, 26], [112, 100], [79, 100])} />
      <Fill tone="paper" d={ellipse(105, 62, 2.6)} />
      <Line tone="ochre" w={6} d="M18 60H58M44 46L58 60L44 74" />
    </IllustrationFrame>
  );
}
