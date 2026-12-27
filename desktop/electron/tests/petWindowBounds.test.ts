import { describe, expect, it } from "vitest";

import * as petWindowBounds from "../src/windows/petWindowBounds.js";
import {
  clampPetWindowBounds,
  defaultPetWindowBounds,
  PET_WINDOW_HEIGHT,
  PET_WINDOW_WIDTH,
} from "../src/windows/petWindowBounds.js";

describe("desktop pet window bounds", () => {
  it("places a new pet near the bottom-right of the active work area", () => {
    expect(defaultPetWindowBounds({ x: 0, y: 0, width: 1920, height: 1040 })).toEqual({
      x: 1602,
      y: 692,
      width: PET_WINDOW_WIDTH,
      height: PET_WINDOW_HEIGHT,
    });
  });

  it("keeps only the fixed float size and no expanded preset", () => {
    expect("desktopPetWindowExpandedBounds" in petWindowBounds).toBe(false);
    expect("PET_WINDOW_EXPANDED_WIDTH" in petWindowBounds).toBe(false);
    expect("PET_WINDOW_EXPANDED_HEIGHT" in petWindowBounds).toBe(false);
  });

  it("shrinks and clamps the fixed float to small work areas", () => {
    const area = { x: 20, y: 30, width: 400, height: 300 };
    expect(defaultPetWindowBounds(area)).toEqual({ x: 102, y: 30, width: 300, height: 300 });
    expect(clampPetWindowBounds({ x: 900, y: 900 }, area))
      .toEqual({ x: 120, y: 30, width: 300, height: 300 });
    expect(clampPetWindowBounds({ x: 900, y: 900 }, { x: 20, y: 30, width: 250, height: 200 }))
      .toEqual({ x: 20, y: 30, width: 250, height: 200 });
  });

  it("clamps persisted coordinates back onto the selected display", () => {
    expect(clampPetWindowBounds({ x: 9999, y: -9999 }, { x: -1280, y: 0, width: 1280, height: 1024 }))
      .toEqual({ x: -300, y: 0, width: PET_WINDOW_WIDTH, height: PET_WINDOW_HEIGHT });
  });
});
