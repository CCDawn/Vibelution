import { spawnSync } from "node:child_process";
import {
  closeSync,
  copyFileSync,
  existsSync,
  mkdirSync,
  lstatSync,
  openSync,
  readFileSync,
  readSync,
  readdirSync,
  writeFileSync
} from "node:fs";
import { basename, dirname, join, relative, resolve, sep } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const electronRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");

export function parseDesktopPackageArgs(argv) {
  const result = { mode: "dir" };
  for (let index = 0; index < argv.length; index += 1) {
    const flag = argv[index];
    if (flag !== "--mode") {
      throw new Error(`Unknown desktop package argument: ${flag}`);
    }
    const value = String(argv[index + 1] ?? "").trim();
    if (!["dir", "staging", "linux-arm64"].includes(value)) {
      throw new Error(`Unsupported desktop package mode: ${value}`);
    }
    result.mode = value;
    index += 1;
  }
  return result;
}

export function createIsolatedBuilderConfig(input) {
  const config = structuredClone(input.baseConfig);
  Object.assign(config, input.electronDistribution ?? {});
  config.directories = {
    ...config.directories,
    app: resolve(input.appRoot),
    output: resolve(input.outputRoot)
  };
  if (!input.assistantRoot) throw new Error("Desktop packages require the owner-built assistant payload.");
  config.extraResources = [
    { from: resolve(input.frontendRoot), to: "web-dist" },
    { from: resolve(input.assistantRoot), to: "launcher-assistant" }
  ];
  if (config.win?.icon) {
    config.win.icon = resolve(input.electronRoot, config.win.icon);
  }
  return config;
}

export function resolveInstalledElectronDistribution(packageRoot, mode, platform = process.platform, input = {}) {
  // A cross-build must download its target runtime, not copy the host runtime.
  if (mode === "linux-arm64") return {};
  const installed = join(packageRoot, "node_modules", "electron");
  const metadata = readJsonFile(join(installed, "package.json"));
  const electronDist = join(installed, "dist");
  const executable = platform === "win32" ? "electron.exe"
    : platform === "darwin" ? "Electron.app/Contents/MacOS/Electron" : "electron";
  ensureElectronDistribution(installed, electronDist, executable, input);
  const version = readFileSync(join(electronDist, "version"), "utf8").trim();
  const declaredVersion = readJsonFile(join(packageRoot, "package.json")).devDependencies?.electron;
  if (typeof declaredVersion !== "string" || !/^\d+\.\d+\.\d+$/.test(declaredVersion)
      || version !== declaredVersion) {
    throw new Error("Installed Electron does not match the project's exact declared Electron version; refresh task-local dependencies before packaging.");
  }
  if (!version || version !== metadata.version || !existsSync(join(electronDist, executable))) {
    throw new Error("Installed Electron distribution is incomplete or its version does not match its package.");
  }
  // electron-builder supports an unpacked distribution. Copying it avoids a
  // second download/extraction and Windows EPERM on win-unpacked.tmp rename.
  return { electronDist, electronVersion: version };
}

const electronInstallTimeoutMs = 600_000;
const electronInstallRescue = "Run `node node_modules/electron/install.js` inside desktop/electron to download the Electron"
  + " runtime (set ELECTRON_MIRROR to a reachable mirror when the default download is blocked), then rerun packaging.";

// The electron npm package ships no postinstall script, so `npm ci` exits 0
// without ever downloading node_modules/electron/dist. Its install.js is
// idempotent and honours ELECTRON_MIRROR, so run it once before giving up.
function ensureElectronDistribution(installed, electronDist, executable, input) {
  const isPresent = () => existsSync(join(electronDist, "version")) && existsSync(join(electronDist, executable));
  if (isPresent()) return;
  const installer = join(installed, "install.js");
  console.warn(`Electron runtime is missing from ${electronDist}; running ${installer} to download it.`);
  const run = input.run ?? spawnSync;
  const result = run(process.execPath, [installer], {
    cwd: installed,
    env: process.env,
    encoding: "utf8",
    stdio: "pipe",
    shell: false,
    timeout: electronInstallTimeoutMs,
    maxBuffer: 64 * 1024 * 1024,
    windowsHide: true
  });
  if (!result.error && result.status === 0 && isPresent()) return;
  const reason = result.error?.code === "ETIMEDOUT"
    ? `timed out after ${electronInstallTimeoutMs / 1000}s`
    : result.error ? `failed to run (${result.error.message})`
      : result.status !== 0 ? `exited with ${result.status === null ? `signal ${result.signal}` : `code ${result.status}`}`
        : "exited successfully but left the distribution incomplete";
  const tail = `${result.stdout ?? ""}${result.stderr ?? ""}`.trim().slice(-2000);
  throw new Error(`Installed Electron distribution is incomplete: ${electronDist} lacks version or ${executable},`
    + ` and the automatic download via install.js ${reason}. ${electronInstallRescue}`
    + (tail ? `\nInstaller output (tail):\n${tail}` : ""));
}

