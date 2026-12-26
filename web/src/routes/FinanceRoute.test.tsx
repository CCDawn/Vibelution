// @vitest-environment happy-dom
import React, { act } from "react";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createFinancialAssistant, listFinancialAssistants, type FinancialAssistant } from "../api/financialAssistant";
import { FinanceRoute } from "./FinanceRoute";
import { FinancialAssistantChatNote } from "./finance/FinancialAssistantChatNote";
import { deleteChatSession, fetchSessionDetail, createChatSession, querySessions } from "../api/chat";
import { listKnowledgeItems } from "../api/knowledge";
import { useFinancialResearchSessionBridge } from "./finance/FinancialResearchBridge";
import type { SessionDetail, SessionLlmModelOption, SessionModelSelection, SessionQueryResponse } from "../api/types";
import { fetchFinancialStock, searchFinancialStocks } from "../api/financialMarket";
import { listArchivedChatSessions, unarchiveChatSession } from "../api/sessionArchive";
import { fetchFinancialReportText } from "../api/financialReports";
import { fetchFinancialReflection } from "../api/financialEvaluation";
import { resetSessionDeleteTombstonesForTests } from "./sessionDeleteTombstone";
import { queryKeys } from "../api/queryKeys";
import { FetchJsonHttpError } from "../api/client";

const nativeSubmit = vi.fn();
let nativeMessages: SessionDetail["messages"] = [];
let nativeTitle = "原生研究";
let modelContextWindow = 128_000;
let modelOptionsError: Error | null = null;
let shellLang: "zh" | "en" = "zh";
let nativeStatus = "idle";
let nativeBusy = false;
let nativeStopping = false;
let nativeTerminalReason = "";
let nativeLastTurnStatus = "";
const researchModel: SessionLlmModelOption = { modelId: "research", modelRef: "provider/research", model: "research", label: "研究模型", providerId: "provider", providerLabel: "Provider", providerKind: "openai", apiKeyConfigured: true, missingApiKey: false, supportsReasoningEffort: true, reasoningEffortValues: ["low", "medium", "high"], reasoningEffortOptions: [], defaultReasoningEffort: "medium", isDefault: true };

const unboundModelOptionsDetail = "当前会话的 Agent 尚未绑定对话模型。";
function unboundModelOptionsError() {
  return new FetchJsonHttpError(unboundModelOptionsDetail, {
    status: 422,
    details: { detail: unboundModelOptionsDetail },
  });
}
function rejectedModelOptionsError(detail: string) {
  return new FetchJsonHttpError(detail, { status: 422, details: { detail } });
}
vi.mock("../api/financialAssistant", () => ({ createFinancialAssistant: vi.fn(), listFinancialAssistants: vi.fn() }));
vi.mock("../api/financialBacktests", async original => ({ ...await original<typeof import("../api/financialBacktests")>(), fetchAIBacktests: vi.fn(async () => ({ items: [], nextCursor: null })) }));
vi.mock("../api/chat", () => ({ deleteChatSession: vi.fn(), fetchSessionDetail: vi.fn(), createChatSession: vi.fn(), querySessions: vi.fn() }));
vi.mock("../api/financialMarket", async (original) => ({ ...await original<typeof import("../api/financialMarket")>(), fetchFinancialStock: vi.fn(), searchFinancialStocks: vi.fn() }));
vi.mock("../api/knowledge", () => ({ listKnowledgeItems: vi.fn(), fetchKnowledgeTrace: vi.fn() }));
vi.mock("../api/financialPreferences", async (original) => ({
  ...await original<typeof import("../api/financialPreferences")>(),
  fetchFinancialWorkspace: vi.fn(async (agentId: string) => ({ schemaVersion: 1, agentId, revision: 0, updatedAt: "", selectedStock: null, watchlist: [], profiles: [], manualPositions: [], reviewCases: [] })),
  updateFinancialWorkspace: vi.fn(async (agentId: string, revision: number, patch: object) => ({ schemaVersion: 1, agentId, revision: revision + 1, updatedAt: "", selectedStock: null, watchlist: [], profiles: [], manualPositions: [], reviewCases: [], ...patch })),
}));
vi.mock("../api/financialReports", async (original) => ({ ...await original<typeof import("../api/financialReports")>(), fetchFinancialReportText: vi.fn(), fetchFinancialReports: vi.fn(async () => ({ items: [], nextCursor: "", totalEstimate: 0 })) }));
vi.mock("../api/financialEvaluation", async (original) => ({ ...await original<typeof import("../api/financialEvaluation")>(), fetchFinancialReflection: vi.fn() }));
vi.mock("./finance/FinanceDashboard", () => ({ FinanceDashboard: () => <div>市场概览</div> }));
vi.mock("./finance/FinancePaperTrading", () => ({ FinancePaperTrading: () => <div>模拟账户</div> }));
vi.mock("../api/sessionArchive", () => ({ unarchiveChatSession: vi.fn(), archiveChatSession: vi.fn(), listArchivedChatSessions: vi.fn() }));
vi.mock("../app/userActionTelemetry", () => ({ postUserActionObservation: vi.fn() }));
vi.mock("./finance/FinancePortfolioResearch", () => ({ FinancePortfolioResearch: ({ onResearchPrompt }: { onResearchPrompt: (text: string) => void }) => <button onClick={() => onResearchPrompt("请对以下模拟持仓做组合诊断。")}>生成组合诊断草稿</button> }));
vi.mock("./ChatCodingRoute", () => ({ ChatCodingRoute: () => {
  const id = new URLSearchParams(useLocation().search).get("session") || "";
  const modelOptionsQuery = useQuery({
    queryKey: queryKeys.sessionLlmOptions(id),
    queryFn: async (): Promise<never> => { throw modelOptionsError ?? new Error("model options unavailable"); },
    enabled: Boolean(id) && Boolean(modelOptionsError),
    retry: false,
  });
  const [draft, setDraft] = React.useState("");
  const [selection, setSelection] = React.useState<SessionModelSelection | null>(null);
  const onSelectionChange = React.useCallback((_id: string, next: SessionModelSelection | null) => setSelection(next), []);
  const options = React.useMemo(() => ({ sessionId: id, currentModelId: researchModel.modelRef, currentReasoningEffort: "medium", model: { ...researchModel, contextWindow: modelContextWindow, runtimeSelectable: true, providerHealthy: true }, choices: [{ ...researchModel, contextWindow: modelContextWindow, runtimeSelectable: true, providerHealthy: true }] }), [id]);
  useFinancialResearchSessionBridge({
    sessionId: id, agentId: "finance-a", title: nativeTitle, status: nativeStatus, busy: nativeBusy, stopping: nativeStopping,
    terminalReason: nativeTerminalReason, lastTurnStatus: nativeLastTurnStatus,
    messages: nativeMessages,
    sessionLlmOptions: options, sessionLlmOptionsError: modelOptionsQuery.isError, turnModelSelection: selection, onTurnModelSelectionChange: onSelectionChange,
    onComposerChange: setDraft, onFocusComposer: () => {},
    composerValue: draft, onSubmit: () => nativeSubmit(draft),
  });
  return <div>finance-workspace<textarea aria-label="native draft" value={draft} onChange={(event) => setDraft(event.target.value)} /></div>;
} }));
vi.mock("../i18n/useShellI18n", () => ({ useShellI18n: () => ({ lang: shellLang }) }));
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let container: HTMLDivElement; let root: Root; let client: QueryClient;
const row: FinancialAssistant = {
  agentId: "finance-a", agentCode: "A001", displayName: "炒股智能体", status: "active",
  setupStatus: "ready", directSessionId: "native-session", knowledgeBaseId: "agent:finance-a:reports",
  knowledgeReadable: true, modelStatus: "configured_unverified", reportStatus: "not_configured",
  newsDelegationStatus: "disabled", marketDataStatus: "not_connected", privateLedgerStatus: "not_implemented",
  tradingEnabled: false,
};
function LocationEcho() {
  const location = useLocation();
  return <output>{location.pathname}{location.search}</output>;
}
beforeEach(() => {
  vi.resetAllMocks();
  resetSessionDeleteTombstonesForTests();
  nativeMessages = [];
  nativeTitle = "原生研究";
  modelContextWindow = 128_000;
  modelOptionsError = null;
  shellLang = "zh";
  nativeStatus = "idle";
  nativeBusy = false;
  nativeStopping = false;
  nativeTerminalReason = "";
  nativeLastTurnStatus = "";
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  vi.mocked(listFinancialAssistants).mockResolvedValue([row]);
  vi.mocked(listKnowledgeItems).mockResolvedValue({ items: [] });
  vi.mocked(fetchSessionDetail).mockImplementation(async (id) => nativeSession(id));
  vi.mocked(querySessions).mockResolvedValue({ items: [nativeSession("native-session"), { ...nativeSession("history-session"), title: "年度研究" }], nextCursor: "" } as SessionQueryResponse);
  vi.mocked(createChatSession).mockResolvedValue(nativeSession("new-session"));
  vi.mocked(fetchFinancialStock).mockRejectedValue(new Error("行情暂不可用"));
  vi.mocked(fetchFinancialReflection).mockResolvedValue({ items: [] });
  vi.mocked(searchFinancialStocks).mockResolvedValue([{ symbol: "sh600519", ticker: "600519", name: "贵州茅台", market: "上交所" }]);
});
afterEach(async () => { await act(async () => root.unmount()); client.clear(); container.remove(); vi.clearAllMocks(); });
async function render(path = "/finance") {
  await act(async () => root.render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <LocationEcho />
        <Routes><Route path="/finance" element={<FinanceRoute />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  ));
  await settle();
  await settle();
}
async function settle() { await act(async () => new Promise((resolve) => setTimeout(resolve, 20))); }
function button(label: string) { return [...document.querySelectorAll("button")].find((item) => item.textContent?.includes(label) || item.getAttribute("aria-label") === (label === "新研究" ? "追加研究" : label)); }
function linkQuery(link: HTMLAnchorElement | null | undefined) {
  return new URLSearchParams((link?.getAttribute("href") ?? "").split("?")[1] ?? "");
}
async function chooseTab(label: string) {
  const tab = [...container.querySelectorAll<HTMLElement>('[role="tab"]')].find(item => item.textContent === label);
  if (tab) await act(async () => tab.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, button: 0 })));
  else await act(async () => button(label)!.click());
}
async function chooseGroup(label: string) {
  const first = { 研究: "股票研究", 行情: "自选行情", 资产: "模拟账户", 资料: "报告中心" }[label];
  await act(async () => button(first || label)!.click());
}
async function openSessionManager() { await act(async () => container.querySelector<HTMLButtonElement>('button[aria-label="全部会话"]')!.click()); await settle(); }
async function openResearchSettings() {
  await act(async () => container.querySelector<HTMLButtonElement>('button[aria-label="股票资料与研究设置"]')!.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })));
  await act(async () => [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find(item => item.textContent?.includes("股票概览与研究设置"))!.click());
}
function nativeSession(id: string): SessionDetail {
  return { id, agentId: "finance-a", title: "原生研究", status: "idle", taskSummary: "", lastActive: "", updatedAt: "", currentPhase: "", messages: [], defaultFileContext: "", previewTabs: [], activePreviewPath: "", changedFiles: [], readFiles: [] };
}
function stageResearchMessages(): SessionDetail["messages"] {
  return [
    { role: "user", id: "stage-request", timestamp: "", content: "请核对贵州茅台的公开资料。" },
    { role: "assistant", id: "stage-answer", turnId: "stage-turn", status: "completed", timestamp: "", turnItems: [
      { type: "agent_message", phase: "final_answer", status: "completed", text: "已核实：当前会话有一项阶段性证据。" },
    ] },
  ];
}
async function input(label: string, value: string) {
  const field = document.querySelector<HTMLInputElement>(`input[aria-label="${label}"]`)!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, value);
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

