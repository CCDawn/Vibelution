import React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { loadDictionaryDomains } from "./loadDictionaryDomains";
import { useAppI18n } from "./useAppI18n";

function Child({ extra = false }: { extra?: boolean }) {
  const { t, dictionaryReady } = useAppI18n({ domains: extra ? ["chat", "git"] : ["chat"] });
  return <span>{dictionaryReady ? t("sessionStarterHeading") : "loading"}</span>;
}

it("renders the chat subset on its first frame after the workbench loaded its larger set", async () => {
  const client = new QueryClient();
  const render = (extra = false) => renderToStaticMarkup(
    <QueryClientProvider client={client}><Child extra={extra} /></QueryClientProvider>,
  );
  try {
    await loadDictionaryDomains(["chat", "agents", "evolution"]);
    expect(render()).toContain("想先做点什么？");
    expect(render(true)).toContain("loading");
  } finally {
    client.clear();
  }
});