export function runDesktopPackageBuild(input = {}) {
  const mode = input.mode ?? "dir";
  if (!["dir", "staging", "linux-arm64"].includes(mode)) {
    throw new Error(`Unsupported desktop package mode: ${mode}`);
  }
  if (mode === "linux-arm64" || process.platform !== "win32") {
    throw new Error("Launcher assistant packages currently require a native Windows build.");
  }
  const root = resolve(input.workspaceRoot ?? resolve(electronRoot, "..", ".."));
  const packageRoot = resolve(input.electronRoot ?? electronRoot);
  const buildRoot = requireOwnedPackageSession(input, root);
  const appRoot = join(buildRoot, "app");
  const distRoot = join(appRoot, "dist");
  const frontendRoot = join(buildRoot, "package-web-dist");
  const outputRoot = join(buildRoot, "builder-output");
  const generatedConfigPath = join(buildRoot, "electron-builder.generated.json");
  const assistantRoot = join(buildRoot, "launcher-assistant");

  mkdirSync(dirname(buildRoot), { recursive: true });
  mkdirSync(appRoot);
  mkdirSync(distRoot);

  try {
    copyFileSync(join(packageRoot, "package.json"), join(appRoot, "package.json"));
    copyFileSync(join(packageRoot, "desktop-entry-catalog.json"), join(appRoot, "desktop-entry-catalog.json"));
    copyKoffiRuntime(packageRoot, appRoot, input);

    const environment = {
      ...process.env,
      VIBELUTION_DESKTOP_BUILD_MANAGED: "1",
      VIBELUTION_ELECTRON_DIST: distRoot
    };
    runNode(input, join(packageRoot, "node_modules", "typescript", "bin", "tsc"), [
      "-p", "tsconfig.json", "--outDir", distRoot
    ], packageRoot, environment);
    runNode(input, join(packageRoot, "node_modules", "esbuild", "bin", "esbuild"), [
      "src/preload.ts", "--bundle", "--platform=node", "--format=cjs",
      `--outfile=${join(distRoot, "preload.cjs")}`, "--external:electron"
    ], packageRoot, environment);

    const provenanceArgs = [
      "--workspace-root", root,
      "--output", join(appRoot, "package-provenance.json"),
      "--dist-root", distRoot,
      "--frontend-output", frontendRoot,
      "--assistant-payload-root", assistantRoot,
      "--assistant-manifest-sha256", process.env.VIBELUTION_ASSISTANT_MANIFEST_SHA256
    ];
    runNode(
      input,
      join(distRoot, "scripts", "writePackageProvenance.js"),
      provenanceArgs,
      appRoot,
      { ...environment, VIBELUTION_ELECTRON_DIST: distRoot }
    );

    const builderConfig = createIsolatedBuilderConfig({
      baseConfig: input.baseConfig ?? readJsonFile(join(packageRoot, "electron-builder.json")),
      electronDistribution: resolveInstalledElectronDistribution(packageRoot, mode, process.platform, input),
      electronRoot: packageRoot,
      appRoot,
      outputRoot,
      frontendRoot,
      assistantRoot
    });
    writeFileSync(generatedConfigPath, `${JSON.stringify(builderConfig, null, 2)}\n`, "utf8");

    const builderPackage = readJsonFile(join(packageRoot, "node_modules", "electron-builder", "package.json"));
    const builderBin = typeof builderPackage.bin === "string"
      ? builderPackage.bin
      : builderPackage.bin?.["electron-builder"];
    if (!builderBin) {
      throw new Error("electron-builder CLI entrypoint is missing.");
    }
    const builderCli = resolve(packageRoot, "node_modules", "electron-builder", builderBin);
    const builderArgs = ["--config", generatedConfigPath];
    if (mode === "linux-arm64") {
      builderArgs.push("--linux", "dir", "--arm64");
    } else {
      builderArgs.push("--dir");
    }
    runNode(input, builderCli, builderArgs, packageRoot, environment);

    if (mode !== "linux-arm64") {
      validateWindowsBuild(outputRoot);
    } else if (!existsSync(outputRoot)) {
      throw new Error("electron-builder did not produce its isolated output directory.");
    }

    return { buildRoot, appRoot, frontendRoot, assistantRoot, outputRoot, generatedConfigPath };
  } catch (error) {
    throw error;
  }
}

