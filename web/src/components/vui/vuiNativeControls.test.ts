import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const sourceRoot = resolve(import.meta.dirname, "../..");
const mainSource = readFileSync(resolve(sourceRoot, "main.tsx"), "utf8");
const appShellSource = readFileSync(resolve(sourceRoot, "app", "AppShell.tsx"), "utf8");
const launcherShellSource = readFileSync(resolve(sourceRoot, "app", "LauncherShell.tsx"), "utf8");
const bridgeSource = readFileSync(resolve(sourceRoot, "design", "vui-native-controls.css"), "utf8");
const tokenSource = readFileSync(resolve(sourceRoot, "design", "tokens.css"), "utf8");

describe("VUI native controls", () => {
  it("loads the native controls baseline after semantic tokens and scopes it to application shells", () => {
    expect(mainSource).toContain("./design/tokens.css");
    expect(mainSource).toContain("./design/vui-native-controls.css");
    expect(mainSource.indexOf("./design/tokens.css")).toBeLessThan(
      mainSource.indexOf("./design/vui-native-controls.css"),
    );

    expect(appShellSource).toContain('data-vui-app="workbench"');
    expect(launcherShellSource).toContain('data-vui-app="launcher"');
  });

  it("keeps native controls thin, quiet, and token-driven while pages migrate to VUI primitives", () => {
    for (const token of [
      "--vui-native-control-height",
      "--vui-native-control-radius",
      "--vui-native-control-border-width",
      "--vui-native-control-border",
      "--vui-native-control-bg",
      "--vui-native-control-bg-hover",
      "--vui-native-control-fg",
      "--vui-native-control-fg-hover",
      "--vui-native-control-shadow-hover",
      "--vui-native-field-bg",
      "--vui-native-field-bg-hover",
      "--vui-native-field-fg",
      "--vui-native-field-placeholder",
      "--vui-native-control-gap",
      "--vui-native-control-font-size",
      "--vui-native-field-font-size",
      "--vui-native-focus-ring",
    ]) {
      expect(bridgeSource).toContain(token);
    }

    expect(bridgeSource).toContain("[data-vui-app]");
    expect(bridgeSource).toContain(':is(button, [role="button"], input, select, textarea)');
    expect(bridgeSource).toContain('[class*="Button"]');
    expect(bridgeSource).toContain('[class*="Action"]');
    expect(bridgeSource).toContain('[class*="Toggle"]');
    expect(bridgeSource).toContain('[class*="Tab"]');
    expect(bridgeSource).toContain('[class*="Icon"]');
    expect(bridgeSource).toContain("display: inline-flex");
    expect(bridgeSource).toContain("padding-inline: var(--vui-native-control-padding-x)");
    expect(bridgeSource).toContain("--vui-native-control-font-size: var(--vui-type-control-size)");
    expect(bridgeSource).toContain("--vui-native-field-font-size: var(--vui-type-control-size)");
    expect(tokenSource).toContain("--vui-type-control-size: var(--vui-font-micro-13)");
    expect(bridgeSource).toContain('input:not([type="checkbox"]):not([type="radio"]):not([type="range"])');
    expect(bridgeSource).toContain('input[type="checkbox"]');
    expect(bridgeSource).toContain("accent-color: var(--accent-cool)");
    expect(bridgeSource).toContain("select");
    expect(bridgeSource).toContain("textarea");
    expect(bridgeSource).toContain("box-shadow: none");
    expect(bridgeSource).toContain("background-color: var(--vui-native-control-bg-hover)");
    expect(bridgeSource).toContain("box-shadow: var(--vui-native-control-shadow-hover)");
    expect(bridgeSource).not.toContain("--vui-native-control-border-hover: var(--border-strong)");
    expect(bridgeSource).not.toContain("--vui-native-control-bg-hover: var(--vui-control-muted-hover)");
    expect(bridgeSource).not.toContain("border-width: 2px");
    expect(bridgeSource).not.toContain("width: 100%");
  });

  it("excludes role=switch and shadcn renderer inputs from native checkbox/radio sizing", () => {
    const checkboxRadioRule = bridgeSource.match(
      /\[data-vui-app\]\s*:is\(input\[type="checkbox"\],\s*input\[type="radio"\]\)[^{]*/,
    )?.[0];
    expect(checkboxRadioRule).toBeTruthy();
    expect(checkboxRadioRule).toContain(':not([role="switch"])');
    expect(checkboxRadioRule).toContain(':not([data-renderer])');
    expect(checkboxRadioRule).toContain(':not([data-renderer="shadcn"] input)');
  });

  it("keeps the native controls baseline free of raw color fallbacks outside the token source", () => {
    expect(bridgeSource).not.toMatch(/#[0-9a-fA-F]{3,8}/);
    expect(bridgeSource).not.toMatch(/rgba?\(/);
  });
});
