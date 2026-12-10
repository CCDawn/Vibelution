import { mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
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

function createKoffiFixture(packageRoot: string) {
  const koffi = join(packageRoot, "node_modules", "koffi");
  const koromix = join(packageRoot, "node_modules", "@koromix", "koffi-win32-x64");
  mkdirSync(koffi, { recursive: true });
  mkdirSync(join(koromix, "win32_x64"), { recursive: true });
  writeFileSync(join(koffi, "package.json"), "{}");
  writeFileSync(join(koffi, "index.cjs"), "module.exports = {};");
  writeFileSync(join(koromix, "package.json"), "{}");
  writeFileSync(join(koromix, "index.js"), "module.exports = {};");
  writeFileSync(join(koromix, "win32_x64", "koffi.node"), "binary");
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

function koffiAsarHeader(options: { jsPacked?: boolean | "missing"; binaryUnpacked?: boolean } = {}) {
  const jsPacked = options.jsPacked ?? true;
  const binaryUnpacked = options.binaryUnpacked ?? true;
  const koffiFiles = jsPacked === "missing" ? {}
    : { "index.cjs": jsPacked ? { size: 1, offset: "0" } : { size: 1, offset: "0", unpacked: true } };
  const koromixFiles = jsPacked === "missing" ? {
    "win32_x64": { files: { "koffi.node": { size: 2, offset: "16", unpacked: binaryUnpacked } } }
  } : {
    "index.js": jsPacked ? { size: 1, offset: "8" } : { size: 1, offset: "8", unpacked: true },
    "win32_x64": { files: { "koffi.node": { size: 2, offset: "16", unpacked: binaryUnpacked } } }
  };
  return { files: { "node_modules": { files: {
    "koffi": { files: koffiFiles },
    "@koromix": { files: { "koffi-win32-x64": { files: koromixFiles } } }
  } } } };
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
  it("copies the koffi runtime packages into the packaged app directory", () => {
    const root = createFixture();
    const packageRoot = resolve(root, "desktop/electron");
    const appRoot = join(root, "app");
    createKoffiFixture(packageRoot);

    copyKoffiRuntime(packageRoot, appRoot);

    expect(readdirSync(join(appRoot, "node_modules"))).toEqual(["@koromix", "koffi"]);
    expect(readdirSync(join(appRoot, "node_modules", "koffi"))).toEqual(["index.cjs", "package.json"]);
    expect(readdirSync(join(appRoot, "node_modules", "@koromix", "koffi-win32-x64", "win32_x64")))
      .toEqual(["koffi.node"]);
  });

  it("fails fast when koffi is not installed in desktop/electron", () => {
    const root = createFixture();

    expect(() => copyKoffiRuntime(resolve(root, "desktop/electron"), join(root, "app")))
      .toThrow("koffi runtime is missing");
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
});

describe("build owner exported APIs", () => {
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
