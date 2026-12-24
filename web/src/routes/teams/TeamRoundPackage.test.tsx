/** @vitest-environment happy-dom */

import React, { act } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FetchJsonHttpError } from "../../api/client";
import type {
  TeamResearchLedgerExperiment,
  TeamRoundPackageResponse,
} from "../../api/teamResearchLedger";
import { TeamRoundPackage } from "./TeamRoundPackage";

const getTeamResearchRoundPackageMock = vi.hoisted(() => vi.fn());
const isTeamRoundPackageNotFoundErrorMock = vi.hoisted(() => vi.fn());

vi.mock("../../api/teamResearchLedger", () => ({
  getTeamResearchRoundPackage: getTeamResearchRoundPackageMock,
  isTeamRoundPackageNotFoundError: isTeamRoundPackageNotFoundErrorMock,
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const HASH_A = "0123456789abcdef".repeat(4);
const HASH_B = "fedcba9876543210".repeat(4);

const ledgerExperiments: TeamResearchLedgerExperiment[] = [
  { experimentId: "exp-train", title: "训练实验", status: "completed", reviewSummary: "" },
  { experimentId: "exp-eval", title: "推理实验", status: "completed", reviewSummary: "" },
  { experimentId: "exp-missing", title: "未入库实验", status: "completed", reviewSummary: "" },
];

async function waitFor(predicate: () => boolean, timeoutMs = 2_000) {
  const startedAt = Date.now();
  while (!predicate()) {
    if (Date.now() - startedAt > timeoutMs) {
      throw new Error("Timed out waiting for rendered state");
    }
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

async function clickControl(testId: string) {
  const control = host?.querySelector<HTMLElement>(`[data-testid="${testId}"]`);
  expect(control).toBeTruthy();
  await act(async () => {
    control?.click();
    await Promise.resolve();
  });
}

let host: HTMLDivElement | null = null;
let root: Root | null = null;
let queryClient: QueryClient | null = null;

function mount(element: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  queryClient = client;
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  return act(async () => {
    root?.render(<QueryClientProvider client={client}>{element}</QueryClientProvider>);
  });
}

function experimentCard(experimentId: string) {
  return host?.querySelector<HTMLElement>(
    `[data-testid="team-round-package-experiment"][data-experiment-id="${experimentId}"]`,
  ) ?? null;
}

beforeEach(() => {
  getTeamResearchRoundPackageMock.mockReset();
  isTeamRoundPackageNotFoundErrorMock.mockReset();
  isTeamRoundPackageNotFoundErrorMock.mockImplementation(
    (error: unknown) => error instanceof FetchJsonHttpError && error.status === 404,
  );
});

afterEach(() => {
  if (root) {
    act(() => root?.unmount());
  }
  host?.remove();
  queryClient?.clear();
  host = null;
  root = null;
  queryClient = null;
});

describe("TeamRoundPackage", () => {
  it("stays collapsed until clicked, then renders the read-only per-experiment package index", async () => {
    const payload = {
      teamId: "team/alpha",
      roundId: "round/01?x",
      secretPath: "/home/private/raw.log",
      experiments: [
        {
          experimentId: "exp-train",
          mode: "training",
          rawParams: { learningRate: 0.001 },
          entries: [
            {
              kind: "config",
              name: "train.yaml",
              sha256: HASH_A,
              bytes: 2048,
              storage: "local",
              path: "/secret/config/train.yaml",
              logText: "RAW SECRET LOG",
            },
            {
              kind: "checkpoint",
              name: "C:\\secret\\weights.pt",
              sha256: HASH_B,
              bytes: 1536,
              storage: "local",
              rawParams: "temperature=0.7",
            },
            { kind: "metrics", name: "metrics.json", sha256: HASH_A, bytes: 0, storage: "local" },
          ],
        },
        {
          experimentId: "exp-eval",
          mode: "evaluation",
          entries: [
            { kind: "checkpoint", name: "existing-weights.bin", sha256: HASH_B, bytes: 5_242_880, storage: "reference" },
            { kind: "log", name: "eval.log", sha256: "ABC", bytes: null, storage: "local" },
          ],
        },
        {
          experimentId: "exp-extra",
          mode: "training",
          entries: [{
            kind: "receipt",
            name: "/private/receipts/out.json",
            sha256: HASH_A,
            bytes: 15,
            storage: "local",
            body: "receipt secret body",
          }],
        },
      ],
    } as unknown as TeamRoundPackageResponse;
    getTeamResearchRoundPackageMock.mockResolvedValue(payload);

    await mount(
      <TeamRoundPackage
        teamId="team/alpha"
        roundId="round/01?x"
        experiments={ledgerExperiments}
        lang="zh"
      />,
    );

    const toggle = host?.querySelector<HTMLButtonElement>('[data-testid="team-round-package-toggle"]');
    expect(toggle?.textContent).toContain("实验包");
    expect(toggle?.getAttribute("aria-expanded")).toBe("false");
    expect(host?.querySelector('[data-testid="team-round-package-panel"]')).toBeNull();
    expect(getTeamResearchRoundPackageMock).not.toHaveBeenCalled();

    await clickControl("team-round-package-toggle");
    await waitFor(() => getTeamResearchRoundPackageMock.mock.calls.length === 1);
    expect(getTeamResearchRoundPackageMock).toHaveBeenCalledWith(
      "team/alpha",
      "round/01?x",
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );
    await waitFor(() => Boolean(experimentCard("exp-train")));

    expect(host?.textContent).toContain("“引用”条目属于已有资产，不计作本轮产出");
    expect(toggle?.getAttribute("aria-expanded")).toBe("true");
    expect(host?.querySelectorAll('[data-testid="team-round-package-experiment"]')).toHaveLength(4);

    const train = experimentCard("exp-train");
    expect(train?.querySelector('[data-testid="team-round-package-mode"]')?.textContent).toContain("有本轮 checkpoint");
    expect(train?.textContent).toContain("配置");
    expect(train?.textContent).toContain("检查点");
    expect(train?.textContent).toContain("指标");
    expect(train?.textContent).toContain("train.yaml");
    expect(train?.textContent).toContain("weights.pt");
    const trainEntries = train?.querySelectorAll<HTMLElement>('[data-testid="team-round-package-entry"]') ?? [];
    expect(trainEntries).toHaveLength(3);
    expect(trainEntries[0]?.textContent).toContain("产出");
    expect(trainEntries[0]?.querySelector('[data-testid="team-round-package-size"]')?.textContent).toBe("2 KB");
    expect(trainEntries[1]?.querySelector('[data-testid="team-round-package-size"]')?.textContent).toBe("1.5 KB");
    expect(trainEntries[2]?.querySelector('[data-testid="team-round-package-size"]')?.textContent).toBe("0 B");
    const checksumDetails = trainEntries[0]?.querySelector("details");
    expect(checksumDetails?.hasAttribute("open")).toBe(false);
    expect(trainEntries[0]?.querySelector('[data-testid="team-round-package-checksum"]')?.textContent).toBe(HASH_A);

    const evaluation = experimentCard("exp-eval");
    expect(evaluation?.querySelector('[data-testid="team-round-package-mode"]')?.textContent)
      .toBe("仅推理，未训练");
    const evaluationEntries = evaluation?.querySelectorAll<HTMLElement>('[data-testid="team-round-package-entry"]') ?? [];
    expect(evaluationEntries).toHaveLength(2);
    expect(evaluationEntries[0]?.textContent).toContain("引用");
    expect(evaluationEntries[0]?.querySelector('[data-testid="team-round-package-size"]')?.textContent).toBe("5 MB");
    expect(evaluationEntries[1]?.querySelector('[data-testid="team-round-package-checksum-missing"]')?.textContent).toBe("未登记");
    expect(evaluationEntries[1]?.querySelector('[data-testid="team-round-package-size"]')?.textContent).toBe("未登记");

    const missing = experimentCard("exp-missing");
    expect(missing?.querySelector('[data-testid="team-round-package-missing"]')?.textContent).toBe("未登记");
    expect(missing?.textContent).toContain("尚未登记该实验");

    const extra = experimentCard("exp-extra");
    expect(extra?.textContent).toContain("回执");
    expect(extra?.textContent).toContain("out.json");

    const renderedText = host?.textContent ?? "";
    for (const forbidden of [
      "/home/private/raw.log",
      "/secret/config/train.yaml",
      "C:\\secret",
      "/private/receipts",
      "RAW SECRET LOG",
      "receipt secret body",
      "temperature=0.7",
      "learningRate",
      "ABC",
    ]) {
      expect(renderedText).not.toContain(forbidden);
    }
    expect(host?.querySelector("a")).toBeNull();
    for (const button of Array.from(host?.querySelectorAll("button") ?? [])) {
      expect(button.textContent).not.toContain("下载");
    }
  });

  it("does not count referenced training weights as this round's checkpoint output", async () => {
    getTeamResearchRoundPackageMock.mockResolvedValue({
      teamId: "team-alpha",
      roundId: "round-01",
      experiments: [
        {
          experimentId: "exp-train",
          mode: "training",
          entries: [{
            kind: "checkpoint",
            name: "base-weights.pt",
            sha256: HASH_A,
            bytes: 100,
            storage: "reference",
          }],
        },
        { experimentId: "exp-eval", mode: "evaluation", entries: [] },
      ],
    } satisfies TeamRoundPackageResponse);

    await mount(
      <TeamRoundPackage
        teamId="team-alpha"
        roundId="round-01"
        experiments={ledgerExperiments}
        lang="zh"
      />,
    );
    await clickControl("team-round-package-toggle");
    await waitFor(() => Boolean(experimentCard("exp-train")));

    const train = experimentCard("exp-train");
    expect(train?.querySelector('[data-testid="team-round-package-mode"]')?.textContent)
      .toBe("训练 · 无本轮 checkpoint（仅引用）");
    expect(train?.querySelector('[data-testid="team-round-package-storage"]')?.textContent).toBe("引用");
    expect(train?.textContent).not.toContain("产出");

    const evaluation = experimentCard("exp-eval");
    expect(evaluation?.querySelector('[data-testid="team-round-package-mode"]')?.textContent)
      .toBe("仅推理，未训练");
    expect(evaluation?.querySelector('[data-testid="team-round-package-entries-missing"]')?.textContent)
      .toContain("条目未登记");
    expect(experimentCard("exp-missing")?.textContent).toContain("尚未登记该实验");
  });

  it("renders English labels for package controls, modes, kinds and storage", async () => {
    getTeamResearchRoundPackageMock.mockResolvedValue({
      teamId: "team-en",
      roundId: "round-en",
      experiments: [{
        experimentId: "exp-en",
        mode: "evaluation",
        entries: [{
          kind: "config",
          name: "config.toml",
          sha256: HASH_A,
          bytes: 12,
          storage: "reference",
        }],
      }],
    } satisfies TeamRoundPackageResponse);

    await mount(
      <TeamRoundPackage
        teamId="team-en"
        roundId="round-en"
        experiments={[{ experimentId: "exp-en", title: "Eval", status: "completed", reviewSummary: "" }]}
        lang="en"
      />,
    );
    const toggle = host?.querySelector<HTMLButtonElement>('[data-testid="team-round-package-toggle"]');
    expect(toggle?.textContent).toContain("Experiment package");
    await clickControl("team-round-package-toggle");
    await waitFor(() => Boolean(experimentCard("exp-en")));

    const card = experimentCard("exp-en");
    expect(card?.querySelector('[data-testid="team-round-package-mode"]')?.textContent)
      .toBe("Evaluation only · No training");
    expect(card?.textContent).toContain("Config");
    expect(card?.textContent).toContain("Reference");
    expect(host?.textContent).toContain("Read-only index");
    expect(host?.textContent).toContain("do not count as outputs of this round");
  });

  it("shows a generic failure without leaking details and retries on demand", async () => {
    getTeamResearchRoundPackageMock
      .mockRejectedValueOnce(new Error("RAW /home/secret/package.log failure body"))
      .mockResolvedValueOnce({
        teamId: "team-alpha",
        roundId: "round-01",
        experiments: [{
          experimentId: "exp-train",
          mode: "training",
          entries: [],
        }],
      } satisfies TeamRoundPackageResponse);

    await mount(
      <TeamRoundPackage
        teamId="team-alpha"
        roundId="round-01"
        experiments={ledgerExperiments}
        lang="zh"
      />,
    );
    await clickControl("team-round-package-toggle");
    await waitFor(() => Boolean(host?.querySelector('[data-testid="team-round-package-error"]')));

    expect(getTeamResearchRoundPackageMock).toHaveBeenCalledTimes(1);
    expect(host?.textContent).toContain("实验包读取失败");
    expect(host?.textContent).not.toContain("/home/secret");
    expect(host?.textContent).not.toContain("failure body");

    await clickControl("team-round-package-retry");
    await waitFor(() => Boolean(experimentCard("exp-train")));
    expect(getTeamResearchRoundPackageMock).toHaveBeenCalledTimes(2);
    expect(host?.querySelector('[data-testid="team-round-package-error"]')).toBeNull();
  });

  it("treats HTTP 404 as unregistered and does not expose the server message", async () => {
    getTeamResearchRoundPackageMock.mockRejectedValueOnce(new FetchJsonHttpError(
      "not found at /secret/package/path",
      { status: 404, code: "not_found" },
    ));

    await mount(
      <TeamRoundPackage
        teamId="team-alpha"
        roundId="round-01"
        experiments={ledgerExperiments}
        lang="zh"
      />,
    );
    await clickControl("team-round-package-toggle");
    await waitFor(() => Boolean(host?.querySelector('[data-testid="team-round-package-unregistered"]')));

    expect(host?.textContent).toContain("实验包未登记");
    expect(host?.textContent).toContain("尚未入库");
    expect(host?.textContent).not.toContain("/secret/package/path");
    expect(host?.querySelector('[data-testid="team-round-package-retry"]')).toBeNull();
  });
});