describe("financial assistant page", () => {
  it("refreshes lessons at launch and excludes a lesson revoked after the page loaded", async () => {
    vi.mocked(fetchFinancialReflection).mockResolvedValue({ items: [{ id: "old-lesson", text: "已作废的复盘结论", createdAt: "2026-01-01T00:00:00Z", refs: [] }] });
    await render("/finance?session=native-session&finance_tab=overview");
    vi.mocked(fetchFinancialReflection).mockResolvedValue({ items: [] });
    const readsBefore = vi.mocked(fetchFinancialReflection).mock.calls.length;
    await act(async () => { button("开始研究")!.click(); button("开始研究")!.click(); });
    await settle();
    expect(fetchFinancialReflection).toHaveBeenCalledTimes(readsBefore + 1);
    expect(nativeSubmit).toHaveBeenCalledTimes(1);
    expect(nativeSubmit.mock.calls[0][0]).not.toContain("已作废的复盘结论");
  });
  it("does not submit cached lessons if the fresh launch read fails", async () => {
    await render("/finance?session=native-session&finance_tab=overview");
    vi.mocked(fetchFinancialReflection).mockRejectedValue(new Error("fresh reflection unavailable"));
    await act(async () => button("开始研究")!.click());
    await settle();
    expect(nativeSubmit).not.toHaveBeenCalled();
    expect(createChatSession).not.toHaveBeenCalled();
    expect(container.textContent).toContain("fresh reflection unavailable");
    vi.mocked(fetchFinancialReflection).mockResolvedValue({ items: [] });
    await act(async () => button("开始研究")!.click());
    await settle();
    expect(nativeSubmit).toHaveBeenCalledTimes(1);
  });
  it("abandons a pending lesson read when research parameters change", async () => {
    await render("/finance?session=native-session&finance_tab=overview");
    let resolve!: (value: { items: [] }) => void;
    vi.mocked(fetchFinancialReflection).mockImplementationOnce(() => new Promise(done => { resolve = done; }));
    await act(async () => button("开始研究")!.click());
    await input("报告期", "changed-while-loading");
    await act(async () => resolve({ items: [] }));
    await settle();
    expect(nativeSubmit).not.toHaveBeenCalled();
    expect(createChatSession).not.toHaveBeenCalled();
  });
  it("includes confirmed lessons in the native research request", async () => {
    vi.mocked(fetchFinancialReflection).mockResolvedValue({ items: [{ id: "lesson-a", text: "判断方向前补充可核验依据", createdAt: "2026-01-01T00:00:00Z", refs: [{ type: "item", id: "validation-a" }] }] });
    await render("/finance?session=native-session&finance_tab=overview");
    await act(async () => { button("开始研究")!.click(); });
    await settle();
    expect(nativeSubmit).toHaveBeenCalledTimes(1);
    expect(nativeSubmit.mock.calls[0][0]).toContain("判断方向前补充可核验依据");
    expect(nativeSubmit.mock.calls[0][0]).toContain("validation-a");
  });
  it("blocks stock research and offers retry when lesson context cannot be read", async () => {
    vi.mocked(fetchFinancialReflection).mockRejectedValue(new Error("context unavailable"));
    await render("/finance?session=native-session&finance_tab=overview");
    expect(container.textContent).toContain("复盘参考读取失败");
    expect(button("开始研究")?.disabled).toBe(true);
    expect(nativeSubmit).not.toHaveBeenCalled();
    vi.mocked(fetchFinancialReflection).mockResolvedValue({ items: [] });
    await act(async () => { button("重试")!.click(); });
    await settle();
    expect(button("开始研究")?.disabled).toBe(false);
  });
  it("prepares research without creating a blank session, then starts once through native submission", async () => {
    await render("/finance?session=native-session");
    const nativeDraft = container.querySelector('textarea[aria-label="native draft"]');
    await act(async () => { button("新研究")!.click(); button("新研究")!.click(); });
    await settle();
    expect(createChatSession).not.toHaveBeenCalled();
    expect(nativeSubmit).not.toHaveBeenCalled();
    expect(container.querySelector('[aria-label="公司或股票代码"]')).not.toBeNull();
    expect(container.querySelector('[aria-label="研究设置"]')).not.toBeNull();
    expect(container.querySelector('textarea[aria-label="native draft"]')).toBe(nativeDraft);
    const query = new URLSearchParams(container.querySelector("output")!.textContent!.split("?")[1]);
    expect(query.get("session")).toBe("native-session");
    expect(query.get("finance_prepare")).toBe("1");
    await input("报告期", "2025FY");
    await act(async () => { button("开始研究")!.click(); button("开始研究")!.click(); });
    await settle(); await settle();
    expect(createChatSession).not.toHaveBeenCalled();
    expect(nativeSubmit).toHaveBeenCalledTimes(1);
    expect(nativeSubmit.mock.calls[0][0]).toContain("报告期 2025FY");
    expect(container.querySelector("output")?.textContent).toBe("/finance?session=native-session");
  });

  it("loads report deep links and replaces old research progress with current context", async () => {
    await render("/finance?session=native-session&finance_area=reports");
    expect(container.querySelector('[aria-label="研究记录范围"] [aria-selected="true"]')?.textContent).toBe("已完成报告");
    expect(container.textContent).toContain("已扫描范围内没有匹配报告");
    expect(button("打开研究对话")).toBeUndefined();
    await chooseGroup("行情");
    expect(container.querySelector('[aria-label="当前股票"]')?.textContent).toContain("贵州茅台");
    expect(button("打开研究对话")).toBeUndefined();
    expect(container.querySelector("output")?.textContent).toContain("finance_area=watchlist");
  });

  it("does not replace the prepared stock with a previous session's research subject on reload", async () => {
    nativeMessages = [{ role: "user", id: "existing", content: "请研究 腾讯控股（00700，港交所），分析日期 2026-10-05，重点检查财报、盈利质量与现金流。", timestamp: "" }];
    await render("/finance?session=native-session&finance_tab=overview&finance_prepare=1");
    expect(container.querySelector('[aria-label="当前股票"]')?.textContent).toContain("贵州茅台");
    expect(container.querySelector('[aria-label="当前股票"]')?.textContent).not.toContain("腾讯控股");
    expect(createChatSession).not.toHaveBeenCalled();
  });
  it("restores a topic report deep link without showing an unrelated selected stock", async () => {
    nativeTitle = "主题 · 平安银行公开行情验收";
    nativeMessages = [
      { role: "user", id: "u", timestamp: "", content: "请对以下主题开展投资研究：平安银行公开行情验收" },
      { role: "assistant", id: "a", turnId: "topic-turn", timestamp: "2026-10-07T06:40:00Z", status: "completed", turnItems: [{ type: "agent_message", phase: "final_answer", status: "completed", text: "## 结论\n报价没有这一项/股" }] },
    ] as never;
    vi.mocked(fetchFinancialReportText).mockResolvedValue("## 结论\n平安银行（sz000001）最新公开报价11.57元/股");
    await render("/finance?session=native-session&finance_tab=report");
    await settle();
    expect(container.querySelector("[data-finance-report-body]")?.textContent).toContain("11.57元/股");
    expect(container.querySelector('[aria-label="当前研究主题"]')?.textContent).toContain(nativeTitle);
    expect(container.querySelector('[aria-label="当前股票"]')).toBeNull();
    expect(createChatSession).not.toHaveBeenCalled();
    expect(nativeSubmit).not.toHaveBeenCalled();
  });
  it("keeps a retitled topic session topical on the report tab instead of the default stock", async () => {
    // Auto-generated titles drop the legacy "主题 ·" prefix; the persisted
    // research request must still keep the topic face on the report tab.
    nativeTitle = "主题智能选股";
    nativeMessages = [
      { role: "user", id: "u", timestamp: "", content: "请对以下主题开展投资研究：智能选股。分析日期 2026-10-19。生成完整研究报告。\n\n请围绕全市场基本面与事件驱动筛选候选。" },
      { role: "assistant", id: "a", turnId: "topic-turn", timestamp: "2026-10-19T07:26:37Z", status: "completed", turnItems: [{ type: "reasoning", id: "r", itemId: "r", status: "completed", text: "仍在收集证据" }] },
    ] as never;
    await render("/finance?session=native-session&finance_tab=overview");
    expect(container.querySelector('[aria-label="当前研究主题"]')).toBeNull();
    const openReport = [...container.querySelectorAll("button")].find(item => item.textContent?.trim() === "报告");
    expect(openReport).toBeTruthy();
    await act(async () => { openReport!.click(); openReport!.click(); });
    await settle();
    expect(container.textContent).toContain("本主题尚无报告");
    expect(container.textContent).not.toContain("这只股票还没有研究报告");
    expect(container.textContent).not.toContain("贵州茅台");
    expect(container.querySelector('[aria-label="当前研究主题"]')?.textContent).toContain("主题智能选股");
    expect(container.querySelector('[aria-label="当前股票"]')).toBeNull();
    expect(createChatSession).not.toHaveBeenCalled();
    expect(nativeSubmit).not.toHaveBeenCalled();
  });
  it("opens a team summary report for its own stock instead of the last selected stock", async () => {
    nativeTitle = "股票研究汇总 · SZ000001";
    nativeMessages = [
      { role: "user", id: "u", timestamp: "", content: "你是主助手的股票研究汇总角色。请综合股票 sz000001 的多分析师研究。研究日期：2026-10-07；观察周期：近30天。\n引用资料中另有600519。" },
      { role: "assistant", id: "a", turnId: "team-turn", timestamp: "2026-10-07T06:40:00Z", status: "completed", turnItems: [{ type: "agent_message", phase: "final_answer", status: "completed", text: "## 结论\n平安银行资料不足。" }] },
    ] as never;
    vi.mocked(fetchFinancialReportText).mockResolvedValue("## 结论\n平安银行资料不足。");
    await render("/finance?session=native-session&finance_tab=report");
    await settle();
    expect(container.querySelector('[aria-label="当前股票"]')?.textContent).toContain("000001");
    expect(container.querySelector('[aria-label="当前股票"]')?.textContent).not.toContain("600519");
    expect(container.querySelector("[data-finance-report-body]")?.textContent).toContain("平安银行资料不足");
    expect(createChatSession).not.toHaveBeenCalled();
    expect(nativeSubmit).not.toHaveBeenCalled();
  });
  it("opens the native conversation first and retains all grouped workspace views", async () => {
    await render("/finance?session=native-session");
    const draft = container.querySelector('textarea[aria-label="native draft"]');
    expect(draft?.closest('[data-finance-native-conversation]')).not.toBeNull();
    expect(draft?.closest('[data-vui="split-aside"]')).not.toBeNull();
    expect(container.querySelector('[aria-label="公司或股票代码"]')).toBeNull();
    expect(container.querySelector('[data-finance-session-scroll]')).toBeNull();
    expect(container.querySelector('[data-finance-desktop-sessions]')).not.toBeNull();
    const views = (label: string) => [...container.querySelectorAll('nav[aria-label="股票智能体功能"] section')].find(group => group.querySelector('div')?.textContent === label)?.querySelectorAll('button');
    const labels = (label: string) => [...(views(label) ?? [])].map(button => button.textContent);
    expect(labels("研究")).toEqual(["股票研究", "主题研究", "分析员协作", "研究任务", "总览"]);
    await chooseGroup("行情");
    expect(labels("行情")).toEqual(["自选行情", "股票筛选"]);
    expect(container.querySelector('[aria-label="公司或股票代码"]')).not.toBeNull();
    await chooseGroup("资产");
    expect(labels("资产")).toEqual(["模拟账户", "组合研究", "历史回测", "交易复盘"]);
    await chooseGroup("资料");
    expect(labels("资料")).toEqual(["报告中心", "研究记忆", "技能中心", "学习中心"]);
    await chooseGroup("研究");
    expect(container.querySelector('textarea[aria-label="native draft"]')).toBe(draft);
    expect(createChatSession).not.toHaveBeenCalled();
    expect(nativeSubmit).not.toHaveBeenCalled();
  });

  it("searches native session bodies and retains the keyword for sidebar pagination", async () => {
    vi.mocked(querySessions).mockImplementation(async (params) => params?.q ? {
      items: [{ ...nativeSession(params.cursor ? "next-match" : "body-match"), title: params.cursor ? "后续记录" : "经营质量", updatedAt: "2026-10-05T13:49:11" }], nextCursor: params.cursor ? "" : "next-page",
    } as SessionQueryResponse : { items: [nativeSession("native-session")], nextCursor: "" } as SessionQueryResponse);
    await render("/finance?session=native-session");
    await openSessionManager();
    await input("搜索研究会话", "正文关键词");
    await act(async () => new Promise(resolve => setTimeout(resolve, 280)));
    await settle();
    const list = document.querySelector('[data-finance-session-scroll]')!;
    expect(list.textContent).toContain("经营质量");
    await act(async () => button("更多会话")!.click());
    await settle();
    expect(list.textContent).toContain("后续记录");
    expect(querySessions).toHaveBeenCalledWith(expect.objectContaining({ agentId: "finance-a", q: "正文关键词", cursor: "next-page" }), expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(container.querySelector("output")?.textContent).toBe("/finance?session=native-session");
  });

  it("reopens an empty direct binding on the same assistant after native deletion", async () => {
    vi.mocked(listFinancialAssistants).mockResolvedValue([{ ...row, setupStatus: "session_missing", directSessionId: "" }]);
    vi.mocked(createFinancialAssistant).mockResolvedValue({ created: false, assistant: row });
    await render();
    expect(createFinancialAssistant).toHaveBeenCalledTimes(1);
    expect(container.querySelector("output")?.textContent).toBe("/finance?session=native-session");
    expect(container.textContent).toContain("finance-workspace");
  });
  it("keeps deletion mounted until the last direct session replacement is selected", async () => {
    await render("/finance?session=native-session");
    const repaired = { ...row, directSessionId: "replacement-direct" };
    vi.mocked(listFinancialAssistants).mockResolvedValueOnce([{ ...row, setupStatus: "session_missing", directSessionId: "" }]).mockResolvedValue([repaired]);
    vi.mocked(querySessions).mockResolvedValue({ items: [nativeSession("replacement-direct")], nextCursor: "" } as SessionQueryResponse);
    vi.mocked(deleteChatSession).mockResolvedValue({ deleted: true, deletedSessionId: "native-session", nextActiveSessionId: "foreign-agent-session" });
    let finish!: (value: Awaited<ReturnType<typeof createFinancialAssistant>>) => void;
    vi.mocked(createFinancialAssistant).mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    await act(async () => container.querySelector('[aria-label="管理研究：原生研究"]')!.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, button: 0, ctrlKey: false })));
    await act(async () => [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find((item) => item.textContent === "删除研究")!.click());
    await act(async () => [...document.querySelectorAll<HTMLButtonElement>('[role="dialog"] button')].find((item) => item.textContent === "删除研究")!.click());
    await settle();
    expect(createFinancialAssistant).toHaveBeenCalledTimes(1);
    await act(async () => finish({ created: false, assistant: repaired }));
    await settle();
    expect(container.querySelector("output")?.textContent).toBe("/finance?session=replacement-direct");
    expect(container.textContent).toContain("finance-workspace");
  });
  it("opens an archived direct session without restoring it or cloning the assistant", async () => {
    vi.mocked(listFinancialAssistants).mockResolvedValue([{ ...row, directSessionArchived: true }]);
    await render("/finance?session=native-session");
    expect(container.textContent).toContain("finance-workspace");
    expect(container.textContent).not.toContain("这条研究已归档");
    expect(container.textContent).not.toContain("金融助手已归档");
    expect(createFinancialAssistant).not.toHaveBeenCalled();
    expect(unarchiveChatSession).not.toHaveBeenCalled();
    expect(createChatSession).not.toHaveBeenCalled();
  });
  it("opens an archived research owned by this assistant", async () => {
    vi.mocked(fetchSessionDetail).mockResolvedValue({
      ...nativeSession("archived-research"),
      hiddenFromIndex: true,
      archiveState: { status: "archived", source: "session_archive" },
    });
    await render("/finance?session=archived-research");
    expect(container.textContent).toContain("finance-workspace");
    expect(container.textContent).not.toContain("不属于这个金融助手");
    expect(container.textContent).not.toContain("这条研究已归档");
    expect(unarchiveChatSession).not.toHaveBeenCalled();
    expect(createFinancialAssistant).not.toHaveBeenCalled();
  });
  it("blocks topic execution when the assistant model has no valid context window", async () => {
    modelContextWindow = 0;
    await render("/finance?session=native-session");
    await chooseTab("主题研究");
    expect(container.textContent).toContain("研究模型暂不可用");
    const modelSettingsLink = [...container.querySelectorAll<HTMLAnchorElement>("a")]
      .find((link) => link.textContent?.includes("检查助手配置"));
    const modelSettingsQuery = linkQuery(modelSettingsLink);
    expect(modelSettingsQuery.get("pane")).toBe("config");
    expect(modelSettingsQuery.get("agent")).toBe("finance-a");
    expect(modelSettingsQuery.get("configSection")).toBe("models");
    expect(modelSettingsQuery.get("returnTo")).toBe(container.querySelector("output")?.textContent);
    expect(modelSettingsQuery.get("returnLabel")).toBe("炒股智能体");
    expect(button("开始主题研究")?.disabled).toBe(true);
    await act(async () => button("开始主题研究")!.click());
    expect(createChatSession).not.toHaveBeenCalled();
    expect(nativeSubmit).not.toHaveBeenCalled();
  });

  it("keeps native research warnings out of the independently gated AI backtest workspace", async () => {
    modelContextWindow = 0;
    await render("/finance?session=native-session&finance_area=review&finance_reviewTab=backtest");
    expect(container.textContent).not.toContain("研究模型暂不可用");
    expect(button("检查数据与预算")?.disabled).toBe(false);
    expect(nativeSubmit).not.toHaveBeenCalled();
  });

  it.each(["/finance?session=native-session&finance_area=screen", "/finance?session=native-session"])("retries model-options only for a real connection failure in %s", async (path) => {
    modelOptionsError = new TypeError("Failed to fetch");
    const invalidate = vi.spyOn(client, "invalidateQueries");
    await render(path);

    expect(container.textContent).toContain("模型选项读取失败");
    expect(container.textContent).not.toContain("请检查助手默认模型");
    expect(container.textContent).toContain("无法从服务端读取模型选项，请重试。");
    await act(async () => button("重试读取")!.click());
    expect(invalidate).toHaveBeenCalledWith({ queryKey: queryKeys.sessionLlmOptions("native-session"), exact: true });
    expect(createChatSession).not.toHaveBeenCalled();
    expect(nativeSubmit).not.toHaveBeenCalled();
  });

  it.each(["/finance?session=native-session&finance_area=screen", "/finance?session=native-session"])("offers model settings without retry when the Agent has no bound dialogue model in %s", async (path) => {
    modelOptionsError = unboundModelOptionsError();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    await render(path);

    const notice = container.querySelector<HTMLElement>('[data-testid="session-model-options-recovery"]');
    expect(notice?.getAttribute("data-kind")).toBe("unbound_model");
    expect(notice?.textContent).toContain("尚未绑定对话模型");
    expect(notice?.textContent).toContain("当前草稿会保留");
    expect(container.textContent).not.toContain("模型选项读取失败");
    expect(notice?.querySelector("button")).toBeNull();
    const modelSettingsLink = [...(notice?.querySelectorAll<HTMLAnchorElement>("a") ?? [])]
      .find((link) => link.textContent?.includes("前往模型配置"));
    const modelSettingsQuery = linkQuery(modelSettingsLink);
    expect(modelSettingsQuery.get("pane")).toBe("config");
    expect(modelSettingsQuery.get("agent")).toBe("finance-a");
    expect(modelSettingsQuery.get("configSection")).toBe("models");
    expect(modelSettingsQuery.get("returnTo")).toBe(container.querySelector("output")?.textContent);
    expect(modelSettingsQuery.get("returnLabel")).toBe("炒股智能体");
    expect(invalidate).not.toHaveBeenCalledWith({ queryKey: queryKeys.sessionLlmOptions("native-session"), exact: true });
    expect(createChatSession).not.toHaveBeenCalled();
    expect(nativeSubmit).not.toHaveBeenCalled();
  });

  it("shows the real rejected 422 detail without classifying it as unbound or offering retry", async () => {
    const detail = "当前 Agent 绑定的模型不在模型库中：ghost。";
    modelOptionsError = rejectedModelOptionsError(detail);
    await render("/finance?session=native-session");

    const notice = container.querySelector<HTMLElement>('[data-testid="session-model-options-recovery"]');
    expect(notice?.getAttribute("data-kind")).toBe("request_rejected");
    expect(notice?.textContent).toContain("模型选项请求被拒绝");
    expect(notice?.textContent).toContain(detail);
    expect(container.textContent).not.toContain("尚未绑定对话模型");
    expect(container.textContent).not.toContain("模型选项读取失败");
    expect(notice?.querySelector("button, a")).toBeNull();
    expect(button("重试读取")).toBeUndefined();
  });

  it("localizes the unbound-model recovery in English", async () => {
    shellLang = "en";
    modelOptionsError = unboundModelOptionsError();
    await render("/finance?session=native-session");

    const notice = container.querySelector<HTMLElement>('[data-testid="session-model-options-recovery"]')!;
    expect(notice.getAttribute("data-kind")).toBe("unbound_model");
    expect(notice.textContent).toContain("No dialogue model bound");
    expect(notice.textContent).toContain("current draft will be kept");
    expect(notice.textContent).not.toContain("Could not read model options");
    expect(notice.querySelector("button")).toBeNull();
    const modelSettingsLink = [...notice.querySelectorAll<HTMLAnchorElement>("a")]
      .find((link) => link.textContent?.includes("Open model settings"));
    const modelSettingsQuery = linkQuery(modelSettingsLink);
    expect(modelSettingsQuery.get("configSection")).toBe("models");
    expect(modelSettingsQuery.get("returnLabel")).toBe("Investment assistant");
  });

  it("keeps the finance research draft through model-settings navigation", async () => {
    modelOptionsError = unboundModelOptionsError();
    const path = "/finance?session=native-session&finance_tab=overview";
    await render(path);
    await input("报告期", "2025FY");
    await settle();
    expect(client.getQueryData<{ config: { period: string } }>(["finance-research-draft", "finance-a", "native-session"])?.config.period).toBe("2025FY");

    const notice = container.querySelector<HTMLElement>('[data-testid="session-model-options-recovery"]')!;
    const modelSettingsLink = [...notice.querySelectorAll<HTMLAnchorElement>("a")]
      .find((link) => link.textContent?.includes("前往模型配置"));
    expect(modelSettingsLink).toBeDefined();
    await act(async () => { modelSettingsLink!.dispatchEvent(new MouseEvent("click", { bubbles: true, button: 0 })); });
    await settle();
    expect(container.querySelector("output")?.textContent).toContain("/agents?");
    expect(container.querySelector('[data-testid="session-model-options-recovery"]')).toBeNull();

    await act(async () => root.unmount());
    root = createRoot(container);
    await render(path);
    expect(container.querySelector<HTMLInputElement>('input[aria-label="报告期"]')?.value).toBe("2025FY");
    expect(container.querySelector('[data-testid="session-model-options-recovery"]')?.getAttribute("data-kind")).toBe("unbound_model");
  });

  it.each(["needs_continue", "paused_limit"]) (
    "offers a user-confirmed stage report draft for the latest %s outcome without submitting or creating a session",
    async (outcome) => {
      nativeTerminalReason = outcome;
      nativeLastTurnStatus = outcome;
      nativeMessages = stageResearchMessages();
      await render("/finance?session=native-session&finance_area=screen");

      expect(container.textContent).toContain("额度或预算限制");
      await act(async () => button("生成阶段报告")!.click());
      await settle();

      const draft = container.querySelector<HTMLTextAreaElement>('textarea[aria-label="native draft"]')?.value ?? "";
      expect(draft).toContain("请基于当前会话已经获得的证据整理阶段报告");
      expect(draft).toContain("不要再次调用工具");
      expect(container.querySelector("output")?.textContent).toContain("session=native-session");
      expect(nativeSubmit).not.toHaveBeenCalled();
      expect(createChatSession).not.toHaveBeenCalled();
    },
  );

  it("does not offer the stage report action for a user-stopped or still-running turn", async () => {
    nativeTerminalReason = "stopped_by_user";
    nativeLastTurnStatus = "stopped_by_user";
    nativeMessages = stageResearchMessages();
    await render("/finance?session=native-session");
    expect(button("生成阶段报告")).toBeUndefined();

    nativeBusy = true;
    nativeTerminalReason = "needs_continue";
    nativeLastTurnStatus = "needs_continue";
    nativeMessages = stageResearchMessages();
    await render("/finance?session=native-session&finance_area=screen");
    expect(button("生成阶段报告")).toBeUndefined();
  });

  it("keeps unsent requirements when preparing a stage report and avoids duplicating it on a second click", async () => {
    nativeTerminalReason = "paused_limit";
    nativeMessages = stageResearchMessages();
    await render("/finance?session=native-session");
    const field = container.querySelector<HTMLTextAreaElement>('textarea[aria-label="native draft"]')!;
    const requirements = "请保留我的现金流核验要求。";
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(field, requirements);
      field.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => button("生成阶段报告")!.click()); await settle();
    const prepared = field.value;
    expect(prepared).toMatch(/^请保留我的现金流核验要求。\n\n请基于当前会话/);
    await act(async () => button("生成阶段报告")!.click()); await settle();
    expect(field.value).toBe(prepared);
    expect(nativeSubmit).not.toHaveBeenCalled();
    expect(createChatSession).not.toHaveBeenCalled();
  });

  it("continues a topic in the advisor native session without sending duplicate turns", async () => {
    await render("/finance?session=native-session");
    await chooseTab("主题研究");
    const field = container.querySelector<HTMLTextAreaElement>('textarea[aria-label="研究主题"]')!;
    await act(async () => { Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(field, "人工智能算力产业链"); field.dispatchEvent(new Event("input", { bubbles: true })); });
    await act(async () => { button("开始主题研究")!.click(); button("开始主题研究")!.click(); }); await settle();
    expect(createChatSession).not.toHaveBeenCalled();
    expect(nativeSubmit).toHaveBeenCalledTimes(1);
    expect(nativeSubmit.mock.calls[0][0]).toContain("人工智能算力产业链");
    expect(container.querySelector("output")?.textContent).toBe("/finance?session=native-session");
  });
  it("prepares portfolio research in the advisor session without auto-submission", async () => {
    await render("/finance?session=native-session");
    await chooseGroup("资产");
    await chooseTab("组合研究");
    await act(async () => [...container.querySelectorAll<HTMLElement>('[role="tab"]')].find((tab) => tab.textContent === "模拟持仓")!.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, button: 0 })));
    await act(async () => { button("生成组合诊断草稿")!.click(); button("生成组合诊断草稿")!.click(); }); await settle();
    expect(createChatSession).not.toHaveBeenCalled();
    const draft = container.querySelector<HTMLTextAreaElement>('textarea[aria-label="native draft"]')?.value;
    expect(draft).toMatch(/^请对以下主题开展投资研究：模拟持仓研究/);
    expect(draft).toContain("请对以下模拟持仓做组合诊断。");
    expect(nativeSubmit).not.toHaveBeenCalled();
    const query = new URLSearchParams(container.querySelector("output")!.textContent!.split("?")[1]);
    expect(query.get("session")).toBe("native-session");
    expect(query.get("finance_area")).toBeNull();
    expect(query.get("finance_portfolioSource")).toBe("paper");
  });
  it("keeps reads pure and upgrades market queries only on an explicit single click", async () => {
    vi.mocked(listFinancialAssistants).mockResolvedValue([{ ...row, marketToolStatus: "upgrade_available" }]);
    let resolve!: (value: { created: boolean; assistant: FinancialAssistant }) => void;
    vi.mocked(createFinancialAssistant).mockReturnValue(new Promise((done) => { resolve = done; }));
    await render("/finance?session=native-session");
    expect(createFinancialAssistant).not.toHaveBeenCalled();
    await chooseTab("研究过程");
    const locationBeforeActivation = container.querySelector("output")?.textContent;
    const enable = button("启用行情查询")!;
    expect(enable).toBeTruthy();
    await act(async () => { enable.click(); enable.click(); });
    expect(createFinancialAssistant).toHaveBeenCalledTimes(1);
    expect(button("启用行情查询")?.disabled).toBe(true);
    await act(async () => resolve({ created: false, assistant: { ...row, marketToolStatus: "assigned" } }));
    await settle();
    expect(button("启用行情查询")).toBeUndefined();
    expect(container.querySelector("output")?.textContent).toBe(locationBeforeActivation);
    expect(createChatSession).not.toHaveBeenCalled();
  });

  it("keeps a failed market activation retryable without sending research", async () => {
    vi.mocked(listFinancialAssistants).mockResolvedValue([{ ...row, marketToolStatus: "upgrade_available" }]);
    vi.mocked(createFinancialAssistant).mockRejectedValue(new Error("启用未完成"));
    await render("/finance?session=native-session");
    await chooseTab("研究过程");
    await act(async () => button("启用行情查询")!.click());
    await settle();
    expect(container.textContent).toContain("启用未完成");
    expect(button("启用行情查询")?.disabled).toBe(false);
    expect(nativeSubmit).not.toHaveBeenCalled();
  });

  it("opens the assistant workspace on its own page", async () => {
    vi.mocked(listFinancialAssistants).mockResolvedValue([row]);
    await render();
    expect(createFinancialAssistant).not.toHaveBeenCalled();
    expect(container.querySelector("output")?.textContent).toBe("/finance?session=native-session");
    expect(container.textContent).toContain("finance-workspace");
    expect(container.textContent).not.toContain("Conversation Agents");
    await act(async () => root.render(
      <QueryClientProvider client={client}><MemoryRouter initialEntries={["/finance?session=native-session"]}>
        <FinancialAssistantChatNote sessionId="native-session" lang="zh" />
      </MemoryRouter></QueryClientProvider>,
    ));
    await settle();
    expect(listFinancialAssistants).toHaveBeenCalledTimes(1);
    expect(container.textContent).toContain("不会实盘下单");
  });

  it("creates the assistant once, then stays on this page", async () => {
    vi.mocked(listFinancialAssistants).mockResolvedValue([]);
    vi.mocked(createFinancialAssistant).mockResolvedValue({ created: true, assistant: row });
    await render();
    expect(createFinancialAssistant).toHaveBeenCalledTimes(1);
    expect(container.querySelector("output")?.textContent).toBe("/finance?session=native-session");
    expect(container.textContent).toContain("finance-workspace");
    await act(async () => root.render(
      <QueryClientProvider client={client}><MemoryRouter initialEntries={["/finance?session=native-session"]}>
        <FinancialAssistantChatNote sessionId="native-session" lang="zh" />
      </MemoryRouter></QueryClientProvider>,
    ));
    await settle();
    expect(listFinancialAssistants).toHaveBeenCalledTimes(1);
    expect(container.textContent).toContain("不会实盘下单");
  });

  it("verifies the financial identity on a direct deep link without creating another assistant", async () => {
    await render("/finance?session=native-session");
    expect(listFinancialAssistants).toHaveBeenCalledTimes(1);
    expect(createFinancialAssistant).not.toHaveBeenCalled();
    expect(fetchSessionDetail).not.toHaveBeenCalled();
    expect(container.textContent).toContain("finance-workspace");
    await chooseTab("来源资料");
    await settle();
    expect(listKnowledgeItems).toHaveBeenCalledWith(row.knowledgeBaseId, expect.objectContaining({ agentId: row.agentId, signal: expect.any(AbortSignal) }));
  });

  it("does not leave this page after it unmounts", async () => {
    let resolve!: (value: FinancialAssistant[]) => void;
    vi.mocked(listFinancialAssistants).mockReturnValue(new Promise((done) => { resolve = done; }));
    await render();
    const signal = vi.mocked(listFinancialAssistants).mock.calls[0][0]!.signal!;
    await act(async () => root.render(<div>another route</div>));
    expect(signal.aborted).toBe(true);
    await act(async () => resolve([row]));
    await settle();
    expect(container.textContent).toBe("another route");
  });

  it("stops on an archived assistant instead of creating another", async () => {
    vi.mocked(listFinancialAssistants).mockResolvedValue([{ ...row, status: "archived", directSessionId: "", setupStatus: "ready" }]);
    await render();
    expect(createFinancialAssistant).not.toHaveBeenCalled();
    expect(container.textContent).toContain("已归档");
    expect(container.querySelector('[data-vui="skeleton"]')).toBeNull();
    expect(container.textContent).not.toContain("finance-workspace");
  });

  it("retries a failed open into the workspace", async () => {
    vi.mocked(listFinancialAssistants).mockRejectedValueOnce(new Error("offline")).mockResolvedValue([row]);
    await render();
    expect(container.textContent).toContain("助手加载失败");
    await act(async () => button("重试")!.click());
    await settle();
    expect(container.textContent).toContain("finance-workspace");
  });

  it("does not create twice when effects replay during entry", async () => {
    vi.mocked(listFinancialAssistants).mockResolvedValue([]);
    vi.mocked(createFinancialAssistant).mockResolvedValue({ created: true, assistant: row });
    await act(async () => root.render(
      <React.StrictMode><QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/finance"]}>
          <Routes><Route path="/finance" element={<FinanceRoute />} /></Routes>
        </MemoryRouter>
      </QueryClientProvider></React.StrictMode>,
    ));
    await settle();
    expect(createFinancialAssistant).toHaveBeenCalledTimes(1);
    expect(container.textContent).toContain("finance-workspace");
  });

  it("keeps the loading and ready states in the same financial workspace recipe", async () => {
    let resolve!: (value: FinancialAssistant[]) => void;
    vi.mocked(listFinancialAssistants).mockReturnValue(new Promise((done) => { resolve = done; }));
    await render();
    expect(container.querySelector('[data-vui-domain-recipe="financial-assistant-workspace"]')).not.toBeNull();
    expect(container.querySelector('[data-finance-entry-state="loading"]')).not.toBeNull();
    expect(container.querySelector('[data-vui-domain-recipe="financial-assistant-workspace"] > header')).toBeNull();
    await act(async () => resolve([row]));
    await settle();
    expect(container.querySelector('[data-vui-domain-recipe="financial-assistant-workspace"]')).not.toBeNull();
    expect(container.textContent).toContain("finance-workspace");
    expect(container.querySelector('[data-vui-domain-recipe="financial-assistant-workspace"] > header')).toBeNull();
    const modelSettingsLink = container.querySelector<HTMLAnchorElement>('[data-vui="split-sidebar"] a[aria-label="模型与助手配置"]');
    expect(modelSettingsLink).not.toBeNull();
    const modelSettingsQuery = linkQuery(modelSettingsLink);
    expect(modelSettingsQuery.get("pane")).toBe("config");
    expect(modelSettingsQuery.get("agent")).toBe("finance-a");
    expect(modelSettingsQuery.get("configSection")).toBe("models");
    expect(modelSettingsQuery.get("returnTo")).toBe("/finance?session=native-session");
    expect(modelSettingsQuery.get("returnLabel")).toBe("炒股智能体");
  });

  it("rejects a session belonging to an ordinary agent", async () => {
    vi.mocked(fetchSessionDetail).mockResolvedValue({ ...nativeSession("foreign"), agentId: "ordinary-agent" });
    await render("/finance?session=foreign");
    expect(container.textContent).toContain("不属于这个金融助手");
    expect(container.textContent).not.toContain("finance-workspace");
    expect(createFinancialAssistant).not.toHaveBeenCalled();
    expect(querySessions).not.toHaveBeenCalled();
  });

  it("starts research through the committed native composer once on a double click", async () => {
    await render("/finance?session=native-session");
    await openResearchSettings();
    await input("报告期", "2025FY");
    const start = button("开始研究")!;
    await act(async () => { start.click(); start.click(); });
    await settle();
    expect(nativeSubmit).toHaveBeenCalledTimes(1);
    expect(nativeSubmit.mock.calls[0][0]).toContain("贵州茅台（600519，上交所）");
    expect(nativeSubmit.mock.calls[0][0]).toContain("报告期 2025FY");
    expect(createChatSession).not.toHaveBeenCalled();
  });

  it("continues the same native Session when researching after an existing turn", async () => {
    nativeMessages = [{ role: "user", id: "existing", content: "核对贵州茅台（600519）", timestamp: "" }];
    await render("/finance?session=native-session");
    await openResearchSettings();
    await input("报告期", "2024FY");
    await act(async () => { button("开始研究")!.click(); button("开始研究")!.click(); });
    await settle();
    await settle();
    expect(createChatSession).not.toHaveBeenCalled();
    expect(container.querySelector("output")?.textContent).toBe("/finance?session=native-session");
    expect(nativeSubmit).toHaveBeenCalledTimes(1);
    expect(nativeSubmit.mock.calls[0][0]).toContain("报告期 2024FY");
  });

  it("prevents future dates from creating or submitting a native research", async () => {
    await render("/finance?session=native-session");
    await openResearchSettings();
    await input("分析日期", "2099-01-01");
    const start = button("开始研究")!;
    expect(start.disabled).toBe(true);
    expect(container.querySelector('[aria-label="分析日期"]')?.getAttribute("aria-invalid")).toBe("true");
    await act(async () => start.click());
    expect(nativeSubmit).not.toHaveBeenCalled();
    expect(createChatSession).not.toHaveBeenCalled();
  });

  it("opens real financial history and filters foreign and archived rows", async () => {
    vi.mocked(querySessions).mockResolvedValue({
      items: [nativeSession("native-session"), { ...nativeSession("history-session"), title: "年度研究" }, { ...nativeSession("foreign"), agentId: "other", title: "外部会话" }, { ...nativeSession("archived"), title: "已归档记录", archiveState: { status: "archived" } }], nextCursor: "",
    } as SessionQueryResponse);
    await render("/finance?session=native-session");
    expect(container.textContent).not.toContain("外部会话");
    expect(container.textContent).not.toContain("已归档记录");
    await openSessionManager();
    await act(async () => button("年度研究")!.click());
    await settle();
    expect(container.querySelector("output")?.textContent).toBe("/finance?session=history-session");
    expect(fetchSessionDetail).toHaveBeenCalledWith("history-session", expect.objectContaining({ transcriptScope: "none", includeSecondary: false }));
  });

  it("renders native archived research without a task summary", async () => {
    const archived = { ...nativeSession("archived-topic"), title: "已归档复盘", updatedAt: "2026-10-05T11:10:06+00:00", archiveState: { status: "archived" } };
    // The lightweight native archive projection omits taskSummary on a session
    // that has not started a Turn; the active index normally supplies it.
    delete (archived as Partial<SessionDetail>).taskSummary;
    vi.mocked(listArchivedChatSessions).mockResolvedValue({ items: [archived], nextCursor: "", totalEstimate: 1 });
    await render("/finance?session=native-session");
    await chooseGroup("资料");
    await act(async () => [...container.querySelectorAll<HTMLButtonElement>('[role="tab"]')].find((tab) => tab.textContent === "已归档")!.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, button: 0 })));
    await settle();
    expect(listArchivedChatSessions).toHaveBeenCalledWith(expect.objectContaining({ limit: 200 }));
    expect(container.textContent).toContain("已归档复盘");
    expect(container.querySelector('[aria-label="管理研究：已归档复盘"]')).not.toBeNull();
    vi.mocked(fetchSessionDetail).mockImplementation(async (id) => ({
      ...nativeSession(id),
      ...(id === "archived-topic" ? { hiddenFromIndex: true, archiveState: { status: "archived", source: "session_archive" } } : {}),
    }));
    await act(async () => button("已归档复盘")!.click());
    await settle();
    const opened = container.querySelector("output")?.textContent ?? "";
    const openedQuery = new URLSearchParams(opened.split("?")[1] ?? "");
    expect(opened.startsWith("/finance?")).toBe(true);
    expect(openedQuery.get("session")).toBe("archived-topic");
    expect(container.textContent).toContain("finance-workspace");
    expect(container.textContent).not.toContain("这条研究已归档");
  });

  it("searches all native research bodies without changing the recent-history rail", async () => {
    vi.mocked(querySessions).mockImplementation(async (params) => ({
      items: params?.q ? [{ ...nativeSession("body-match"), title: "经营质量", updatedAt: "2026-10-05T13:49:11" }, { ...nativeSession("native-session"), lastTurnStatus: "ready", terminalReason: "ready" }] : [{ ...nativeSession("recent"), title: "年度研究" }], nextCursor: "",
    } as SessionQueryResponse));
    await render("/finance?session=native-session");
    await chooseGroup("资料");
    await act(async () => [...container.querySelectorAll<HTMLElement>('[role="tab"]')].find((tab) => tab.textContent === "研究会话")!.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, button: 0 })));
    await settle();
    const input = container.querySelector('input[aria-label="搜索研究记录"]') as HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "只在正文出现的关键词");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => new Promise((resolve) => setTimeout(resolve, 280)));
    await settle();
    expect(querySessions).toHaveBeenCalledWith(expect.objectContaining({ agentId: "finance-a", q: "只在正文出现的关键词" }), expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(input.closest('[data-finance-report-history]')?.textContent).toContain("经营质量");
    expect(input.closest('[data-finance-report-history]')?.textContent).not.toContain("原生研究");
    await openSessionManager();
    expect(document.querySelector('[data-finance-session-scroll]')?.textContent).toContain("年度研究");
  });

  it("does not steal selection when advisor resolution finishes after opening history", async () => {
    await render("/finance?session=native-session");
    let resolve!: (value: FinancialAssistant[]) => void;
    vi.mocked(listFinancialAssistants).mockReturnValueOnce(new Promise(done => { resolve = done; }));
    await act(async () => button("新研究")!.click());
    await act(async () => { button("开始研究")!.click(); button("开始研究")!.click(); });
    await openSessionManager();
    await act(async () => button("年度研究")!.click());
    await settle();
    await act(async () => resolve([row]));
    await settle();
    expect(container.querySelector("output")?.textContent).toBe("/finance?session=history-session");
    expect(nativeSubmit).not.toHaveBeenCalled();
    expect(createChatSession).not.toHaveBeenCalled();
  });

  it("retries an advisor read failure without creating another session", async () => {
    await render("/finance?session=native-session");
    vi.mocked(listFinancialAssistants).mockRejectedValueOnce(new Error("timeout"));
    await act(async () => button("新研究")!.click());
    await act(async () => button("开始研究")!.click());
    await settle();
    expect(container.textContent).toContain("timeout");
    await act(async () => button("开始研究")!.click());
    await settle();
    expect(createChatSession).not.toHaveBeenCalled();
    expect(nativeSubmit).toHaveBeenCalledTimes(1);
    expect(container.querySelector("output")?.textContent).toBe("/finance?session=native-session");
  });

  it.each(["foreign", "read-only", "archived"])("rejects a %s advisor session without replacing it", async kind => {
    await render("/finance?session=native-session");
    vi.mocked(fetchSessionDetail).mockResolvedValue({ ...nativeSession("native-session"),
      ...(kind === "foreign" ? { agentId: "other" } : kind === "read-only" ? { readOnly: true } : { archiveState: { status: "archived" } }) });
    await act(async () => button("新研究")!.click());
    await act(async () => button("开始研究")!.click());
    await settle();
    expect(nativeSubmit).not.toHaveBeenCalled();
    expect(createChatSession).not.toHaveBeenCalled();
    expect(container.textContent).toContain("主会话不可写");
  });

  it("does not treat a Companion link as a financial conversation", async () => {
    await render("/finance?session=native-session&companion=someone");
    expect(container.textContent).not.toContain("finance-workspace");
    expect(createFinancialAssistant).not.toHaveBeenCalled();
  });
});


