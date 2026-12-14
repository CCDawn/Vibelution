import { existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { copyKoffiRuntime, runDesktopPackageBuild, validateWindowsBuild } from "../scripts/buildDesktopPackage.js";

const temporaryRoots: string[] = [];
const ownerEnvironmentKeys = [
  "VIBELUTION_DESKTOP_BUILD_MANAGED",
  "VIBELUTION_DESKTOP_BUILD_ROOT",
  "VIBELUTION_ELECTRON_DIST"
];

function createFixture() {
  const root = mkdtempSync(join(tmpdir(), "vibelution-build-owner-export-"));
  temporaryRoots.push(root);
  return root;
}

function withBuildOwnerEnvironment(values: Record<string, string>, run: () => void) {
  const previous = new Map(ownerEnvironmentKeys.map((key) => [key, process.env[key]]));
  for (const key of ownerEnvironmentKeys) {
    const value = values[key];
    if (value === undefined) {
      delete process.env[key];
    } else {
      process.env[key] = value;
    }
  }
  try {
    run();
  } finally {
    for (const [key, value] of previous) {
      if (value === undefined) {
        delete process.env[key];
      } else {
        process.env[key] = value;
      }
    }
  }
}

function withoutBuildOwnerEnvironment(run: () => void) {
  withBuildOwnerEnvironment({}, run);
}

afterEach(() => {
  for (const root of temporaryRoots.splice(0)) {
    rmSync(root, { recursive: true, force: true });
  }
});

// Must mirror the koffiRuntimePackages allowlist in scripts/buildDesktopPackage.js.
const koffiRuntimeAllowlist = [
  "koffi/LICENSE.txt",
  "koffi/package.json",
  "koffi/index.cjs",
  "koffi/src/koffi/index.cjs",
  "koffi/src/koffi/src/static.cjs",
  "@koromix/koffi-win32-x64/package.json",
  "@koromix/koffi-win32-x64/index.js",
  "@koromix/koffi-win32-x64/win32_x64/koffi.node"
];
const koffiExcludedFiles = [
  "koffi/README.md",
  "koffi/CHANGELOG.md",
  "koffi/cnoke.cjs",
  "koffi/index.js",
  "koffi/index.d.ts",
  "koffi/indirect.cjs",
  "koffi/indirect.js",
  "koffi/doc/reference.md",
  "koffi/lib/native/base/base.cc",
  "koffi/src/koffi/CMakeLists.txt",
  "koffi/src/koffi/index.js",
  "koffi/src/koffi/src/base.cc",
  "koffi/vendor/node-api-headers/node_api.h",
  "@koromix/koffi-win32-x64/README.md",
  "@koromix/koffi-win32-x64/win32_x64/koffi.lib"
];

function createKoffiFixture(packageRoot: string) {
  const koffi = join(packageRoot, "node_modules", "koffi");
  const koromix = join(packageRoot, "node_modules", "@koromix", "koffi-win32-x64");
  for (const file of [...koffiRuntimeAllowlist, ...koffiExcludedFiles]) {
    const path = file.startsWith("@koromix/") ? join(koromix, file.slice("@koromix/koffi-win32-x64/".length)) : join(koffi, file.slice("koffi/".length));
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, "fixture");
  }
  writeFileSync(join(koffi, "package.json"), JSON.stringify({ name: "koffi", version: "3.5.0", main: "./index.cjs" }));
}

function listRelativeFiles(root: string): string[] {
  const collect = (directory: string): string[] => {
    if (!existsSync(directory)) return [];
    const files: string[] = [];
    for (const entry of readdirSync(directory, { withFileTypes: true })) {
      const path = join(directory, entry.name);
      if (entry.isDirectory()) files.push(...collect(path));
      else files.push(relative(root, path).replaceAll("\\", "/"));
    }
    return files;
  };
  return collect(root).sort();
}

function thrownMessage(run: () => unknown): string {
  try { run(); } catch (error) { return (error as Error).message; }
  throw new Error("expected the call to throw");
}

