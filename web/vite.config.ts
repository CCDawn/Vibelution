import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const webRoot = fileURLToPath(new URL(".", import.meta.url));
const radixComposeRefsEntry = resolve(webRoot, "src/vendor/radixComposeRefs.ts");
/** SSR tests use a sync re-export so renderToStaticMarkup sees full markdown sanitization. */
const lazyConversationMarkdownEntry = resolve(
  webRoot,
  "src/components/conversation/LazyConversationMarkdownRenderer.tsx",
);
const lazyConversationMarkdownSyncShim = resolve(
  webRoot,
  "src/components/conversation/LazyConversationMarkdownRenderer.sync.tsx",
);

/** Vitest-only: relative imports of the lazy markdown shell resolve to the sync renderer. */
function lazyMarkdownTestShimPlugin() {
  return {
    name: "vibelution-lazy-markdown-test-shim",
    enforce: "pre" as const,
    resolveId(source: string, importer: string | undefined) {
      if (!process.env.VITEST) {
        return null;
      }
      if (
        source === "./LazyConversationMarkdownRenderer" ||
        source === "./LazyConversationMarkdownRenderer.tsx" ||
        source.endsWith("/LazyConversationMarkdownRenderer") ||
        source.endsWith("/LazyConversationMarkdownRenderer.tsx") ||
        source.replace(/\\/g, "/").endsWith("/LazyConversationMarkdownRenderer") ||
        source.replace(/\\/g, "/").endsWith("/LazyConversationMarkdownRenderer.tsx")
      ) {
        // Only rewrite when the importer lives next to the conversation markdown modules.
        if (
          importer &&
          !importer.includes("LazyConversationMarkdownRenderer.sync") &&
          importer.replace(/\\/g, "/").includes("/components/conversation/")
        ) {
          return lazyConversationMarkdownSyncShim;
        }
      }
      if (source === lazyConversationMarkdownEntry) {
        return lazyConversationMarkdownSyncShim;
      }
      return null;
    },
  };
}

const buildStamp = new Date().toISOString().replace(/\D/g, "").slice(0, 14);
const DEFAULT_BACKEND_PORT = 8000;
const DEFAULT_FRONTEND_PORT = 5173;

function coercePort(value: string | number | undefined, fallback: number): number {
  const parsed = Number(String(value ?? "").trim());
  if (!isFinite(parsed) || parsed % 1 !== 0 || parsed <= 0 || parsed >= 65536) {
    return fallback;
  }
  return parsed;
}

function configPathCandidates(): string[] {
  const explicitPath = String(process.env.VIBELUTION_CONFIG_PATH ?? "").trim();
  if (explicitPath) {
    return [resolve(explicitPath)];
  }

  const explicitHome = String(process.env.VIBELUTION_CONFIG_HOME ?? "").trim();
  if (explicitHome) {
    return [resolve(explicitHome, "config.toml")];
  }

  const userRoot = String(process.env.USERPROFILE ?? process.env.HOME ?? "").trim();
  const candidates: string[] = [];
  if (userRoot) {
    candidates.push(resolve(userRoot, "Documents", "Vibelution", "config", "config.toml"));
  }
  return candidates;
}

function readWorkbenchPort(key: "backend_port" | "frontend_port", fallback: number): number {
  for (const configPath of configPathCandidates()) {
    let configText = "";
    try {
      configText = readFileSync(configPath, "utf-8");
    } catch {
      continue;
    }
    let inWorkbenchBlock = false;
    for (const line of configText.split(/\r?\n/)) {
      const trimmed = line.trim();
      const section = trimmed.match(/^\[(.+)\]$/);
      if (section) {
        inWorkbenchBlock = section[1] === "workbench";
        continue;
      }
      if (!inWorkbenchBlock) {
        continue;
      }
      const value = trimmed.match(new RegExp(`^${key}\\s*=\\s*"?([^"\\r\\n#]+)"?`))?.[1];
      if (value !== undefined) {
        return coercePort(value, fallback);
      }
    }
  }
  return fallback;
}

function firstEnvPort(names: string[]): string | undefined {
  for (const name of names) {
    const value = String(process.env[name] ?? "").trim();
    if (value) {
      return value;
    }
  }
  return undefined;
}

const backendPort = coercePort(
  firstEnvPort(["VIBELUTION_PORT", "AGENT_WORKBENCH_BACKEND_PORT"]),
  readWorkbenchPort("backend_port", DEFAULT_BACKEND_PORT),
);
const frontendPort = coercePort(
  firstEnvPort(["VIBELUTION_FRONTEND_PORT", "AGENT_WORKBENCH_FRONTEND_PORT"]),
  readWorkbenchPort("frontend_port", DEFAULT_FRONTEND_PORT),
);
const workflowElkProbeBuild = process.env.VIBELUTION_PROBE_BUILD === "1";

// vitest honors an inherited NODE_ENV; pin it before config resolution so a
// caller environment with NODE_ENV=production cannot flip react to its
// production build (missing development-only APIs such as `act`) or change
// module interop behavior during transform. `test.env` below additionally
// pins the test workers.
if (process.env.VITEST) {
  process.env.NODE_ENV = "test";
}