it("keeps a newly selected stock separate from the previous native research until returning to chat", async () => {
  vi.mocked(fetchFinancialReportText).mockResolvedValue("## 结论\n腾讯历史研究");
  nativeTitle = "腾讯控股 (00700) · 2026-10-10";
  nativeMessages = [
    { role: "user", id: "old-user", content: "请研究 腾讯控股（00700，港交所），分析日期 2026-10-10", timestamp: "" },
    { role: "assistant", id: "old-answer", turnId: "old-turn", status: "completed", timestamp: "", turnItems: [
      { type: "tool_call", itemId: "old-tool", toolName: "old_stock_tool", status: "completed", arguments: {}, output: "旧股票过程" },
      { type: "agent_message", phase: "final_answer", status: "completed", text: "## 结论\n腾讯历史研究" },
    ] },
  ] as never;
  await render("/finance?session=native-session&finance_tab=overview&finance_asideTab=process");
  expect(container.querySelector('[aria-label="当前研究操作"] h1')?.textContent).toBe("贵州茅台 (600519)");
  expect(container.textContent).not.toContain("old_stock_tool");
  expect(document.querySelector('[role="dialog"] [aria-label="研究辅助面板"] [aria-selected="true"]')?.textContent).toBe("研究过程");
  await chooseTab("研究报告");
  expect(container.querySelector('[aria-label="当前研究操作"] h1')?.textContent).toBe("贵州茅台 (600519)");
  expect(container.textContent).toContain("这只股票还没有研究报告");
  await chooseTab("AI 研究");
  await settle();
  expect(container.querySelector('[aria-label="当前研究操作"] h1')?.textContent).toBe(nativeTitle);
  expect(container.querySelector('[aria-label="当前研究操作"]')?.textContent).toContain("00700");
  expect(createChatSession).not.toHaveBeenCalled();
  expect(nativeSubmit).not.toHaveBeenCalled();
});

it("opens backtests directly under assets with a stock picker and no irrelevant inspector", async () => {
  await render("/finance?session=native-session&finance_area=backtest");
  expect(container.querySelector('nav[aria-label="股票智能体功能"] button[aria-pressed="true"]')?.textContent).toBe("历史回测");
  expect(container.querySelector('[aria-label="公司或股票代码"]')).not.toBeNull();
  expect(container.textContent).toContain("检查数据与预算");
  expect(container.querySelector('[aria-label="辅助栏操作"]')).toBeNull();
  expect(container.textContent).not.toContain("选择报告");
});

it("allows leaving the legacy backtest link for transaction review", async () => {
  await render("/finance?session=native-session&finance_area=review&finance_reviewTab=backtest");
  expect(container.textContent).toContain("检查数据与预算");
  await chooseTab("交易复盘");
  expect(container.querySelector('[aria-label="交易复盘内容"] [aria-selected="true"]')?.textContent).toBe("模拟交易复盘");
  expect(container.textContent).not.toContain("检查数据与预算");
});