/** Mirror the on-disk asar layout: four UInt32LE sizes, then the header JSON. */
function writeFakeAsar(path: string, header: unknown) {
  const json = Buffer.from(JSON.stringify(header), "utf8");
  const buffer = Buffer.alloc(16 + json.length);
  buffer.writeUInt32LE(4, 0);
  buffer.writeUInt32LE(json.length + 8, 4);
  buffer.writeUInt32LE(json.length + 4, 8);
  buffer.writeUInt32LE(json.length, 12);
  json.copy(buffer, 16);
  writeFileSync(path, buffer);
}

function koffiAsarHeader(options: { jsPacked?: boolean | "missing"; binaryUnpacked?: boolean; extraFiles?: string[] } = {}) {
  const jsPacked = options.jsPacked ?? true;
  const binaryUnpacked = options.binaryUnpacked ?? true;
  const fileEntry = (unpacked: boolean) => (unpacked
    ? { size: 1, offset: "0", unpacked: true }
    : { size: 1, offset: "0" });
  const koffiFiles: Record<string, unknown> = jsPacked === "missing" ? {} : {
    "LICENSE.txt": { size: 1, offset: "0" },
    "package.json": { size: 1, offset: "4" },
    "index.cjs": fileEntry(jsPacked),
    "src": { files: { "koffi": { files: {
      "index.cjs": fileEntry(jsPacked),
      "src": { files: { "static.cjs": fileEntry(jsPacked) } }
    } } } }
  };
  const koromixFiles: Record<string, unknown> = {
    "package.json": { size: 1, offset: "8" },
    ...(jsPacked === "missing" ? {} : { "index.js": fileEntry(jsPacked) }),
    "win32_x64": { files: { "koffi.node": { size: 2, offset: "12", unpacked: binaryUnpacked } } }
  };
  const header = { files: { "node_modules": { files: {
    "koffi": { files: koffiFiles },
    "@koromix": { files: { "koffi-win32-x64": { files: koromixFiles } } }
  } } } } as { files: { "node_modules": { files: Record<string, unknown> } } };
  for (const extra of options.extraFiles ?? []) {
    addAsarHeaderFile(header.files["node_modules"].files, extra);
  }
  return header;
}

/** Places an extra fixture file entry (like "koffi/CHANGELOG.md") under node_modules. */
function addAsarHeaderFile(nodeModulesFiles: Record<string, unknown>, path: string): void {
  const segments = path.split("/");
  let files = nodeModulesFiles;
  for (const segment of segments.slice(0, -1)) {
    files[segment] ??= { files: {} };
    files = (files[segment] as { files: Record<string, unknown> }).files;
  }
  files[segments[segments.length - 1]] = { size: 1, offset: "0" };
}

function createPackagedOutput(root: string, header: unknown) {
  const unpacked = join(root, "win-unpacked");
  const resources = join(unpacked, "resources");
  const assistant = join(resources, "launcher-assistant");
  mkdirSync(resources, { recursive: true });
  mkdirSync(join(assistant, "python"), { recursive: true });
  mkdirSync(join(assistant, "source", "scripts"), { recursive: true });
  mkdirSync(join(resources, "app.asar.unpacked", "node_modules", "@koromix", "koffi-win32-x64", "win32_x64"), { recursive: true });
  writeFileSync(join(unpacked, "Vibelution.exe"), "exe");
  writeFileSync(join(resources, "app.asar"), Buffer.alloc(0));
  writeFakeAsar(join(resources, "app.asar"), header);
  writeFileSync(join(resources, "app.asar.unpacked", "package-provenance.json"), JSON.stringify({ assistant: true }));
  writeFileSync(join(assistant, "manifest.json"), "{}");
  writeFileSync(join(assistant, "python", "pythonw.exe"), "python");
  writeFileSync(join(assistant, "source", "scripts", "assistant_host.py"), "python");
  writeFileSync(join(resources, "app.asar.unpacked", "node_modules", "@koromix", "koffi-win32-x64", "win32_x64", "koffi.node"), "binary");
  return unpacked;
}

