import React from "react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { Search } from "lucide-react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import {
  VButton,
  VChip,
  VContextualHint,
  VHoverCard,
  VIconButton,
  VNativeButton,
  VPanel,
  VRouteLinkButton,
  VSkeleton,
  VSurface,
  VToolbar,
  VTooltip,
} from "./index";
import { VuiProvider } from "./VuiProvider";

function minHitTargetPx(className: string, axis: "w" | "h", narrow = false): number {
  let max = 0;
  for (const raw of className.split(/\s+/).filter(Boolean)) {
    if (raw.startsWith("max-[720px]:") !== narrow) continue;
    const token = raw.replace(/^max-\[720px\]:/, "").replace(/^!/, "");
    const match = token.match(/^(size|min-(w|h)|(w|h))-(.+)$/);
    if (!match) continue;
    if (match[1] !== "size" && match[2] !== axis && match[3] !== axis) continue;
    const value = match[4];
    let px = 0;
    if (/^\d+(?:\.\d+)?$/.test(value)) {
      px = Number(value) * 4;
    } else {
      const arbitrary = value.match(/^\[(\d+(?:\.\d+)?)(px|rem)\]$/);
      if (arbitrary) px = arbitrary[2] === "rem" ? Number(arbitrary[1]) * 16 : Number(arbitrary[1]);
    }
    max = Math.max(max, px);
  }
  return max;
}

