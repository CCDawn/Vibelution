import { describe, expect, it } from "vitest";

import { isWorkbenchDomainEnabled, isWorkbenchModeEnabled, resolveWorkbenchHomePath } from "./workbenchContract";

describe("workbenchContract", () => {
  it("falls back to chat as the default home path before config loads", () => {
    expect(resolveWorkbenchHomePath()).toBe("/chat");
  });

  it.each(["/self-evolution", "/supervised-evolution", "/evolution", "/chat"])(
    "keeps %s defaults on an available shell route", defaultRoute => {
      expect(resolveWorkbenchHomePath({ defaultRoute })).toBe("/chat");
      expect(resolveWorkbenchHomePath({ defaultRoute, modeAvailability: {
        chat: false, self_evolution: true, supervised_evolution: true,
      } })).toBe("/config");
      expect(resolveWorkbenchHomePath({ defaultRoute, domainAvailability: {
        chat: false, evolution: true, config: true,
      } })).toBe("/config");
    },
  );

  it("treats missing availability as enabled but respects explicit disable flags", () => {
    expect(isWorkbenchDomainEnabled(undefined, "chat")).toBe(true);
    expect(
      isWorkbenchDomainEnabled(
        {
          domainAvailability: {
            chat: false,
            evolution: true,
            config: true,
          },
        },
        "chat",
      ),
    ).toBe(false);
    expect(
      isWorkbenchDomainEnabled(
        {
          domainAvailability: {
            chat: true,
            evolution: false,
            config: true,
          },
        },
        "evolution",
      ),
    ).toBe(false);
  });

  it("requires both the mode flag and evolution domain flag for evolution routes", () => {
    expect(
      isWorkbenchModeEnabled(
        {
          modeAvailability: {
            chat: true,
            self_evolution: true,
            supervised_evolution: false,
          },
          domainAvailability: {
            chat: true,
            evolution: true,
            config: true,
          },
        },
        "supervised_evolution",
      ),
    ).toBe(false);

    expect(
      isWorkbenchModeEnabled(
        {
          modeAvailability: {
            chat: true,
            self_evolution: true,
            supervised_evolution: true,
          },
          domainAvailability: {
            chat: true,
            evolution: false,
            config: true,
          },
        },
        "self_evolution",
      ),
    ).toBe(false);
  });
});