export default defineConfig({
  define: {
    __VIBELUTION_BUILD_ID__: JSON.stringify(buildStamp),
  },
  plugins: [lazyMarkdownTestShimPlugin(), tailwindcss(), react()],
  resolve: {
    alias: {
      // React 19 re-attaches composed refs when callback identity churns.
      // Alias Radix compose-refs to a stable-callback shim (primitives#3963).
      "@radix-ui/react-compose-refs": radixComposeRefsEntry,
    },
  },
  optimizeDeps: {
    exclude: ["@radix-ui/react-compose-refs"],
  },
  test: {
    environment: "node",
    // Pin NODE_ENV for test workers: vitest honors an inherited NODE_ENV, so a
    // caller environment with NODE_ENV=production makes `react` resolve to its
    // production build, where development-only APIs such as `act` are absent.
    env: {
      NODE_ENV: "test",
    },
    include: ["src/**/*.test.ts", "src/**/*.test.tsx", "*.test.ts"],
    // File-level parallelism: contract/layout suites are independent modules.
    // Forks isolate process-global state better than threads on Windows.
    // Keep half of the 16-core developer machine available so Windows source-scan
    // contracts retain I/O headroom while independent test files run in forks.
    pool: "forks",
    fileParallelism: true,
    maxWorkers: "50%",
    isolate: true,
    // Whole-source contracts compete for filesystem I/O in Windows forks.
    // Keep every assertion and a bounded deadline without treating a slow
    // repository scan as a failed architecture contract.
    testTimeout: process.env.OS === "Windows_NT" ? 60_000 : 5_000,
  },
  build: {
    chunkSizeWarningLimit: 760,
    // rolldownOptions (not the deprecated rollupOptions alias): manualChunks is
    // ignored when codeSplitting is present, so the vendor taxonomy and the
    // mermaid groups both live in codeSplitting.groups below.
    rolldownOptions: {
      input: {
        // Main app entry keeps its historical `index-*` output name so the
        // existing budget rules stay valid.
        index: fileURLToPath(new URL("./index.html", import.meta.url)),
        ...(workflowElkProbeBuild
          ? {
              "workflow-elk-handshake": fileURLToPath(
                new URL("./probes/workflow-elk-handshake.html", import.meta.url),
              ),
            }
          : {}),
      },
      output: {
        // Shared entry modules can form cycles when a size boundary splits
        // them. Preserve initialization order across those chunk boundaries.
        strictExecutionOrder: true,
        // Strict ESM wrapping calls the app init chunk "web". Keep its CSS
        // under the existing main-entry name and unchanged size budget.
        assetFileNames: (asset) => asset.names.includes("web.css")
          ? "assets/index-[hash][extname]"
          : "assets/[name]-[hash][extname]",
        /**
         * Keep the main `index-*.js` entry as app shell glue.
         * Framework graphs are large, change rarely, and benefit from independent caching.
         * Budget taxonomy treats `vendor-*` separately from route feature chunks.
         *
         * Groups are first-match by priority: the heavy mermaid dependency
         * families (elk / cytoscape) capture before the mermaid group so its
         * recursive dependency inclusion cannot swallow them into one chunk.
         */
        codeSplitting: {
          groups: [
            { name: "mermaid-elk", test: /node_modules[\\/]elkjs[\\/]/, priority: 30 },
            { name: "mermaid-cytoscape", test: /node_modules[\\/]cytoscape/, priority: 30 },
            {
              // Diagram layout + parsing engines (largest exclusive deps).
              name: "mermaid-graph",
              test: /node_modules[\\/](?:d3|d3-sankey|dagre-d3-es|chevrotain)[\\/]/,
              priority: 30,
            },
            {
              // Util/parser periphery of mermaid.
              name: "mermaid-vendor",
              test: /node_modules[\\/](?:es-toolkit|dayjs|marked|roughjs|dompurify|stylis|uuid|ts-dedent|@iconify[\\/]utils|@upsetjs[\\/]venn\.js|@braintree[\\/]sanitize-url)[\\/]/,
              priority: 30,
            },
            {
              // Conversation ```mermaid diagrams: dynamic-imported on the
              // explicit render click only. The core runtime with every
              // diagram family is ~2.3MB minified, so maxSize makes rolldown
              // split the group into near-budget pieces; the budget entry
              // pattern covers the suffixed chunk names.
              name: "mermaid",
              test: /node_modules[\\/]mermaid[\\/]|node_modules[\\/]@mermaid-js[\\/]/,
              priority: 20,
              maxSize: 1_900_000,
            },
            { name: "teams-source-collection-tail", test: /useSourceCollectionPresentation(?:Mid|Tail)/, priority: 10 },
            { name: "vendor-react-dom", test: /node_modules[\\/](?:react-dom|scheduler)[\\/]/, priority: 10 },
            {
              name: "vendor-react-router",
              test: /node_modules[\\/](?:react-router|react-router-dom|cookie|set-cookie-parser)[\\/]/,
              priority: 10,
            },
            // Bare `react` package only — not react-dom / react-router.
            { name: "vendor-react", test: /node_modules[\\/](?:react|use-sync-external-store)[\\/]/, priority: 10 },
            { name: "vendor-query", test: /node_modules[\\/]@tanstack[\\/]/, priority: 10 },
            { name: "vendor-overlay", test: /node_modules[\\/]@(?:radix-ui|floating-ui)[\\/]/, priority: 10 },
            // Coalesce the existing static entry graph without pulling lazy
            // routes into startup. Tiny shared files otherwise queue behind
            // one another on the loopback HTTP/1 connection limit.
            { name: "initial-deps", tags: ["$initial"], minShareCount: 2, maxSize: 800_000, priority: -10 },
            // Shared lazy icons otherwise fan out into dozens of sub-KiB HTTP
            // requests. Let initial-deps claim shell icons first, and leave
            // single-route icons in the route that uses them.
            {
              name: "shared-icons",
              test: /node_modules[\\/]lucide-react[\\/]dist[\\/]esm[\\/]icons[\\/]/,
              minShareCount: 2,
              priority: -20,
            },
          ],
        },
      },
    },
  },
  server: {
    host: "127.0.0.1",
    port: frontendPort,
    proxy: {
      "/api": `http://127.0.0.1:${backendPort}`,
    },
  },
} as Parameters<typeof defineConfig>[0]);
