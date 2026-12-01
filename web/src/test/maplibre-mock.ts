// A stand-in for maplibre-gl under Vitest: jsdom has no WebGL, so the real
// Map cannot construct. This fake records what StationMap asks of it
// (sources, layers, style swaps, camera moves, handlers) and lets tests fire
// events.

type Handler = (event?: unknown) => void;

interface FakeSource {
  spec: { type: string; data: unknown };
  data: unknown;
  setData: (data: unknown) => void;
}

export class Map {
  static instances: Map[] = [];

  options: Record<string, unknown>;
  style: unknown;
  sources = new globalThis.Map<string, FakeSource>();
  layers: { id: string; [key: string]: unknown }[] = [];
  handlers: { type: string; layer: string | null; fn: Handler }[] = [];
  paint: { layer: string; prop: string; value: unknown }[] = [];
  /** Images added with addImage, by id (cleared by setStyle, like the real map). */
  images = new globalThis.Map<string, { width: number; height: number; data: Uint8Array }>();
  removed = false;
  canvas = { style: { cursor: "" } };
  /** Every setStyle call, in order, with its options. */
  styleCalls: { style: unknown; options: unknown }[] = [];
  /** Every flyTo call's options, in order. */
  flyToCalls: Record<string, unknown>[] = [];
  zoom: number;

  constructor(options: Record<string, unknown>) {
    this.options = options;
    this.style = options.style;
    this.zoom = typeof options.zoom === "number" ? options.zoom : 0;
    Map.instances.push(this);
  }

  on(type: string, layerOrFn: string | Handler, fn?: Handler): this {
    if (typeof layerOrFn === "string") {
      this.handlers.push({ type, layer: layerOrFn, fn: fn as Handler });
    } else {
      this.handlers.push({ type, layer: null, fn: layerOrFn });
    }
    return this;
  }

  /** Test helper: fire `type` (optionally for one layer's handlers). */
  emit(type: string, event?: unknown, layer: string | null = null): void {
    for (const h of this.handlers) {
      if (h.type === type && h.layer === layer) {
        h.fn(event);
      }
    }
  }

  addControl(): this {
    return this;
  }

  addSource(id: string, spec: { type: string; data: unknown }): void {
    const source: FakeSource = {
      spec,
      data: spec.data,
      setData(data: unknown) {
        source.data = data;
      },
    };
    this.sources.set(id, source);
  }

  getSource(id: string): FakeSource | undefined {
    return this.sources.get(id);
  }

  addLayer(layer: { id: string }): void {
    this.layers.push(layer);
  }

  getLayer(id: string): { id: string } | undefined {
    return this.layers.find((l) => l.id === id);
  }

  addImage(
    id: string,
    image: { width: number; height: number; data: Uint8Array },
    _options?: unknown,
  ): void {
    if (this.images.has(id)) {
      throw new Error(`An image named "${id}" already exists.`);
    }
    this.images.set(id, image);
  }

  hasImage(id: string): boolean {
    return this.images.has(id);
  }

  removeImage(id: string): void {
    this.images.delete(id);
  }

  setPaintProperty(layer: string, prop: string, value: unknown): void {
    this.paint.push({ layer, prop, value });
  }

  setStyle(style: unknown, options?: unknown): void {
    this.styleCalls.push({ style, options });
    this.style = style;
    this.sources.clear();
    this.layers = [];
    this.images.clear();
  }

  getZoom(): number {
    return this.zoom;
  }

  flyTo(options: Record<string, unknown>): this {
    this.flyToCalls.push(options);
    if (typeof options.zoom === "number") {
      this.zoom = options.zoom;
    }
    return this;
  }

  getCanvas(): { style: { cursor: string } } {
    return this.canvas;
  }

  remove(): void {
    this.removed = true;
  }
}

export class NavigationControl {}

/** Records calls so tests can check the worker URL is set explicitly. */
export const workerUrlCalls: string[] = [];
export function setWorkerUrl(url: string): void {
  workerUrlCalls.push(url);
}
