import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

describe("memory route knowledge graph stylesheet coverage", () => {
  it("scans the nested workbench and its responsive and spatial utilities", () => {
    const css = readFileSync(resolve(import.meta.dirname, "memory.tailwind.css"), "utf8");
    for (const source of [
      "../../routes/memory/PlatformKnowledgeGraphWorkbench.tsx",
      "../../routes/memory/PlatformKnowledgeGraphWorkbench.styles.ts",
    ]) {
      expect(css).toContain(`@source "${source}";`);
    }
  });

  it("owns the memory VUI component subtrees so the shell entry can exclude them", () => {
    const memoryCss = readFileSync(resolve(import.meta.dirname, "memory.tailwind.css"), "utf8");
    const shellCss = readFileSync(resolve(import.meta.dirname, "../tailwind.css"), "utf8");
    for (const source of [
      "../../components/vui/renderers/shadcn/memory/**/*.tsx",
      "../../components/vui/renderers/shadcn/memory/**/*.ts",
      "../../components/vui/product/memory/**/*.tsx",
      "../../components/vui/product/memory/**/*.ts",
    ]) {
      expect(memoryCss).toContain(`@source "${source}";`);
    }
    for (const shellExclusion of [
      '@source not "../components/vui/renderers/shadcn/memory/**/*.{ts,tsx}";',
      '@source not "../components/vui/product/memory/**/*.{ts,tsx}";',
    ]) {
      expect(shellCss).toContain(shellExclusion);
    }
  });
});
