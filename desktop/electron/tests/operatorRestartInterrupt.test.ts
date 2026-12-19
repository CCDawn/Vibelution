import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const testDir = dirname(fileURLToPath(import.meta.url));
const mainSource = readFileSync(resolve(testDir, "../src/main.ts"), "utf8");

describe("operator restart interrupt intent", () => {
  it("promotes a CLI launch-request restart to operator-restart", () => {
    const anchor = mainSource.indexOf(
      'provenance === "operator" && executionOperation === "restart"'
    );
    expect(anchor).toBeGreaterThanOrEqual(0);

    const window = mainSource.slice(anchor, anchor + 700);
    expect(window).toContain('? "operator-restart"');
    expect(window).toContain("effectiveProvenance");
    expect(window).toContain("orchestrateLauncherLifecycle(executionOperation");
    // The upgrade leaves a forensic console.warn trail behind.
    expect(window).toContain("LAUNCH_REQUEST_PROVENANCE_UPGRADE");
  });

  it("keeps operator-restart as the proven interrupt signal", () => {
    expect(mainSource).toContain(
      'interruptActiveWork: provenance === "operator-restart"'
    );
  });

  it("never promotes a forwarded restart", () => {
    const anchor = mainSource.indexOf(
      'provenance === "operator" && executionOperation === "restart"'
    );
    const condition = mainSource.slice(anchor, anchor + 120);
    expect(condition).toContain('provenance === "operator"');
    expect(condition).not.toContain("forwarded");
  });

  it("grants deadline retirement only to genuine operator provenance and excludes deferred-restart fulfilments", () => {
    const anchor = mainSource.indexOf('operatorInitiated: (provenance === "operator" || provenance === "operator-restart") && !deferredRestartIntentId');
    expect(anchor).toBeGreaterThanOrEqual(0);
    const wiring = mainSource.slice(anchor, anchor + 160);
    expect(wiring).toContain('provenance === "operator"');
    expect(wiring).toContain('provenance === "operator-restart"');
    expect(wiring).toContain("!deferredRestartIntentId");
    expect(wiring).not.toContain("forwarded");
    expect(wiring).not.toContain("assistant");
    // The approved desktop-shell shutdown is an operator decision too.
    expect(mainSource).toContain("operatorInitiated: true");
  });

  it("wires assistant runtime maintenance restarts to wait for idle", () => {
    const controlAnchor = mainSource.indexOf("const projectMainControl = createAssistantProjectMainControl(");
    expect(controlAnchor).toBeGreaterThanOrEqual(0);
    const controlBlock = mainSource.slice(controlAnchor, controlAnchor + 1000);
    expect(controlBlock).toContain("operatorConfigPath: desktopLaunchSettings().configPath");
    expect(controlBlock).toContain("listActiveWork: listMainWorkbenchActiveWork");
    const fulfillAnchor = mainSource.indexOf("async function runDeferredRestartFulfillmentOnce");
    const fulfillBody = mainSource.slice(fulfillAnchor, fulfillAnchor + 2500);
    expect(fulfillBody).toContain("!deferredRestartWaitsForIdle(intent.requestedBy)");
  });

  it("threads the deferred restart intent id from the fulfilment pass to the lifecycle queue", () => {
    const fulfillAnchor = mainSource.indexOf("async function runDeferredRestartFulfillmentOnce");
    expect(fulfillAnchor).toBeGreaterThanOrEqual(0);
    const fulfillBody = mainSource.slice(fulfillAnchor, fulfillAnchor + 2500);
    // The submission carries the claimed intent id so a bounce reuses it.
    expect(fulfillBody).toContain("intentId");
    expect(fulfillBody).toContain('interruptActiveWork ? "operator-restart" : "forwarded"');
    // The orchestration entry accepts and forwards the id as its last parameter.
    const lifecycleAnchor = mainSource.indexOf("async function orchestrateLauncherLifecycle(");
    const signature = mainSource.slice(lifecycleAnchor, mainSource.indexOf("): Promise<OrchestratedLifecycleResult>", lifecycleAnchor));
    expect(signature).toContain("deferredRestartIntentId");
    expect(mainSource).toContain("...(deferredRestartIntentId ? { deferredRestartIntentId } : {})");
  });
});
