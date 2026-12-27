import { readFileSync, statSync } from "node:fs";
import { dirname, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const chatDir = dirname(fileURLToPath(import.meta.url));
const sourceRoot = resolve(chatDir, "../..");
const routeEntry = resolve(chatDir, "../ChatCodingRoute.tsx");
const moduleSuffixes = ["", ".ts", ".tsx", ".js", ".jsx", "/index.ts", "/index.tsx"];
const staticImportPattern = /(?:^|\n)\s*(?:import|export)\s+(?!type\b)[\s\S]*?\s+from\s+["'](\.[^"']+)["']/g;

function resolveModule(fromFile: string, specifier: string): string | null {
  const candidateBase = resolve(dirname(fromFile), specifier);
  for (const suffix of moduleSuffixes) {
    const candidate = candidateBase + suffix;
    try {
      if (statSync(candidate).isFile()) return candidate;
    } catch {
      // Try the next extension or directory index.
    }
  }
  return null;
}

function staticImportEdges(file: string): string[] {
  const source = readFileSync(file, "utf8");
  const edges: string[] = [];
  for (const match of source.matchAll(staticImportPattern)) {
    const resolved = resolveModule(file, match[1]);
    if (resolved) edges.push(resolved);
  }
  return edges;
}

function isBlockingDictionary(file: string): boolean {
  const path = relative(sourceRoot, file).replaceAll("\\", "/");
  return path === "i18n/dictionary.ts" || path.startsWith("i18n/domains/dictionary");
}

describe("Chat route dictionary import boundary", () => {
  it("keeps dictionary packs out of static imports so the loading gate can mount", () => {
    const queue = [routeEntry];
    const visited = new Set<string>([routeEntry]);
    const blockingPaths: string[] = [];
    while (queue.length > 0) {
      const file = queue.shift()!;
      for (const dependency of staticImportEdges(file)) {
        if (isBlockingDictionary(dependency)) {
          blockingPaths.push(`${relative(sourceRoot, file)} -> ${relative(sourceRoot, dependency)}`);
          continue;
        }
        if (!visited.has(dependency)) {
          visited.add(dependency);
          queue.push(dependency);
        }
      }
    }
    expect(blockingPaths).toEqual([]);
  });
});
