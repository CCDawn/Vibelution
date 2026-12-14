import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";

import { afterEach, describe, expect, it, vi } from "vitest";

import {
  resolveCanonicalRuntimeHome,
  instanceIdForProject,
  normalizeInstanceKey,
  resolveLauncherRuntimeDir,
  resolveRuntimeManagerDir,
} from "../src/lifecycle/projectStoragePaths.js";

const originalProjectsHome = process.env.VIBELUTION_PROJECTS_HOME;
const temporaryRoots: string[] = [];

afterEach(() => {
  if (originalProjectsHome === undefined) {
    delete process.env.VIBELUTION_PROJECTS_HOME;
  } else {
    process.env.VIBELUTION_PROJECTS_HOME = originalProjectsHome;
  }
  for (const root of temporaryRoots.splice(0)) {
    rmSync(root, { recursive: true, force: true });
  }
});

function createProjectFixture(): { projectRoot: string; projectId: string } {
  const root = mkdtempSync(join(tmpdir(), "vibelution-project-storage-"));
  temporaryRoots.push(root);
  const projectRoot = join(root, "project");
  const projectsHome = join(root, "projects");
  const projectId = "port-authority-test";
  mkdirSync(join(projectRoot, ".vibelution"), { recursive: true });
  writeFileSync(join(projectRoot, ".vibelution", "project.json"), JSON.stringify({ projectId }), "utf8");
  process.env.VIBELUTION_PROJECTS_HOME = projectsHome;
  return { projectRoot, projectId };
}

function writeMigrationMarker(projectRoot: string, projectId: string): string {
  const canonicalRuntime = resolveCanonicalRuntimeHome(projectRoot);
  if (!canonicalRuntime) {
    throw new Error("fixture did not resolve a canonical runtime path");
  }
  const markerPath = join(dirname(canonicalRuntime), "storage-migration.json");
  mkdirSync(dirname(markerPath), { recursive: true });
  writeFileSync(markerPath, JSON.stringify({
    schemaVersion: 1,
    status: "completed",
    projectId,
    instanceId: instanceIdForProject(projectRoot),
  }), "utf8");
  return canonicalRuntime;
}

describe("project storage runtime paths", () => {
  it("uses the canonical launcher and Runtime Manager directories after migration even before state.json exists", () => {
    const { projectRoot, projectId } = createProjectFixture();
    const canonicalRuntime = writeMigrationMarker(projectRoot, projectId);
    const checkoutLauncher = join(projectRoot, ".runtime", "launcher");
    const checkoutRuntimeManager = join(projectRoot, ".runtime", "runtime-manager");
    mkdirSync(checkoutLauncher, { recursive: true });
    mkdirSync(checkoutRuntimeManager, { recursive: true });
    writeFileSync(join(checkoutLauncher, "ports.json"), JSON.stringify({ backendPort: 8002 }), "utf8");
    writeFileSync(join(checkoutRuntimeManager, "state.json"), "{}", "utf8");

    expect(existsSync(join(canonicalRuntime, "launcher", "state.json"))).toBe(false);
    expect(resolveLauncherRuntimeDir(projectRoot)).toBe(join(canonicalRuntime, "launcher"));
    expect(resolveRuntimeManagerDir(projectRoot)).toBe(join(canonicalRuntime, "runtime-manager"));
  });

  it("keeps checkout runtime paths before a migration marker exists", () => {
    const { projectRoot } = createProjectFixture();
    const canonicalRuntime = resolveCanonicalRuntimeHome(projectRoot);
    if (!canonicalRuntime) {
      throw new Error("fixture did not resolve a canonical runtime path");
    }
    mkdirSync(join(canonicalRuntime, "launcher"), { recursive: true });
    mkdirSync(join(canonicalRuntime, "runtime-manager"), { recursive: true });
    writeFileSync(join(canonicalRuntime, "launcher", "state.json"), "{}", "utf8");
    writeFileSync(join(canonicalRuntime, "runtime-manager", "state.json"), "{}", "utf8");

    expect(resolveLauncherRuntimeDir(projectRoot)).toBe(join(projectRoot, ".runtime", "launcher"));
    expect(resolveRuntimeManagerDir(projectRoot)).toBe(join(projectRoot, ".runtime", "runtime-manager"));
  });

  it("fails closed when a present migration marker does not identify this instance", () => {
    const { projectRoot, projectId } = createProjectFixture();
    const canonicalRuntime = resolveCanonicalRuntimeHome(projectRoot);
    if (!canonicalRuntime) {
      throw new Error("fixture did not resolve a canonical runtime path");
    }
    const markerPath = join(dirname(canonicalRuntime), "storage-migration.json");
    mkdirSync(dirname(markerPath), { recursive: true });
    writeFileSync(markerPath, JSON.stringify({
      schemaVersion: 1,
      status: "completed",
      projectId,
      instanceId: "another-instance",
    }), "utf8");

    expect(() => resolveLauncherRuntimeDir(projectRoot)).toThrow("storage_migration_marker_invalid");
    expect(() => resolveRuntimeManagerDir(projectRoot)).toThrow("storage_migration_marker_invalid");
  });
});