function requireOwnedPackageSession(input, workspaceRoot) {
  if (String(process.env.VIBELUTION_DESKTOP_BUILD_MANAGED ?? "") !== "1") {
    throw new Error("Desktop package builds require the managed Python build owner.");
  }
  const suppliedRoot = String(process.env.VIBELUTION_DESKTOP_BUILD_ROOT ?? "").trim();
  if (!suppliedRoot) {
    throw new Error("Desktop package builds require an owner-provided session path.");
  }
  const buildRoot = resolve(suppliedRoot);
  if (input.buildRoot && resolve(input.buildRoot) !== buildRoot) {
    throw new Error("Desktop package session does not match the owner-provided path.");
  }
  const expectedParent = resolve(workspaceRoot, "dist");
  if (dirname(buildRoot) !== expectedParent || !basename(buildRoot).startsWith(".desktop-shell-build-")) {
    throw new Error("Desktop package session must be an isolated child of workspace dist.");
  }
  const assistantRoot = join(buildRoot, "launcher-assistant");
  if (resolve(String(process.env.VIBELUTION_ASSISTANT_PAYLOAD_ROOT ?? "")) !== assistantRoot
    || !/^[0-9a-f]{64}$/.test(String(process.env.VIBELUTION_ASSISTANT_MANIFEST_SHA256 ?? ""))
    || !existsSync(buildRoot) || lstatSync(buildRoot).isSymbolicLink() || !lstatSync(buildRoot).isDirectory()
    || readdirSync(buildRoot).length !== 1 || readdirSync(buildRoot)[0] !== "launcher-assistant"
    || lstatSync(assistantRoot).isSymbolicLink() || !lstatSync(assistantRoot).isDirectory()
    || !existsSync(join(assistantRoot, "manifest.json"))) {
    throw new Error("Desktop package session must contain only its owner-built assistant payload.");
  }
  return buildRoot;
}

function runNode(input, executable, args, cwd, env) {
  const run = input.run ?? spawnSync;
  const result = run(process.execPath, [executable, ...args], {
    cwd,
    env,
    stdio: "inherit",
    windowsHide: true
  });
  if (result.error) {
    throw result.error;
  }
  if (result.status !== 0) {
    throw new Error(`${executable} failed with exit code ${result.status ?? 1}.`);
  }
}

// The desktop shell's Windows process control loads koffi (a prebuilt FFI
// binary) at runtime, so the app package must ship its JavaScript inside the
// asar and its .node binary unpacked. The npm packages also carry docs, the
// cnoke.cjs install tool, C/C++ sources, vendor header packs and import
// libraries that are never loaded once koffi.node exists, so only the files
// on the runtime allowlist below are copied.
// Runtime require chain (read from koffi 3.5.0):
//   require("koffi")          -> koffi/package.json (exports "." require)
//   koffi/index.cjs           -> koffi/src/koffi/index.cjs
//   src/koffi/index.cjs       -> src/koffi/src/static.cjs, whose loadStatic()
//                                (with loadDynamic() as fallback) resolves
//                                @koromix/koffi-win32-x64 via its package.json
//   @koromix/.../index.js     -> win32_x64/koffi.node
// LICENSE.txt ships because koffi is MIT-licensed and its notice must be
// distributed with the binary. After copying, a child Node process really
// loads koffi from the app directory, so a koffi upgrade whose entry needs a
// file outside this allowlist fails the build instead of shipping silently.
const koffiRuntimePackages = [
  {
    directory: ["koffi"],
    files: ["LICENSE.txt", "package.json", "index.cjs", "src/koffi/index.cjs", "src/koffi/src/static.cjs"]
  },
  {
    directory: ["@koromix", "koffi-win32-x64"],
    files: ["package.json", "index.js", "win32_x64/koffi.node"]
  }
];

