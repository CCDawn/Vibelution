import { expect, it, vi } from "vitest";
import { checkKaggle } from "../src/browser/kaggleIdentity.js";

const input = { operation: "checkKaggle", account: "Example", slug: "squares-in-squares" };
function fixture(url = "https://www.kaggle.com/competitions/squares-in-squares") {
  const view = { isDestroyed: () => false, isLoadingMainFrame: () => false, getURL: () => url,
    executeJavaScriptInIsolatedWorld: vi.fn().mockResolvedValue("example") };
  const owner = { activeWebContents: () => view, getOperatorState: () => ({ activePageId: "one", accounts: { activeId: "a" } }) };
  return { browser: owner as unknown as Parameters<typeof checkKaggle>[0], view };
}
it("compares both sources, exposing enrollment only for a matching account", async () => {
  const { browser } = fixture();
  const probe = async () => ({account:"EXAMPLE", entered: false});
  expect((await checkKaggle(browser, input, probe)).kaggle).toMatchObject({ web:"match", api:"match", entered:false });
  const mismatch = await checkKaggle(browser, input, async () => ({account:"other",entered:true}));
  expect(mismatch.kaggle).toMatchObject({ web:"match", api:"mismatch", entered:null });
  expect(JSON.stringify(mismatch)).not.toContain("other");
});
it("does not inspect unrelated pages or return SDK diagnostics", async () => {
  const {browser,view} = fixture("https://www.kaggle.com.example.org/");
  const result = await checkKaggle(browser,input,async()=>{throw new Error("private diagnostic");});
  expect(result.kaggle).toMatchObject({web:"unknown",api:"unknown",entered:null});
  expect(view.executeJavaScriptInIsolatedWorld).not.toHaveBeenCalled();
});
it("rejects unexpected controls, unsupported contests and stale targets", async () => {
  const { browser } = fixture();
  const probe = vi.fn().mockResolvedValue(null);
  for (const invalid of [{...input,operation:"submit"},{...input,extra:true},{...input,slug:"unknown"}])
    await expect(checkKaggle(browser,invalid,probe)).rejects.toThrow("BROWSER_SOURCE_INVALID");
  expect(probe).not.toHaveBeenCalled();
  await expect(checkKaggle(browser,input,async()=>{browser.activeWebContents=()=>null; return null;})).rejects.toThrow("BROWSER_TARGET_UNAVAILABLE");
});
