// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { VuiProvider } from "../../VuiProvider";
import { AgentDenseList, type AgentDenseRow } from "./AgentDenseList";

it("reveals a restored or changed Agent without resetting scroll on refresh", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const reveal = vi.spyOn(HTMLElement.prototype, "scrollIntoView").mockImplementation(() => {});
  const render = (selected: string) => act(async () => {
    const rows = ["Alpha", "Beta"].map((id): AgentDenseRow => ({
      id, name: id, active: id === selected, avatarInitials: id[0], roleLabel: "", roleTone: "",
      modelLabel: "", promptLabel: "", runtimeLabel: "", runtimeTone: "", modes: [],
      issueTone: "ok", issueLabel: "", bulkSelected: false, selectLabel: id,
    }));
    root.render(<VuiProvider><AgentDenseList
      columns={[{ id: "agents", label: "Agents", count: rows.length, rows }]}
      columnLabels={{ agent: "Agent", model: "", prompt: "", runtime: "", modes: "", reminders: "" }}
      onSelectRow={vi.fn()} onToggleBulk={vi.fn()}
    /></VuiProvider>);
  });
  try {
    await render("Beta");
    expect(reveal).toHaveBeenCalledWith({ block: "nearest", inline: "nearest" });
    expect(reveal.mock.contexts[0]?.textContent).toContain("Beta");
    await render("Beta");
    expect(reveal).toHaveBeenCalledTimes(1);
    await render("Alpha");
    expect(reveal).toHaveBeenCalledTimes(2);
    expect(reveal.mock.contexts[1]?.textContent).toContain("Alpha");
  } finally {
    await act(async () => root.unmount());
    host.remove();
    reveal.mockRestore();
    vi.unstubAllGlobals();
  }
});