const koffiLoadProbeScript = `
const koffi = require("koffi");
if (typeof koffi.load !== "function" || typeof koffi.struct !== "function"
    || typeof koffi.version !== "string" || koffi.version.length === 0) {
  throw new Error("koffi did not expose its native runtime after require()");
}
process.stdout.write(koffi.version);
`;

export function copyKoffiRuntime(packageRoot, appRoot, input = {}) {
  for (const relativePackage of koffiRuntimePackages) {
    const source = join(packageRoot, "node_modules", ...relativePackage.directory);
    if (!existsSync(source)) {
      throw new Error(`koffi runtime is missing from desktop/electron dependencies: ${source}. Run npm install inside desktop/electron.`);
    }
    const destination = join(appRoot, "node_modules", ...relativePackage.directory);
    for (const file of relativePackage.files) {
      const sourceFile = join(source, file);
      if (!existsSync(sourceFile)) {
        throw new Error(`koffi runtime file is missing from desktop/electron dependencies: ${sourceFile}.`
          + " The packaged app could not load its process control runtime; refresh desktop/electron dependencies,"
          + " and if a koffi upgrade moved its runtime files, update the koffiRuntimePackages allowlist in scripts/buildDesktopPackage.js.");
      }
      mkdirSync(dirname(join(destination, file)), { recursive: true });
      copyFileSync(sourceFile, join(destination, file));
    }
  }
  verifyCopiedKoffiRuntimeLoads(appRoot, input);
}

function verifyCopiedKoffiRuntimeLoads(appRoot, input) {
  const run = input.run ?? spawnSync;
  const result = run(process.execPath, ["-e", koffiLoadProbeScript], {
    cwd: appRoot,
    env: process.env,
    encoding: "utf8",
    stdio: "pipe",
    shell: false,
    timeout: 60_000,
    maxBuffer: 1024 * 1024,
    windowsHide: true
  });
  if (!result.error && result.status === 0) return;
  const reason = result.error ? `failed to run (${result.error.message})`
    : `exited with ${result.status === null ? `signal ${result.signal}` : `code ${result.status}`}`;
  const tail = `${result.stdout ?? ""}${result.stderr ?? ""}`.trim().slice(-2000);
  throw new Error(`The copied koffi runtime failed to load from the app directory ${appRoot} (${reason});`
    + " the packaged app could not load its process control runtime. If a koffi upgrade needs a runtime"
    + ` file outside the koffiRuntimePackages allowlist, update scripts/buildDesktopPackage.js. Probe output (tail):${tail ? `\n${tail}` : " (none)"}`);
}

export function validateWindowsBuild(outputRoot) {
  const unpacked = join(outputRoot, "win-unpacked");
  const executable = join(unpacked, "Vibelution.exe");
  const asar = join(unpacked, "resources", "app.asar");
  const provenance = join(unpacked, "resources", "app.asar.unpacked", "package-provenance.json");
  const assistant = join(unpacked, "resources", "launcher-assistant");
  const koffiBinary = join(unpacked, "resources", "app.asar.unpacked", "node_modules", "@koromix", "koffi-win32-x64", "win32_x64", "koffi.node");
  if (!existsSync(executable) || !existsSync(asar) || !existsSync(provenance)
    || !existsSync(join(assistant, "manifest.json")) || !existsSync(join(assistant, "python", "pythonw.exe"))
    || !existsSync(join(assistant, "source", "scripts", "assistant_host.py")) || !readJsonFile(provenance).assistant
    || !existsSync(koffiBinary)) {
    throw new Error("electron-builder output is missing the executable, provenance, assistant payload, or the unpacked koffi binary.");
  }
  validateKoffiRuntimePackaging(asar, join(unpacked, "resources", "app.asar.unpacked"));
}