describe("koffi runtime staging", () => {
  it("copies only the koffi runtime files into the packaged app directory", () => {
    const root = createFixture();
    const packageRoot = resolve(root, "desktop/electron");
    const appRoot = join(root, "app");
    createKoffiFixture(packageRoot);
    const run = vi.fn(() => ({ status: 0, stdout: "3.5.0", stderr: "" }));

    copyKoffiRuntime(packageRoot, appRoot, { run });

    expect(run).toHaveBeenCalledTimes(1);
    expect(run.mock.calls[0][0]).toBe(process.execPath);
    expect(run.mock.calls[0][1][0]).toBe("-e");
    expect(run.mock.calls[0][1][1]).toContain('require("koffi")');
    expect(run.mock.calls[0][2]).toMatchObject({ cwd: appRoot, shell: false });
    const nodeModules = join(appRoot, "node_modules");
    expect(readdirSync(nodeModules)).toEqual(["@koromix", "koffi"]);
    expect(listRelativeFiles(nodeModules)).toEqual(koffiRuntimeAllowlist.slice().sort());
    for (const excluded of koffiExcludedFiles) {
      expect(existsSync(join(nodeModules, excluded))).toBe(false);
    }
  });

  it("fails when a koffi runtime file is missing instead of shipping a broken package", () => {
    const root = createFixture();
    const packageRoot = resolve(root, "desktop/electron");
    createKoffiFixture(packageRoot);
    rmSync(join(packageRoot, "node_modules", "koffi", "src", "koffi", "index.cjs"));
    const run = vi.fn();

    expect(() => copyKoffiRuntime(packageRoot, join(root, "app"), { run }))
      .toThrow(/koffi runtime file is missing/);
    expect(run).not.toHaveBeenCalled();
  });

  it("fails the build when the copied koffi runtime cannot load", () => {
    const root = createFixture();
    const packageRoot = resolve(root, "desktop/electron");
    const appRoot = join(root, "app");
    createKoffiFixture(packageRoot);
    const run = vi.fn(() => ({
      status: 1, stdout: "", stderr: "Error: Cannot find module './src/koffi/index.cjs'"
    }));

    const message = thrownMessage(() => copyKoffiRuntime(packageRoot, appRoot, { run }));

    expect(message).toContain("failed to load from the app directory");
    expect(message).toContain(appRoot);
    expect(message).toContain("Cannot find module './src/koffi/index.cjs'");
    expect(message).toContain("koffiRuntimePackages allowlist");
  });

  it("fails fast when koffi is not installed in desktop/electron", () => {
    const root = createFixture();

    expect(() => copyKoffiRuntime(resolve(root, "desktop/electron"), join(root, "app")))
      .toThrow("koffi runtime is missing");
  });

  // Loads the real installed koffi through a child Node process from the
  // copied app directory, so an allowlist that misses a file koffi resolves
  // at require() time fails here instead of only in a full package build.
  it.skipIf(process.platform !== "win32")("really loads the installed koffi from the copied app directory", () => {
    const appRoot = join(createFixture(), "app");
    const installedElectronRoot = fileURLToPath(new URL("..", import.meta.url));

    copyKoffiRuntime(installedElectronRoot, appRoot);

    expect(listRelativeFiles(join(appRoot, "node_modules"))).toEqual(koffiRuntimeAllowlist.slice().sort());
  });
});

