"use client";

import * as React from "react";
import { useMap } from "react-leaflet";

/** The two delayed steps Leaflet 1.9 leaves running when a map is removed. Not in its public types. */
interface LateSteps {
  _animatingZoom?: boolean;
  scrollWheelZoom?: { _timer?: number };
}

/**
 * Drops what a zoom still has to finish when the operator leaves the page.
 *
 * Leaflet ends a zoom 250 ms after it starts and debounces the wheel, and `remove()` cancels
 * neither: the late step then reads the position of a pane that is gone and throws.
 */
export function MapTeardown() {
  const map = useMap();

  React.useEffect(() => {
    // `unload` fires inside remove(), whichever of the two React unmounts first.
    const drop = () => {
      const late = map as unknown as LateSteps;
      late._animatingZoom = false;
      window.clearTimeout(late.scrollWheelZoom?._timer);
    };
    map.on("unload", drop);
  }, [map]);

  return null;
}
