import "@testing-library/jest-dom";
import { vi } from "vitest";

// jsdom has no WebGL; every test gets the recording fake instead.
vi.mock("maplibre-gl", () => import("./test/maplibre-mock"));
