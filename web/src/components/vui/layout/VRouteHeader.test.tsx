import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { VRouteHeader } from "./VRouteHeader";

function classTokens(className: string): string[] {
  return className.split(/\s+/).filter(Boolean);
}

function headerStyles(markup: string): { header: string; actions: string } {
  const headerMatch = markup.match(/<header\b[^>]*class="([^"]*)"/);
  const actionMatch = markup.match(/<div class="([^"]*relative z-\[1\][^"]*)"/);
  expect(headerMatch).not.toBeNull();
  expect(actionMatch).not.toBeNull();
  return {
    header: classTokens(headerMatch![1]),
    actions: classTokens(actionMatch![1]),
  };
}

describe("VRouteHeader layout contract", () => {
  it("stacks the intro and a full-width wrapping action row on narrow screens", () => {
    const markup = renderToStaticMarkup(
      <VRouteHeader
        eyebrow="Ops"
        title="Logs"
        meta="Read-only preview"
        actions={<button type="button">Refresh</button>}
      />,
    );
    const { header, actions } = headerStyles(markup);

    expect(markup).toContain('data-vui="route-header"');
    expect(markup).toContain("<h1");
    expect(markup).toContain("Logs");
    // Desktop keeps the 1fr/auto grid track.
    expect(header).toContain("grid-cols-[minmax(0,1fr)_auto]");
    expect(header).toContain("items-center");
    // Narrow layouts become one column with a wrapping, full-width action row.
    expect(header).toContain("max-[720px]:grid-cols-1");
    expect(header).toContain("max-[720px]:items-start");
    expect(actions).toContain("flex-wrap");
    expect(actions).toContain("justify-self-end");
    expect(actions).toContain("max-[720px]:w-full");
    expect(actions).toContain("max-[720px]:justify-start");
    expect(markup).toContain("<button type=\"button\">Refresh</button>");
  });

  it("keeps hideIntro shrink-wrapped without a narrow grid track", () => {
    const markup = renderToStaticMarkup(
      <VRouteHeader
        hideIntro
        title="Hidden intro"
        actions={<button type="button">Workflow</button>}
      />,
    );
    const { header, actions } = headerStyles(markup);

    expect(markup).toContain('data-hide-intro="true"');
    expect(markup).not.toContain("Hidden intro");
    expect(markup).not.toContain("<h1");
    expect(header).toContain("w-fit");
    expect(header).toContain("justify-self-end");
    expect(header).not.toContain("grid-cols-1");
    expect(header).not.toContain("max-[720px]:grid-cols-1");
    expect(actions).toContain("w-fit");
    expect(actions).not.toContain("max-[720px]:w-full");
    expect(markup).toContain("Workflow");
  });
});
