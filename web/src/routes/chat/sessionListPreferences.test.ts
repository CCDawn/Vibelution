import { describe, expect, it } from "vitest";

import {
  DEFAULT_SESSION_LIST_PREFERENCES,
  loadSessionListPreferences,
  normalizeSessionListPreferences,
  normalizeSessionListSortBy,
  saveSessionListPreferences,
} from "./sessionListPreferences";

function memoryStorage(initial: Record<string, string> = {}) {
  const store = new Map(Object.entries(initial));
  return {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => {
      store.set(key, value);
    },
  };
}

describe("sessionListPreferences", () => {
  it("defaults to newest order with timeline grouping off", () => {
    expect(DEFAULT_SESSION_LIST_PREFERENCES).toEqual({
      sortBy: "newest",
      timelineGrouping: false,
    });
    expect(loadSessionListPreferences(memoryStorage())).toEqual(
      DEFAULT_SESSION_LIST_PREFERENCES,
    );
    expect(loadSessionListPreferences(null)).toEqual(DEFAULT_SESSION_LIST_PREFERENCES);
  });

  it("round-trips preferences through storage", () => {
    const storage = memoryStorage();
    saveSessionListPreferences({ sortBy: "oldest", timelineGrouping: true }, storage);
    expect(loadSessionListPreferences(storage)).toEqual({
      sortBy: "oldest",
      timelineGrouping: true,
    });
  });

  it("normalizes corrupt payloads to defaults", () => {
    expect(normalizeSessionListPreferences(null)).toEqual(DEFAULT_SESSION_LIST_PREFERENCES);
    expect(normalizeSessionListPreferences("junk")).toEqual(DEFAULT_SESSION_LIST_PREFERENCES);
    expect(normalizeSessionListPreferences({ sortBy: "weird", timelineGrouping: "yes" })).toEqual({
      sortBy: "newest",
      timelineGrouping: false,
    });
    expect(normalizeSessionListSortBy("createdAt")).toBe("newest");
    expect(normalizeSessionListSortBy("oldest")).toBe("oldest");
    expect(normalizeSessionListSortBy(undefined)).toBe("newest");
  });

  it("survives malformed stored JSON", () => {
    const storage = { getItem: () => "{not json", setItem: () => undefined };
    expect(loadSessionListPreferences(storage)).toEqual(DEFAULT_SESSION_LIST_PREFERENCES);
  });
});
