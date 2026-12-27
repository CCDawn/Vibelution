/** @vitest-environment happy-dom */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { useAppI18n } from "./useAppI18n";

const { fetchConfigBootstrapMock, loadDictionaryDomainsMock } = vi.hoisted(() => ({
  fetchConfigBootstrapMock: vi.fn(),
  loadDictionaryDomainsMock: vi.fn(),
}));

vi.mock("../api/config", () => ({
  fetchConfigBootstrap: fetchConfigBootstrapMock,
  updateConfigLanguage: vi.fn(),
}));
vi.mock("./loadDictionaryDomains", () => ({
  dictionaryTableForLang: (
    dictionary: { zh: Record<string, string>; en: Record<string, string> },
    lang: "zh" | "en",
  ) => (lang === "en" ? dictionary.en : dictionary.zh),
  loadedDictionaryDomains: () => undefined,
  loadDictionaryDomains: loadDictionaryDomainsMock,
  prefetchDictionaryDomains: vi.fn(),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | undefined;
let client: QueryClient | undefined;
let host: HTMLDivElement | undefined;

function probe() {
  return host?.querySelector<HTMLElement>("[data-i18n-probe]") ?? null;
}

function Probe() {
  const app = useAppI18n({ domains: ["chat"] });
  return (
    <div
      data-i18n-probe="true"
      data-state={app.dictionaryLoadState}
      data-ready={String(app.dictionaryReady)}
      data-lang={app.lang}
      data-heading={app.t("sessionStarterHeading")}
    >
      <button type="button" onClick={() => { void app.retryDictionary(); }}>retry</button>
    </div>
  );
}

async function mountProbe() {
  client = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: Infinity, staleTime: Infinity },
    },
  });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => {
    root!.render(
      <QueryClientProvider client={client!}>
        <Probe />
      </QueryClientProvider>,
    );
  });
}

async function waitForState(state: "loading" | "ready" | "error") {
  await act(async () => {
    await vi.waitFor(
      () => expect(probe()?.dataset.state).toBe(state),
      { timeout: 1500 },
    );
  });
}

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  client?.clear();
  client = undefined;
  host?.remove();
  host = undefined;
  fetchConfigBootstrapMock.mockReset();
  loadDictionaryDomainsMock.mockReset();
});

describe("useAppI18n dictionary load state", () => {
  it("reports failure and recovers on retry with the configured language", async () => {
    fetchConfigBootstrapMock.mockResolvedValue({ language: "en" });
    loadDictionaryDomainsMock
      .mockRejectedValueOnce(new Error("dictionary chunk failed"))
      .mockResolvedValueOnce({
        zh: { sessionStarterHeading: "想先做点什么？" },
        en: { sessionStarterHeading: "What would you like to work on?" },
      });

    await mountProbe();
    await waitForState("error");
    expect(probe()?.dataset.ready).toBe("false");
    expect(probe()?.dataset.lang).toBe("en");

    const retryButton = host!.querySelector<HTMLButtonElement>("button");
    await act(async () => {
      retryButton!.click();
    });
    await waitForState("ready");
    expect(probe()?.dataset.ready).toBe("true");
    expect(probe()?.dataset.heading).toBe("What would you like to work on?");
    expect(loadDictionaryDomainsMock).toHaveBeenCalledTimes(2);
  });

  it("keeps the loading state distinct until dictionary data arrives", async () => {
    fetchConfigBootstrapMock.mockResolvedValue({ language: "zh" });
    let resolveDictionary: ((value: unknown) => void) | undefined;
    loadDictionaryDomainsMock.mockImplementationOnce(
      () => new Promise((resolve) => {
        resolveDictionary = resolve;
      }),
    );

    await mountProbe();
    await waitForState("loading");
    expect(probe()?.dataset.ready).toBe("false");
    expect(probe()?.dataset.heading).toBe("sessionStarterHeading");

    await act(async () => {
      resolveDictionary?.({
        zh: { sessionStarterHeading: "想先做点什么？" },
        en: { sessionStarterHeading: "What would you like to work on?" },
      });
    });
    await waitForState("ready");
    expect(probe()?.dataset.heading).toBe("想先做点什么？");
  });
});