function validateKoffiRuntimePackaging(asar, unpackedRoot) {
  let header;
  try {
    header = readAsarHeader(asar);
  } catch (error) {
    throw new Error(`electron-builder output has an unreadable app.asar header (${error.message}).`);
  }
  // electron-builder's smart unpack may keep koffi's JavaScript inside the
  // asar or unpack it next to the binary; both load fine. What must hold is
  // that the runtime JavaScript ships at all and the .node binary is
  // unpacked, because native modules cannot load from inside an asar.
  const koffiEntry = asarEntry(header, ["node_modules", "koffi", "index.cjs"]);
  const koromixEntry = asarEntry(header, ["node_modules", "@koromix", "koffi-win32-x64", "index.js"]);
  const koffiBinaryEntry = asarEntry(header, ["node_modules", "@koromix", "koffi-win32-x64", "win32_x64", "koffi.node"]);
  if (!koffiEntry || !koromixEntry) {
    throw new Error("electron-builder output does not ship koffi's runtime JavaScript in the app package; the packaged app could not load its process control runtime.");
  }
  if (!koffiBinaryEntry || !koffiBinaryEntry.unpacked) {
    throw new Error("electron-builder output does not unpack the koffi .node binary from app.asar; native modules cannot load from inside an asar archive.");
  }
  // Reverse assertion: nothing beyond the runtime allowlist may ship, so a
  // reverted copy step or a looser electron-builder glob cannot smuggle docs,
  // headers, C/C++ sources, vendor packs, import libraries or install-time
  // tools back into the package.
  const allowed = new Set();
  for (const relativePackage of koffiRuntimePackages) {
    for (const file of relativePackage.files) {
      allowed.add([...relativePackage.directory, ...file.split("/")].join("/"));
    }
  }
  const unexpected = [];
  for (const relativePackage of koffiRuntimePackages) {
    const subtree = asarEntry(asarEntry(header, ["node_modules"]), relativePackage.directory);
    for (const file of collectAsarFilePaths(subtree)) {
      const path = [...relativePackage.directory, ...file.split("/")].join("/");
      if (!allowed.has(path)) unexpected.push(`app.asar: node_modules/${path}`);
    }
  }
  const unpackedNodeModules = join(unpackedRoot, "node_modules");
  for (const file of collectDirectoryFilePaths(unpackedNodeModules)) {
    if (!allowed.has(file)) unexpected.push(`app.asar.unpacked/node_modules: ${file}`);
  }
  if (unexpected.length) {
    throw new Error(`electron-builder output ships non-runtime koffi files (${unexpected.join(", ")});`
      + " the app package must contain only the koffi runtime allowlist declared in scripts/buildDesktopPackage.js.");
  }
}

function collectAsarFilePaths(node) {
  const files = [];
  for (const [name, entry] of Object.entries(node?.files ?? {})) {
    if (entry.files) {
      for (const nested of collectAsarFilePaths(entry)) files.push(`${name}/${nested}`);
    } else {
      files.push(name);
    }
  }
  return files;
}

function collectDirectoryFilePaths(root) {
  if (!existsSync(root)) return [];
  const files = [];
  const visit = (directory) => {
    for (const entry of readdirSync(directory, { withFileTypes: true })) {
      const path = join(directory, entry.name);
      if (entry.isDirectory()) visit(path);
      else if (entry.isFile()) files.push(path);
    }
  };
  visit(root);
  return files.map((path) => relative(root, path).split(sep).join("/"));
}

function readAsarHeader(asarPath) {
  const fd = openSync(asarPath, "r");
  try {
    const sizes = Buffer.alloc(16);
    if (readSync(fd, sizes, 0, sizes.length, 0) !== sizes.length) {
      throw new Error("truncated size prefix");
    }
    const jsonLength = sizes.readUInt32LE(12);
    const json = Buffer.alloc(jsonLength);
    if (readSync(fd, json, 0, json.length, sizes.length) !== json.length) {
      throw new Error("truncated header json");
    }
    return JSON.parse(json.toString("utf8"));
  } finally {
    closeSync(fd);
  }
}

function asarEntry(header, segments) {
  let node = header;
  for (const segment of segments) {
    node = node?.files?.[segment];
    if (!node) return undefined;
  }
  return node;
}

function readJsonFile(path) {
  return JSON.parse(readFileSync(path, "utf8"));
}

function isDirectRun() {
  const entrypoint = process.argv[1];
  return Boolean(entrypoint) && import.meta.url === pathToFileURL(resolve(entrypoint)).href;
}

if (isDirectRun()) {
  try {
    if (String(process.env.VIBELUTION_DESKTOP_BUILD_MANAGED ?? "") !== "1") {
      throw new Error("Invoke desktop packaging through the Python build owner.");
    }
    const args = parseDesktopPackageArgs(process.argv.slice(2));
    runDesktopPackageBuild(args);
  } catch (error) {
    console.error(error instanceof Error ? error.message : String(error));
    process.exitCode = 1;
  }
}