describe("windows package validation", () => {
  it("accepts a package with koffi JavaScript packed in the asar and its binary unpacked", () => {
    const root = createFixture();
    const outputRoot = join(root, "builder-output");
    createPackagedOutput(outputRoot, koffiAsarHeader());

    expect(() => validateWindowsBuild(outputRoot)).not.toThrow();
  });

  it("accepts a package that unpacks koffi's JavaScript next to its binary", () => {
    const root = createFixture();
    const outputRoot = join(root, "builder-output");
    createPackagedOutput(outputRoot, koffiAsarHeader({ jsPacked: false }));

    expect(() => validateWindowsBuild(outputRoot)).not.toThrow();
  });

  it("rejects a package missing the unpacked koffi binary", () => {
    const root = createFixture();
    const outputRoot = join(root, "builder-output");
    createPackagedOutput(outputRoot, koffiAsarHeader());
    rmSync(join(outputRoot, "win-unpacked", "resources", "app.asar.unpacked", "node_modules",
      "@koromix", "koffi-win32-x64", "win32_x64", "koffi.node"));

    expect(() => validateWindowsBuild(outputRoot)).toThrow("unpacked koffi binary");
  });

  it("rejects a package that ships no koffi runtime JavaScript at all", () => {
    const root = createFixture();
    const outputRoot = join(root, "builder-output");
    createPackagedOutput(outputRoot, koffiAsarHeader({ jsPacked: "missing" }));

    expect(() => validateWindowsBuild(outputRoot)).toThrow("ship koffi's runtime JavaScript");
  });

  it("rejects a package that keeps the koffi binary inside the asar", () => {
    const root = createFixture();
    const outputRoot = join(root, "builder-output");
    createPackagedOutput(outputRoot, koffiAsarHeader({ binaryUnpacked: false }));

    expect(() => validateWindowsBuild(outputRoot)).toThrow("unpack the koffi .node binary");
  });

  it.each([
    "koffi/CHANGELOG.md",
    "koffi/README.md",
    "koffi/cnoke.cjs",
    "koffi/doc/reference.md",
    "koffi/vendor/node-api-headers/node_api.h",
    "koffi/lib/native/base/base.cc",
    "koffi/src/koffi/src/base.cc",
    "koffi/index.js",
    "@koromix/koffi-win32-x64/README.md",
    "@koromix/koffi-win32-x64/win32_x64/koffi.lib"
  ])("rejects a package that ships excluded koffi file %s in the archive", (extra) => {
    const root = createFixture();
    const outputRoot = join(root, "builder-output");
    createPackagedOutput(outputRoot, koffiAsarHeader({ extraFiles: [extra] }));

    const message = thrownMessage(() => validateWindowsBuild(outputRoot));

    expect(message).toMatch(/non-runtime koffi files/);
    expect(message).toContain(`app.asar: node_modules/${extra}`);
    expect(message).toContain("koffi runtime allowlist");
  });

  it("rejects a package that unpacks non-runtime koffi files next to the archive", () => {
    const root = createFixture();
    const outputRoot = join(root, "builder-output");
    createPackagedOutput(outputRoot, koffiAsarHeader());
    const unpackedNodeModules = join(outputRoot, "win-unpacked", "resources", "app.asar.unpacked", "node_modules");
    mkdirSync(join(unpackedNodeModules, "koffi"), { recursive: true });
    writeFileSync(join(unpackedNodeModules, "koffi", "README.md"), "docs");

    const message = thrownMessage(() => validateWindowsBuild(outputRoot));

    expect(message).toMatch(/non-runtime koffi files/);
    expect(message).toContain("app.asar.unpacked/node_modules: koffi/README.md");
  });
});

describe("build owner exported APIs", () => {
  // Exercise the Windows package owner checks even on a Linux test runner.
  beforeEach(() => {
    if (process.platform !== "win32") {
      vi.stubGlobal("process", Object.create(process, { platform: { value: "win32" } }));
    }
  });
  afterEach(() => vi.unstubAllGlobals());

  it("rejects a directly imported package build before creating output paths", () => {
    const root = createFixture();
    const before = readdirSync(root);

    withoutBuildOwnerEnvironment(() => {
      expect(() => runDesktopPackageBuild({
        workspaceRoot: root,
        electronRoot: resolve(root, "desktop/electron")
      })).toThrow("managed Python build owner");
    });

    expect(readdirSync(root)).toEqual(before);
  });

  it("rejects a package session override that targets a shared output", () => {
    const root = createFixture();
    const session = resolve(root, "dist/.desktop-shell-build-owned");
    const before = readdirSync(root);

    withBuildOwnerEnvironment({
      VIBELUTION_DESKTOP_BUILD_MANAGED: "1",
      VIBELUTION_DESKTOP_BUILD_ROOT: session
    }, () => {
      expect(() => runDesktopPackageBuild({
        workspaceRoot: root,
        electronRoot: resolve(root, "desktop/electron"),
        buildRoot: resolve(root, "dist/desktop")
      })).toThrow("does not match the owner-provided path");
    });

    expect(readdirSync(root)).toEqual(before);
  });
});