describe("VUI foundation primitives", () => {
  it("keeps VUI button hover behavior owned by shared semantic slots", () => {
    const sharedSlotsSource = readFileSync(
      resolve(import.meta.dirname, "renderers/shared/buttonSlots.ts"),
      "utf8",
    );
    const buttonSource = readFileSync(
      resolve(import.meta.dirname, "primitives/VButton.tsx"),
      "utf8",
    );

    expect(sharedSlotsSource).toContain("vuiButtonHoverClass");
    expect(sharedSlotsSource).toContain("hover:border-[color-mix(in_srgb,var(--vui-control-border)");
    expect(sharedSlotsSource).toContain("hover:bg-[var(--vui-control-hover-bg)]");
    expect(sharedSlotsSource).not.toContain("linear-gradient");
    expect(sharedSlotsSource).toContain("hover:text-[var(--fg-primary)]");
    // The approved native desktop baseline gives the primary CTA a blue face.
    expect(sharedSlotsSource).toContain("vuiButtonPrimaryClass");
    expect(sharedSlotsSource).toContain("bg-[var(--vui-primary-face)]");
    expect(sharedSlotsSource).toContain("text-white");
    expect(sharedSlotsSource).toContain("focus-visible:ring-2");
    expect(sharedSlotsSource).not.toContain("hover:border-[var(--border-strong)]");
    expect(sharedSlotsSource).not.toContain("hover:bg-[var(--vui-control-muted-hover)]");
    expect(buttonSource).toContain('from "../renderers/shadcn/ShadcnButton"');
    expect(buttonSource).toContain("ShadcnButton");
  });

  it("renders the native primary CTA and skeleton pulse tokens", () => {
    const markup = renderToStaticMarkup(
      <VuiProvider>
        <VButton variant="primary">Save</VButton>
      </VuiProvider>,
    );
    expect(markup).toContain('data-variant="primary"');
    expect(markup).toContain("bg-[var(--vui-primary-face)]");

    const skeleton = renderToStaticMarkup(<VSkeleton shape="line" className="w-24" />);
    expect(skeleton).toContain('data-vui="skeleton"');
    expect(skeleton).toContain("animate-pulse");
  });

  it("shows pending spinner and aria-busy on VButton", () => {
    const markup = renderToStaticMarkup(
      <VuiProvider>
        <VButton variant="primary" isPending>
          Saving
        </VButton>
      </VuiProvider>,
    );
    expect(markup).toContain('data-pending="true"');
    expect(markup).toContain('aria-busy="true"');
    expect(markup).toContain('data-slot="vui-button-pending"');
    expect(markup).toContain("animate-spin");
    expect(markup).toContain("disabled");
  });

  it("scans Tailwind classes from the TSX surfaces replacing CSS modules", () => {
    const tailwindEntry = readFileSync(
      resolve(import.meta.dirname, "../../design/tailwind.css"),
      "utf8",
    );

    expect(tailwindEntry).toContain('@source "../app/**/*.{ts,tsx}";');
    expect(tailwindEntry).toContain('@source "../agent-thread/**/*.{ts,tsx}";');
    expect(tailwindEntry).toContain('@source "../components/**/*.{ts,tsx}";');
    // Heavy non-chat routes load utilities via design/route-css/*.tailwind.css.
    expect(tailwindEntry).not.toContain('@source "../routes/**/*.{ts,tsx}";');
    expect(tailwindEntry).toContain('@source "../routes/ChatCodingRoute.tsx";');
    expect(tailwindEntry).toContain('@source "../routes/chat/ChatCodingRouteWorkbench.tsx";');
    expect(tailwindEntry).toContain('@source "../routes/chat/**/*.{ts,tsx}";');
    const scannedSources = Array.from(
      tailwindEntry.matchAll(/^\s*@source\s+"([^"]+)";/gm),
      (match) => match[1],
    );
    expect(scannedSources.length).toBeGreaterThan(0);
    expect(scannedSources.join("\n")).not.toContain(".test");
    // Finance loads through design/route-css/finance.tailwind.css together
    // with its lazy route chunk: the shell must not scan the finance tree via
    // globs. The single explicit exception is the advisor note, which chat
    // renders directly in the ordinary change rail (chat-primary surface).
    expect(scannedSources.join("\n")).not.toContain("routes/finance/**");
    expect(tailwindEntry).toContain('@source "../routes/finance/FinancialAssistantChatNote.tsx";');
  });

  it("wraps children in the VUI/shadcn provider boundary", () => {
    const markup = renderToStaticMarkup(
      <VuiProvider>
        <main data-test-id="inside-vui">content</main>
      </VuiProvider>,
    );

    expect(markup).toContain('data-vui-provider="shadcn"');
    expect(markup).toContain('data-test-id="inside-vui"');
  });

  it("renders compact VUI controls with stable data attributes", () => {
    const markup = renderToStaticMarkup(
      <VuiProvider>
        <VToolbar ariaLabel="Agent actions">
          <VButton variant="secondary" icon={<Search size={14} />}>
            Search
          </VButton>
          <VIconButton label="Refresh" icon={<Search size={14} />} />
          <VChip tone="accent">mimo-v2.5</VChip>
        </VToolbar>
      </VuiProvider>,
    );
    const chipMarkup = renderToStaticMarkup(<VChip tone="accent">mimo-v2.5</VChip>);

    expect(markup).toContain('data-vui="button"');
    expect(markup).toContain('data-vui="icon-button"');
    expect(markup).toContain('data-vui="chip"');
    expect(markup).toContain('aria-label="Refresh"');
    expect(markup).toContain("mimo-v2.5");
    expect(chipMarkup).toContain("rounded-[var(--radius-control)]");
    expect(chipMarkup).not.toContain("rounded-full");
    expect(chipMarkup).not.toContain("var(--accent-cool)");
  });

  it("renders semantic and legacy surface tones through one opaque card contract", () => {
    const markup = renderToStaticMarkup(
      <>
        <VSurface tone="card" elevation="panel" ariaLabel="Status card">Status</VSurface>
        <VSurface tone="panel" ariaLabel="Legacy panel">Legacy</VSurface>
      </>,
    );

    expect(markup).toContain('data-tone="card"');
    expect(markup).toContain('data-tone="panel"');
    expect(markup).toContain('data-elevation="panel"');
    expect(markup).toContain("bg-vui-surface-card");
    expect(markup).not.toContain("bg-vui-surface-panel/82");
    expect(markup).toContain("shadow-[var(--vui-elevation-panel)]");
    expect(markup).toContain("rounded-[var(--vui-radius-panel-soft)]");
  });

  it("gives every icon button a tooltip trigger with an accessible name", () => {
    const markup = renderToStaticMarkup(
      <VuiProvider>
        <VIconButton label="Refresh" tooltip="Refresh frontend data" icon={<Search size={14} />} />
      </VuiProvider>,
    );

    expect(markup).toContain('data-slot="tooltip-trigger"');
    expect(markup).toContain('aria-label="Refresh"');
    expect(markup).toContain('data-vui="icon-button"');
    expect(markup.match(/<button\b/g)).toHaveLength(1);
    // Native buttons are keyboard-focusable without an explicit tabindex.
    expect(markup).toMatch(/<button(?=[^>]*data-slot="tooltip-trigger")[^>]*>/);
    expect(markup).not.toMatch(/<div[^>]*role="button"[^>]*>[\s\S]*<button/);
  });

  it("keeps a disabled action reason focusable without creating a second button", () => {
    const markup = renderToStaticMarkup(
      <VuiProvider>
        <VIconButton
          label="Refresh"
          tooltip="Refresh frontend data"
          disabledReason="A refresh is already running"
          icon={<Search size={14} />}
          isDisabled
        />
      </VuiProvider>,
    );

    expect(markup.match(/<button\b/g)).toHaveLength(1);
    expect(markup).toContain('disabled=""');
    expect(markup.match(/tabindex="0"/g)).toHaveLength(1);
    expect(markup).toContain('data-vui="disabled-tooltip-trigger"');
    expect(markup).toContain('role="note"');
    expect(markup).toContain('aria-label="Refresh：A refresh is already running"');
  });

  it("keeps disabled full-width actions full width without a duplicate native title", () => {
    const markup = renderToStaticMarkup(
      <VButton
        className="w-full"
        isDisabled
        title="Native help"
        tooltip="Action help"
        disabledReason="Complete the required fields first"
      >
        Save
      </VButton>,
    );

    expect(markup).toContain('data-vui="disabled-tooltip-trigger"');
    expect(markup).toContain("w-full");
    expect(markup).not.toContain('title="Native help"');
  });

  it("attaches contextual help directly to regular buttons without a wrapper button", () => {
    const markup = renderToStaticMarkup(
      <VuiProvider>
        <VButton tooltip="Runs a fresh provider discovery">Discover</VButton>
      </VuiProvider>,
    );

    expect(markup.match(/<button\b/g)).toHaveLength(1);
    expect(markup).toMatch(/<button(?=[^>]*data-slot="tooltip-trigger")[^>]*>/);
    expect(markup).not.toMatch(/<div[^>]*role="button"[^>]*>[\s\S]*<button/);
  });

  it("renders VButton content in explicit compact inline slots", () => {
    const markup = renderToStaticMarkup(
      <VButton
        icon={<Search size={14} />}
        trailingIcon={<span data-test-id="trailing">+</span>}
        title="Search docs"
      >
        Search
      </VButton>,
    );

    expect(markup).toContain('data-slot="vui-button-content"');
    expect(markup).toContain('data-slot="vui-button-icon"');
    expect(markup).toContain('data-slot="vui-button-label"');
    expect(markup).toContain('data-slot="vui-button-trailing-icon"');
    expect(markup).not.toContain('data-slot="tooltip-trigger"');
    expect(markup).toContain('title="Search docs"');
    expect(markup).toContain(
      'class="inline-flex min-w-0 max-w-full items-center justify-center gap-1.5"',
    );
    expect(markup).toContain(
      'data-slot="vui-button-label" class="min-w-0 truncate whitespace-nowrap"',
    );
  });

  it("renders plain VButton card content without compact label wrappers", () => {
    const markup = renderToStaticMarkup(
      <VButton contentLayout="plain" className="grid">
        <div data-test-id="plain-card-child">Card body</div>
      </VButton>,
    );

    expect(markup).not.toContain('data-slot="vui-button-content"');
    expect(markup).not.toContain('data-slot="vui-button-label"');
    expect(markup).not.toContain("whitespace-nowrap");
    expect(markup).toContain("!h-auto");
    expect(markup).toContain('data-test-id="plain-card-child"');
  });

  it("keeps a single row when wrap is disabled", () => {
    const markup = renderToStaticMarkup(
      <VToolbar ariaLabel="Chrome" wrap={false}>Keep</VToolbar>,
    );
    expect(markup).toContain("flex-nowrap");
    expect(markup).not.toContain("flex-wrap ");
  });

  it("keeps button geometry content-sized unless a caller opts into full width", () => {
    const compactMarkup = renderToStaticMarkup(
      <VToolbar ariaLabel="Button fit">
        <VButton icon={<Search size={14} />}>
          Search
        </VButton>
        <VIconButton label="Refresh" icon={<Search size={14} />} />
      </VToolbar>,
    );
    const fullWidthMarkup = renderToStaticMarkup(<VButton className="w-full">Expand row</VButton>);

    expect(compactMarkup).toContain("w-fit");
    expect(compactMarkup).toContain("justify-self-start");
    expect(compactMarkup).toContain("shrink-0");
    expect(compactMarkup).toContain("aspect-square");
    expect(compactMarkup).toContain("min-w-[var(--vui-control-height-sm)]");
    expect(fullWidthMarkup).not.toContain("w-fit");
    expect(fullWidthMarkup).toContain("w-full");
  });

  it("keeps native-only controls behind a VUI marker", () => {
    const markup = renderToStaticMarkup(
      <VNativeButton className="compact-native">Open</VNativeButton>,
    );

    expect(markup).toContain('data-vui="native-button"');
    expect(markup).toContain('type="button"');
    expect(markup).toContain("compact-native");
  });

  it("keeps native VUI buttons content-sized by default", () => {
    const markup = renderToStaticMarkup(<VNativeButton>Open</VNativeButton>);

    expect(markup).toContain("inline-flex");
    expect(markup).toContain("justify-self-start");
    expect(markup).toContain("whitespace-nowrap");
  });

  it("renders router navigation actions through the shared VUI button contract", () => {
    const markup = renderToStaticMarkup(
      <MemoryRouter>
        <VRouteLinkButton
          to="/teams?team=research-team"
          variant="primary"
          icon={<Search size={14} />}
          trailingIcon={<span data-test-id="trailing">+</span>}
        >
          Open team
        </VRouteLinkButton>
      </MemoryRouter>,
    );

    expect(markup).toContain('data-vui="route-link-button"');
    expect(markup).toContain('data-renderer="shadcn"');
    expect(markup).toContain('data-chrome="button"');
    expect(markup).toContain('data-variant="primary"');
    expect(markup).toContain('href="/teams?team=research-team"');
    expect(markup).toContain('data-slot="vui-button-icon"');
    expect(markup).toContain('data-slot="vui-button-label"');
    expect(markup).toContain('data-slot="vui-button-trailing-icon"');
    expect(markup).toContain("focus-visible:shadow-[var(--vui-shadow-focus)]");
    expect(markup).not.toContain("<button");

    const shellNav = renderToStaticMarkup(
      <MemoryRouter>
        <VRouteLinkButton chrome="shell-nav" to="/chat" className="navLink">
          Chat
        </VRouteLinkButton>
      </MemoryRouter>,
    );
    expect(shellNav).toContain('data-chrome="shell-nav"');
    expect(shellNav).not.toContain('data-variant=');
    expect(shellNav).not.toContain('data-density=');
    expect(shellNav).toContain("navLink");
    expect(shellNav).toContain("Chat");
  });

  it("renders panels as background-integrated native surfaces", () => {
    const markup = renderToStaticMarkup(
      <VPanel ariaLabel="Agent summary">
        <strong>11</strong>
      </VPanel>,
    );

    expect(markup).toContain('data-vui="panel"');
    expect(markup).toContain('aria-label="Agent summary"');
    expect(markup).toContain("<strong>11</strong>");
    expect(markup).not.toContain("backdrop-blur-[1px]");
  });

  it("renders tooltip trigger through the supported Radix/shadcn wrapper structure", () => {
    const markup = renderToStaticMarkup(
      <VTooltip content="Agent health tip" isOpen>
        <button type="button">Hover</button>
      </VTooltip>,
    );

    expect(markup).toContain('data-slot="tooltip-trigger"');
    expect(markup).toMatch(/<button(?=[^>]*data-slot="tooltip-trigger")[^>]*>Hover<\/button>/);
    expect(markup).toContain('data-renderer="radix"');
  });

  it("renders polished bounded tooltip content and a reusable contextual hint trigger", () => {
    const tooltipMarkup = renderToStaticMarkup(
      <VTooltip content="Long contextual explanation" width="wide" tone="warning" isOpen>
        <button type="button">Hover</button>
      </VTooltip>,
    );
    const hintMarkup = renderToStaticMarkup(
      <VContextualHint label="Card details" content="Why this card exists" />,
    );
    const tooltipSource = readFileSync(
      resolve(import.meta.dirname, "primitives/VTooltip.tsx"),
      "utf8",
    );
    const rendererSource = readFileSync(
      resolve(import.meta.dirname, "renderers/shadcn/ShadcnTooltip.tsx"),
      "utf8",
    );

    expect(tooltipMarkup).toContain('data-slot="tooltip-trigger"');
    expect(tooltipSource).toContain('from "../renderers/shadcn/ShadcnTooltip"');
    expect(rendererSource).toContain('data-vui="tooltip-content"');
    expect(rendererSource).toContain("max-w-[min(26rem,calc(100vw-1.5rem))]");
    expect(rendererSource).toContain("shadow-[var(--vui-elevation-overlay)]");
    expect(rendererSource).toContain("backdrop-blur-xl");
    expect(rendererSource).toContain("@radix-ui/react-tooltip");
    expect(hintMarkup).toContain('data-vui="contextual-hint"');
    expect(hintMarkup).toContain('aria-label="Card details"');
    expect(hintMarkup).toContain("!rounded");
    expect(hintMarkup).toContain("border-0");
    expect(hintMarkup).toContain('stroke-width="1.4"');
    const hintButton = hintMarkup.match(/<button\b[^>]*data-vui="contextual-hint"[^>]*>/)?.[0] ?? "";
    const hintClassName = hintButton.match(/class="([^"]*)"/)?.[1] ?? "";
    // Keep the 13px glyph while giving the button a real 32px hit box (44px on narrow/touch).
    expect(hintMarkup).toContain('width="13"');
    expect(hintMarkup).not.toContain("size-[18px]");
    expect(minHitTargetPx(hintClassName, "w")).toBeGreaterThanOrEqual(32);
    expect(minHitTargetPx(hintClassName, "h")).toBeGreaterThanOrEqual(32);
    expect(minHitTargetPx(hintClassName, "w", true)).toBeGreaterThanOrEqual(44);
    expect(minHitTargetPx(hintClassName, "h", true)).toBeGreaterThanOrEqual(44);
    // Preserve the layout footprint with approved spacing tokens, not arbitrary values.
    expect(hintClassName.split(/\s+/)).toEqual(expect.arrayContaining(["-m-1.5", "max-[720px]:-m-3"]));
    expect(hintClassName).not.toMatch(/\bm-\[[0-9.]+(?:px|rem)\]/);
  });

  it("renders hover card trigger through the supported Radix/shadcn wrapper structure", () => {
    const markup = renderToStaticMarkup(
      <VHoverCard content={<p>Turn preview</p>} open>
        <button type="button">Hover</button>
      </VHoverCard>,
    );

    expect(markup).toContain('data-slot="hover-card-trigger"');
    expect(markup).toMatch(/<button(?=[^>]*data-slot="hover-card-trigger")[^>]*>Hover<\/button>/);
    expect(markup).toContain('data-renderer="radix"');
  });

  it("keeps idle hover card overlays unmounted until hover intent", () => {
    const markup = renderToStaticMarkup(
      <VHoverCard content="Should not mount before intent">
        <button type="button">Hover</button>
      </VHoverCard>,
    );

    expect(markup).toContain('data-slot="hover-card-trigger"');
    expect(markup).not.toContain("Should not mount before intent");
    expect(markup).not.toContain('data-vui="hover-card-content"');
  });

  it("renders hover card content through the bounded shadcn renderer", () => {
    const rendererSource = readFileSync(
      resolve(import.meta.dirname, "renderers/shadcn/ShadcnHoverCard.tsx"),
      "utf8",
    );
    const primitiveSource = readFileSync(
      resolve(import.meta.dirname, "primitives/VHoverCard.tsx"),
      "utf8",
    );

    expect(rendererSource).toContain("@radix-ui/react-hover-card");
    expect(rendererSource).toContain('data-vui="hover-card-content"');
    expect(rendererSource).toContain("max-w-80");
    expect(rendererSource).toContain("max-w-[min(26rem,calc(100vw-1.5rem))]");
    expect(rendererSource).toContain("shadow-[var(--vui-elevation-overlay)]");
    // Dense-list safety: same intent-mount discipline as ShadcnTooltip.
    expect(rendererSource).toContain("setOverlayMounted(true)");
    expect(primitiveSource).toContain("ShadcnHoverCard");
  });
});
