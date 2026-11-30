import "@testing-library/jest-dom";
import { vi } from "vitest";

// jsdom has no WebGL; every test gets the recording fake instead.
vi.mock("maplibre-gl", () => import("./test/maplibre-mock"));

// Node 25+ has its own global localStorage/sessionStorage, which shadow
// jsdom's and have no methods unless node runs with --localstorage-file.
// Tests use jsdom's.
declare const jsdom: { window: Window } | undefined;
if (typeof jsdom !== "undefined") {
  Object.defineProperty(globalThis, "localStorage", {
    value: jsdom.window.localStorage,
    configurable: true,
  });
  Object.defineProperty(globalThis, "sessionStorage", {
    value: jsdom.window.sessionStorage,
    configurable: true,
  });
}