describe("slot hash cross-language vectors", () => {
  // Cross-language expected-vector lock, kept literally identical to
  // CROSS_LANGUAGE_SLOT_HASH_VECTORS in tests/test_slot_identity.py. All inputs
  // are lexically stable, non-existent Windows paths, so neither implementation
  // can drift on symlink or 8.3-name resolution. Never change an expected hash:
  // on-disk slot directories are addressed by these values, and both tables
  // must be edited together.
  const crossLanguageSlotHashVectors: ReadonlyArray<readonly [string, string]> = [
    ["C:\\Users\\dev\\projects\\vibelution", "cfeef128"],
    ["C:\\Users\\dev\\projects\\vibelution\\", "cfeef128"],
    ["C:/Users/dev/projects/vibelution", "cfeef128"],
    ["c:\\Users\\dev\\projects\\VIBELUTION", "cfeef128"],
    ["C:\\Users\\dev\\projects\\.\\vibelution", "cfeef128"],
    ["C:\\Users\\dev\\My Projects\\Vibelution App", "0a6c8387"],
    ["  C:\\Users\\dev\\projects\\vibelution  ", "cfeef128"],
    ["C:\\Users\\dev\\项目\\维博路申", "7caa26ae"],
  ];

  it("pins FNV-1a32 slot hashes shared with the Python implementation", async () => {
    // These vectors specify Windows path semantics, including on POSIX CI.
    if (process.platform === "win32") {
      for (const [root, expected] of crossLanguageSlotHashVectors) expect(instanceIdForProject(root)).toBe(expected);
      return;
    }
    vi.resetModules();
    vi.doMock("node:path", async () => (await vi.importActual<typeof import("node:path")>("node:path")).win32);
    try {
      const windows = await import("../src/lifecycle/projectStoragePaths.js");
      vi.stubGlobal("process", Object.create(process, { platform: { value: "win32" } }));
      for (const [root, expected] of crossLanguageSlotHashVectors) expect(windows.instanceIdForProject(root)).toBe(expected);
    } finally {
      vi.unstubAllGlobals();
      vi.doUnmock("node:path");
      vi.resetModules();
    }
  });

  it("documents a known divergence: no expanduser step for ~ inputs", () => {
    // Python normalization (normalize_slot_key / normalize_instance_key) runs
    // expanduser(), so a "~" input reaches the real home directory; this side
    // has no expanduser step and keeps "~" as a literal path segment. Electron
    // callers only pass absolute paths, so this normalization-scope difference
    // cannot split an existing dataHome; pin it so the divergence stays
    // explicit. TypeScript-side twin of
    // test_known_divergence_python_expands_tilde_before_hashing.
    expect(normalizeInstanceKey("~/projects/vibelution")).toContain("~");
  });
});
