import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { runInNewContext } from "node:vm";
import ts from "typescript";
import { describe, expect, it, vi } from "vitest";

const source = readFileSync(fileURLToPath(new URL("../src/main.ts", import.meta.url)), "utf8");
const ast = ts.createSourceFile("main.ts", source, ts.ScriptTarget.Latest, true);

function mainFunctions(names: string[], bindings: Record<string, unknown>, setup = "") {
  const functions = ast.statements.filter((node): node is ts.FunctionDeclaration =>
    ts.isFunctionDeclaration(node) && !!node.name && names.includes(node.name.text));
  expect(functions.map(node => node.name!.text).sort()).toEqual([...names].sort());
  const compiled = ts.transpileModule(`${setup}\n${functions.map(node => node.getText(ast)).join("\n")}`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  return runInNewContext(`${compiled}\n({${names.join(",")}})`, bindings);
}

function workerOwner() {
  const scope = { root: "C:/project", python: "C:/Python/python.exe", config: "C:/operator/config.toml" };
  const clients: { input: unknown; invoke: ReturnType<typeof vi.fn>; close: ReturnType<typeof vi.fn> }[] = [];
  const bindings = {
    shutdownApproved: false,
    launcherBootstrap: null,
    LAUNCHER_IPC_HOST_NOT_READY: "LAUNCHER_IPC_HOST_NOT_READY",
    createDesktopPathsForApp: () => ({ workspaceRoot: scope.root }),
    desktopPythonPath: () => scope.python,
    desktopEnvironment: () => ({ VIBELUTION_CONFIG_PATH: scope.config, VIBELUTION_PYTHON_PATH: scope.python }),
    ModelSettingsWorkerClient: class {
      invoke = vi.fn(async payload => ({ ok: true, payload }));
      close = vi.fn(async () => undefined);
      constructor(readonly input: unknown) { clients.push(this); }
    },
  };
  const owner = mainFunctions(["invokeLauncherModelSettings", "closeLauncherModelSettingsWorker"], bindings, `
    let launcherModelSettingsWorker = null;
    let launcherModelSettingsSwitch = Promise.resolve();
  `);
  return { scope, clients, bindings, owner };
}

describe("Launcher model settings main wiring", () => {
  it("connects settings directly to the worker without resolving a platform context", async () => {
    const invokeLauncherModelSettings = vi.fn(async () => ({ ok: true, payload: "local" }));
    const { resolveLauncherIpcHost } = mainFunctions(["resolveLauncherIpcHost"], {
      createLauncherIpcHost: (input: unknown) => input,
      invokeLauncherModelSettings,
      currentLauncherWindowTruth: vi.fn(),
      launcherIpcHost: null,
      launcherBootstrap: null,
    });
    const host = resolveLauncherIpcHost();
    expect(host.invokeModelSettings).toBeTypeOf("function");
    await expect(host.invokeModelSettings({ action: "workspace" })).resolves.toEqual({ ok: true, payload: "local" });
    expect(invokeLauncherModelSettings).toHaveBeenCalledWith({ action: "workspace" });
  });

  it("lazily reuses one config worker with no platform bootstrap", async () => {
    const { owner, clients, scope } = workerOwner();
    expect(clients).toHaveLength(0);
    await Promise.all([
      owner.invokeLauncherModelSettings({ action: "workspace" }),
      owner.invokeLauncherModelSettings({ action: "preview" }),
    ]);
    expect(clients).toHaveLength(1);
    expect(clients[0].input).toEqual({ workspaceRoot: scope.root, pythonPath: scope.python, operatorConfigPath: scope.config,
      env: { VIBELUTION_CONFIG_PATH: scope.config, VIBELUTION_PYTHON_PATH: scope.python } });
    expect(clients[0].invoke).toHaveBeenCalledTimes(2);
    await owner.closeLauncherModelSettingsWorker();
    expect(clients[0].close).toHaveBeenCalledOnce();
  });

  it("drains the old scope before using another config and serializes concurrent requests", async () => {
    const { owner, clients, scope } = workerOwner();
    await owner.invokeLauncherModelSettings({ action: "workspace" });
    let release!: () => void;
    clients[0].close.mockImplementationOnce(() => new Promise<void>(resolve => { release = resolve; }));
    scope.config = "C:/other/config.toml";
    const first = owner.invokeLauncherModelSettings({ action: "workspace" });
    const second = owner.invokeLauncherModelSettings({ action: "preview" });
    await vi.waitFor(() => expect(clients[0].close).toHaveBeenCalledOnce());
    expect(clients).toHaveLength(1);
    release();
    await Promise.all([first, second]);
    expect(clients).toHaveLength(2);
    expect(clients[1].invoke).toHaveBeenCalledTimes(2);
    await owner.closeLauncherModelSettingsWorker();
  });

  it("rejects new requests once shutdown is approved", async () => {
    const { owner, clients, bindings } = workerOwner();
    bindings.shutdownApproved = true;
    await expect(owner.invokeLauncherModelSettings({ action: "workspace" })).resolves.toMatchObject({
      ok: false, error: { code: "LAUNCHER_IPC_HOST_NOT_READY" },
    });
    expect(clients).toHaveLength(0);
  });

  it("publishes a changed scope before admitting a request queued during drain", async () => {
    const { owner, clients, scope } = workerOwner();
    await owner.invokeLauncherModelSettings({ action: "workspace" });
    let release!: () => void;
    clients[0].close.mockImplementationOnce(() => new Promise<void>(resolve => { release = resolve; }));
    const changing = owner.closeLauncherModelSettingsWorker(() => { scope.config = "C:/other/config.toml"; });
    const queuedSave = owner.invokeLauncherModelSettings({ action: "apply" });
    await vi.waitFor(() => expect(clients[0].close).toHaveBeenCalledOnce());
    expect(clients).toHaveLength(1);
    release();
    await Promise.all([changing, queuedSave]);
    expect(clients).toHaveLength(2);
    expect(clients[1].input).toMatchObject({ operatorConfigPath: "C:/other/config.toml" });
    expect(clients[1].invoke).toHaveBeenCalledWith({ action: "apply" });
    await owner.closeLauncherModelSettingsWorker();
  });

  it("does not install a deferred context when shutdown is approved during drain", async () => {
    const { owner, clients, bindings } = workerOwner();
    await owner.invokeLauncherModelSettings({ action: "workspace" });
    let release!: () => void;
    clients[0].close.mockImplementationOnce(() => new Promise<void>(resolve => { release = resolve; }));
    const install = vi.fn();
    const changing = owner.closeLauncherModelSettingsWorker(install);
    await vi.waitFor(() => expect(clients[0].close).toHaveBeenCalledOnce());
    bindings.shutdownApproved = true;
    release();
    await changing;
    expect(install).not.toHaveBeenCalled();
    await expect(owner.invokeLauncherModelSettings({ action: "workspace" })).resolves.toMatchObject({ ok: false });
  });

  it("waits for configuration persistence before the direct shell exit", async () => {
    let release!: () => void;
    const closeLauncherModelSettingsWorker = vi.fn(() => new Promise<void>(resolve => { release = resolve; }));
    const exit = vi.fn();
    const { exitDesktopShellProcess } = mainFunctions(["exitDesktopShellProcess"], {
      stopLauncherAssistant: vi.fn(async () => undefined), closeLauncherModelSettingsWorker, app: { exit },
    });
    const pending = exitDesktopShellProcess();
    await vi.waitFor(() => expect(closeLauncherModelSettingsWorker).toHaveBeenCalledOnce());
    expect(exit).not.toHaveBeenCalled();
    release();
    await pending;
    expect(exit).toHaveBeenCalledWith(0);
  });

  it("holds approved app.quit until the configuration worker drains", async () => {
    const registration = ast.statements.find(node => ts.isExpressionStatement(node)
      && ts.isCallExpression(node.expression)
      && node.expression.expression.getText(ast) === "app.on"
      && node.expression.arguments[0]?.getText(ast) === '"before-quit"');
    expect(registration).toBeDefined();
    const call = (registration as ts.ExpressionStatement).expression as ts.CallExpression;
    const compiled = ts.transpileModule(`const handler = ${call.arguments[1].getText(ast)};`, {
      compilerOptions: { target: ts.ScriptTarget.ES2022 },
    }).outputText;
    let release!: () => void;
    const close = vi.fn(() => new Promise<void>(resolve => { release = resolve; }));
    const quit = vi.fn();
    const handler = runInNewContext(`${compiled}\nhandler`, {
      assistantOnly: false, shutdownApproved: true, launcherAssistantStarting: null,
      launcherModelSettingsExitReady: false, launcherModelSettingsExitPromise: null,
      closeLauncherModelSettingsWorker: close, app: { quit }, console,
    });
    const preventDefault = vi.fn();
    handler({ preventDefault });
    handler({ preventDefault });
    expect(preventDefault).toHaveBeenCalledTimes(2);
    expect(close).toHaveBeenCalledOnce();
    expect(quit).not.toHaveBeenCalled();
    release();
    await vi.waitFor(() => expect(quit).toHaveBeenCalledOnce());
  });
});
