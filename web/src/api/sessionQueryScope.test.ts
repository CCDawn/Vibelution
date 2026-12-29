import { describe, expect, it } from "vitest";

import { queryKeys } from "./queryKeys";

import {
  isSessionIndexQueryNarrowedByUser,
  isSessionIndexQueryStaleAfterTurn,
  shouldRefreshSessionAfterTurn,
} from "./sessionQueryScope";

describe("session index refresh scope", () => {
  it("keeps the bare and default index pages fresh after a turn commits", () => {
    expect(isSessionIndexQueryStaleAfterTurn(["sessions"])).toBe(true);
    expect(isSessionIndexQueryStaleAfterTurn(["sessions", "query", "", 50, "", "recent"])).toBe(true);
  });

  it("leaves a search the user is typing into alone", () => {
    const searchKey = ["sessions", "query", "导出脚本", 50, "", "recent"];
    expect(isSessionIndexQueryStaleAfterTurn(searchKey)).toBe(false);
    expect(isSessionIndexQueryNarrowedByUser(searchKey)).toBe(true);
  });

  it("leaves deep cursor pages alone", () => {
    const cursorKey = ["sessions", "query", "", 50, "cursor-2", "recent"];
    expect(isSessionIndexQueryStaleAfterTurn(cursorKey)).toBe(false);
    expect(isSessionIndexQueryNarrowedByUser(cursorKey)).toBe(true);
  });

  it("still refreshes the archived listing and ignores other key families", () => {
    expect(isSessionIndexQueryStaleAfterTurn(["sessions", "archived", "recent"])).toBe(true);
    expect(isSessionIndexQueryStaleAfterTurn(["session", "session-1"])).toBe(false);
    expect(isSessionIndexQueryStaleAfterTurn(["runtime", "summary"])).toBe(false);
  });

  it("treats the default page as not narrowed by the user", () => {
    expect(isSessionIndexQueryNarrowedByUser(["sessions", "query", "", 50, "", "recent"])).toBe(false);
    expect(isSessionIndexQueryNarrowedByUser(["sessions"])).toBe(false);
  });
});

describe("terminal session refresh", () => {
  it("keeps per-agent indexes and turn data but skips startup and editor configuration", () => {
    const refresh = (key: readonly unknown[]) => shouldRefreshSessionAfterTurn(key, "a", false);
    expect(refresh(["sessions", "agent", "agent-a"])).toBe(true);
    expect(refresh(queryKeys.sessionQuery())).toBe(true);
    expect(refresh(queryKeys.sessionToolApprovals("a"))).toBe(true);
    expect(refresh(queryKeys.sessionMessageCuration("a"))).toBe(true);
    expect(refresh(queryKeys.sessionSecondary("a"))).toBe(true);
    expect(refresh(["sessions", "active-bootstrap"])).toBe(false);
    expect(refresh(["sessions", "search", "keyword"])).toBe(false);
    expect(refresh(queryKeys.sessionLlmOptions("a"))).toBe(false);
    expect(refresh(queryKeys.sessionBudgetParameters("a"))).toBe(false);
    expect(refresh(queryKeys.session("b"))).toBe(false);
    expect(refresh(queryKeys.sessionSecondary("b"))).toBe(false);
  });

  it("reads back an early terminal delta and lets settlement own the later readback", () => {
    expect(shouldRefreshSessionAfterTurn(queryKeys.session("a"), "a", false)).toBe(true);
    expect(shouldRefreshSessionAfterTurn(queryKeys.session("a"), "a", true)).toBe(false);
    expect(shouldRefreshSessionAfterTurn(queryKeys.sessionQuery(), "a", true)).toBe(true);
  });
});
