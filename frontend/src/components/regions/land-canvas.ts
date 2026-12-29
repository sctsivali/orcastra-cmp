import L from "leaflet";

interface CanvasInternals extends L.Canvas {
  _ctx?: CanvasRenderingContext2D;
  _redraw: () => void;
}

const drawNow = (L.Canvas.prototype as unknown as CanvasInternals)._redraw;

// Leaflet 1.9.4 drops its handle to a queued frame when it redraws at once (a restyle, then a move),
// so removing the map cancels only the newer frame. The older one then draws on a canvas that is
// gone and throws in the console.
const LandCanvas = L.Canvas.extend({
  _redraw(this: CanvasInternals) {
    if (this._ctx) drawNow.call(this);
  },
}) as unknown as new (options?: L.RendererOptions) => L.Canvas;

/** Canvas renderer that ignores a frame left over from a map that was removed. */
export function landCanvas(options?: L.RendererOptions): L.Canvas {
  return new LandCanvas(options);
}
