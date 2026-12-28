import { homedir } from "node:os";
import { dirname, join } from "node:path";
import type { AssistantBrowser } from "./assistantBrowser.js";
import { closed } from "./browserControlProtocol.js";
import { runPythonJsonBridge } from "../process/pythonJsonBridge.js";

type Match = "match" | "mismatch" | "unknown";
const username = /^[a-z0-9_][a-z0-9_-]{0,49}$/i;
const competitions = new Set(["santa-2026", "squares-in-squares", "playground-series-s6e12"]);

// No general-purpose SDK commands, credentials or response bodies cross IPC.
const probeScript = `
import contextlib,json,os,sys
result = None
try:
    with open(os.devnull,"w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        from kaggle import api
        slug = sys.argv[1]
        (row,) = [v for v in api.competitions_list(search=slug).competitions
                  if v.ref in (slug, "https://www.kaggle.com/competitions/" + slug)]
        result = dict(account=api.get_config_value("username"), entered=row.user_has_entered)
except (Exception,SystemExit):
    pass
print(json.dumps(result))
`;
async function localStatus(slug: string): Promise<unknown> {
  const pythonPath = process.platform === "win32"
    ? join(process.env.APPDATA || join(homedir(), "AppData", "Roaming"), "uv", "tools", "kaggle", "Scripts", "python.exe")
    : join(process.env.XDG_DATA_HOME || join(homedir(), ".local", "share"), "uv", "tools", "kaggle", "bin", "python");
  return JSON.parse(await runPythonJsonBridge({
    pythonPath, cwd: dirname(pythonPath), args: ["-I", "-c", probeScript, slug],
    timeoutMs: 20000, maxBytes: 2048, failureLabel: "Kaggle account check", killPolicy: "child"
  }));
}

// Inspect only the visible, first-party account menu. A closed menu is inconclusive.
const profileScript = String.raw`(() => {
  if (location.origin !== 'https://www.kaggle.com') return null;
  const links = [...document.querySelectorAll('a[href]')].filter(a =>
    a.checkVisibility({visibilityProperty:true,opacityProperty:true}) &&
    /^(my|your) profile$/i.test((a.getAttribute('aria-label') || a.innerText).trim()));
  if (links.length !== 1) return null;
  const u = new URL(links[0].href);
  return u.origin === location.origin && !u.search && !u.hash ? u.pathname.match(/^\/([\w-]{1,50})\/?$/)?.[1] : null;
})()`;
function compare(actual: unknown, expected: string): Match {
  return typeof actual !== "string" || !username.test(actual) ? "unknown"
    : actual.toLowerCase() === expected.toLowerCase() ? "match" : "mismatch";
}
export async function checkKaggle(browser: Pick<AssistantBrowser, "activeWebContents" | "getOperatorState">,
  input: unknown, probe: (slug: string) => Promise<unknown> = localStatus) {
  if (!closed(input, ["operation", "slug", "account"]) || input.operation !== "checkKaggle"
      || typeof input.slug !== "string" || !competitions.has(input.slug)
      || typeof input.account !== "string" || !username.test(input.account)) throw new Error("BROWSER_SOURCE_INVALID");
  const contents = browser.activeWebContents();
  const before = browser.getOperatorState();
  const raw = await probe(input.slug).catch(() => null);
  const valid = closed(raw, ["account", "entered"]) && typeof raw.entered === "boolean";
  const api = valid ? compare(raw.account, input.account) : "unknown";
  let web: Match = "unknown";
  if (contents && !contents.isDestroyed() && !contents.isLoadingMainFrame() &&
      contents.getURL().startsWith("https://www.kaggle.com/")) {
    const observed = await contents.executeJavaScriptInIsolatedWorld(1001, [{ code: profileScript }]).catch(() => null);
    web = compare(observed, input.account);
  }
  const state = browser.getOperatorState();
  if (contents !== browser.activeWebContents() || before.accounts?.activeId !== state.accounts?.activeId ||
      before.activePageId !== state.activePageId) throw new Error("BROWSER_TARGET_UNAVAILABLE");
  return { ...state, kaggle: { web, api, entered: valid && api === "match" ? raw.entered : null,
    checkedAt: new Date().toISOString() } };
}
