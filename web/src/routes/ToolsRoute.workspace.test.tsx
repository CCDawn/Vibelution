/** @vitest-environment happy-dom */
import React, { act, useEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter, useNavigate, type NavigateFunction } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import type {
  AgentInstance,
  AgentToolPolicyConfiguration,
  ToolBundle,
  ToolRegistryItem,
  ToolRegistryPayload,
} from "../api/types";
import { queryKeys } from "../api/queryKeys";

const dictionaryState=vi.hoisted(()=>({ready:true}));
vi.mock("../i18n/useAppI18n", () => ({useAppI18n: () => ({lang:"zh", t:(key:string)=>key, dictionaryReady:dictionaryState.ready})}));
vi.mock("../i18n/useShellI18n", () => ({useShellI18n: () => ({lang:"zh", t:(key:string)=>key})}));
vi.mock("../api/tools", () => ({fetchToolRegistry:vi.fn(),fetchToolImage2Models:vi.fn(),fetchWebSearchToolHealth:vi.fn(),bulkDeleteToolRegistry:vi.fn(),bulkSetGeneratedToolsEnabled:vi.fn(),deleteTool:vi.fn(),setGeneratedToolEnabled:vi.fn(),setToolImage2DefaultModel:vi.fn(),testTool:vi.fn()}));
vi.mock("../api/agents", () => ({fetchAgentPolicyDetail:vi.fn(),listAgentSummaries:vi.fn(),updateAgentToolPolicy:vi.fn(),validateAgentToolPolicy:vi.fn()}));
import { fetchToolRegistry } from "../api/tools";
import { fetchAgentPolicyDetail, listAgentSummaries, updateAgentToolPolicy, validateAgentToolPolicy } from "../api/agents";
import {
  AGENT_CAPABILITY_TOOL_DRAFT_HANDOFF_KEY,
  createAgentCapabilityToolDraftHandoff,
} from "./agents/agentCapabilityToolDraft";
import { ToolsRoute } from "./ToolsRoute";

(globalThis as {IS_REACT_ACT_ENVIRONMENT?:boolean}).IS_REACT_ACT_ENVIRONMENT=true;
let root:Root; let host:HTMLDivElement; let client:QueryClient; let navigateForTest:NavigateFunction | null = null;
const scope={visible:true,callable:true,llmVisible:true,runtimeActive:true,testable:false,blockReason:""};
function tool(name:string):ToolRegistryItem {
  return {id:name,name,description:"Description for "+name,source:"built_in",category:"memory",categoryLabel:"记忆与上下文",bundleIds:[],capabilityTags:["technical_long_tag"],riskTags:[],permissionTier:"high",status:"active",enabled:true,validated:true,llmVisible:true,runtimeActive:true,deleteAllowed:false,blockReason:"protected",validationError:"",argsSchema:{},testPolicy:{mode:"blocked",callable:false,runtimeCall:false,simulated:false,reason:"protected",argsPreview:{}},agentScopes:{main_agent:scope},createdAt:"",updatedAt:""};
}
function bundle(id:string,names:string[]):ToolBundle {
  return {bundleId:id,label:id,description:"Package "+id,category:"memory",toolNames:names,preferredToolNames:[],toolCount:names.length,preferredToolCount:0,highRiskToolCount:names.length,explicitAllowToolCount:0,riskTags:[]};
}
type AgentFixtureOptions={
  agentId?:string;agentCode?:string;displayName?:string;updatedAt?:string;configRevision?:number;allowedTools?:string[];blockedTools?:string[];preferredTools?:string[];
};
function fixtureAgent(options:AgentFixtureOptions={}):AgentInstance {
  const {allowedTools=["alpha_tool"],blockedTools=[],preferredTools=[],...identity}=options;
  return {
    agentId:"agent-a",agentCode:"A1",displayName:"Fixture Agent",status:"idle",updatedAt:"2026-12-26T08:00:00Z",configRevision:7,
    toolPolicy:{policyId:"fixture",allowedTools,preferredTools,blockedTools,readScopes:["private"],writeScopes:["private"]},
    ...identity,
  } as AgentInstance;
}
function toolPolicyFor(agent:AgentInstance,allowedTools:string[]) {
  return {
    policyId:agent.toolPolicy?.policyId??"fixture",
    allowedTools,
    preferredTools:agent.toolPolicy?.preferredTools??[],
    blockedTools:agent.toolPolicy?.blockedTools??[],
    readScopes:agent.toolPolicy?.readScopes??[],
    writeScopes:agent.toolPolicy?.writeScopes??[],
    allowedCommandKinds:agent.toolPolicy?.allowedCommandKinds??[],
    blockedCommandPatterns:agent.toolPolicy?.blockedCommandPatterns??[],
    networkAccess:agent.toolPolicy?.networkAccess??"inherit",
    mutationAccess:agent.toolPolicy?.mutationAccess??"inherit",
    maxCallsPerTurn:agent.toolPolicy?.maxCallsPerTurn??0,
    perToolRules:agent.toolPolicy?.perToolRules??{},
  };
}
function policyConfiguration(agent:AgentInstance,currentAllowed:string[],proposedAllowed:string[]=currentAllowed):AgentToolPolicyConfiguration {
  const currentPolicy=toolPolicyFor(agent,currentAllowed);
  const proposedPolicy=toolPolicyFor(agent,proposedAllowed);
  return {
    schemaVersion:1,agent:{agentId:agent.agentId,agentCode:agent.agentCode,displayName:agent.displayName,updatedAt:"2026-12-26T08:01:00Z"},
    policyId:currentPolicy.policyId,policyVersion:1,policyFingerprint:"fixture-policy-fingerprint",proposedPolicyFingerprint:"fixture-proposed-fingerprint",registryVersion:"fixture-registry",
    currentPolicy,proposedPolicy,validation:{valid:true,errors:[],warnings:[]},
    impact:{sharedPolicy:false,affectedAgentCount:1,affectedAgents:[{agentId:agent.agentId,agentCode:agent.agentCode,displayName:agent.displayName}]},
    preview:{visibleTools:proposedAllowed,executableTools:proposedAllowed,preferredTools:[],blockedTools:[],unavailableTools:[],unknownTools:[],approvalRequiredTools:[]},
    confirmation:{required:false,reasons:[],highRiskTools:[],summary:""},
  };
}
type MountOptions={agents?:AgentInstance[];tools?:ToolRegistryItem[];bundles?:ToolBundle[];routeState?:unknown};
function RouteNavigationBridge() {
  const navigate=useNavigate();
  useEffect(()=>{navigateForTest=navigate;return()=>{if(navigateForTest===navigate)navigateForTest=null;};},[navigate]);
  return null;
}
async function mount(query="view=policy",options:MountOptions={}) {
  const rows=options.tools??[tool("shared_tool"),tool("alpha_tool"),tool("beta_tool"),tool("loose_tool")];
  const bundles=options.bundles??[bundle("Alpha",["shared_tool","alpha_tool"]),bundle("Beta",["shared_tool","beta_tool"]),bundle("Empty",[])];
  const agents=options.agents??[fixtureAgent()];
  const payload:ToolRegistryPayload={schemaVersion:1,mode:"runtime",storagePath:"fixture",counts:{total:rows.length,builtIn:rows.length,generated:0,llmVisible:rows.length,runtimeActive:rows.length,enabledGenerated:0,invalidGenerated:0},agentScopes:[],toolBundles:bundles,tools:rows};
  client=new QueryClient({defaultOptions:{queries:{retry:false,gcTime:Infinity,staleTime:Infinity}}});
  client.setQueryData(queryKeys.tools(),payload);client.setQueryData(queryKeys.agents(),agents);
  client.setQueryData(queryKeys.toolImage2Models(),{selectedModel:{modelRef:"",discoveredModels:[]},models:[]});
  vi.mocked(fetchToolRegistry).mockResolvedValue(payload);
  vi.mocked(listAgentSummaries).mockResolvedValue(agents);
  host=document.createElement("div");document.body.append(host);root=createRoot(host);
  const entry={pathname:"/agents/tools",search:"?"+query.replace(/^\?/,""),state:options.routeState??null};
  await act(async()=>{root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[entry]}><ToolsRoute/><RouteNavigationBridge/></MemoryRouter></QueryClientProvider>);});
}
async function click(element:HTMLElement|null){expect(element).not.toBeNull();await act(async()=>{element!.dispatchEvent(new MouseEvent("mousedown",{button:0,bubbles:true}));element!.click();});}
function button(text:string){return [...host.querySelectorAll<HTMLButtonElement>("button")].find(e=>e.textContent?.trim()===text) ?? null;}
function viewTab(text:string){return [...host.querySelectorAll<HTMLElement>('[role="tab"]')].find(e=>e.textContent===text) ?? null;}
function policyModeTab(toolName:string,label:string){return [...host.querySelectorAll<HTMLElement>(`[aria-label="${toolName}"] [role="tab"]`)].find(e=>e.textContent===label) ?? null;}
function activePolicyMode(toolName:string){return host.querySelector<HTMLElement>(`[data-tools-view="policy"] [aria-label="${toolName}"] [data-state="active"]`);}
async function waitForDom(assertion:()=>void){await act(async()=>{await vi.waitFor(assertion,{timeout:1500});});}
function handoffState(agent:AgentInstance,toolNames:string[]){
  const handoff=createAgentCapabilityToolDraftHandoff(agent,toolNames);
  expect(handoff).not.toBeNull();
  return {[AGENT_CAPABILITY_TOOL_DRAFT_HANDOFF_KEY]:handoff};
}
afterEach(async()=>{await act(async()=>root?.unmount());host?.remove();client?.clear();navigateForTest=null;vi.clearAllMocks();dictionaryState.ready=true;});

describe("Tools workspaces retain policy semantics",()=>{
  it("keeps translation keys behind the existing loading shell until the dictionary is ready",async()=>{
    dictionaryState.ready=false;
    await mount("view=library");
    expect(host.querySelector('[data-route-loading="tools"]')).not.toBeNull();
    expect(host.textContent).toContain("正在打开工具工作台");
    expect(host.textContent).not.toMatch(/toolsNoMatches|toolsMainAgent|toolsCurrentAgentTools/);
    expect(host.querySelector('[data-tools-view]')).toBeNull();
    dictionaryState.ready=true;
    await act(async()=>{root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/agents/tools?view=library"]}><ToolsRoute/></MemoryRouter></QueryClientProvider>);});
    expect(host.querySelector('[data-route-loading="tools"]')).toBeNull();
    expect(host.querySelector('[data-vui-domain-recipe="tools-workbench"]')).not.toBeNull();
    expect(host.textContent).toContain("shared_tool");
  });
  it("keeps unsaved permissions and shared-package tools across view switches",async()=>{
    await mount("focus=bundle&bundle=Alpha&agent=A1");
    expect(host.querySelector('[data-tools-view="policy"]')).not.toBeNull();
    await click(button("Beta2"));
    let policy=host.querySelector('[data-tools-view="policy"]')!;
    expect(policy.textContent).toContain("shared_tool");expect(policy.textContent).toContain("beta_tool");
    const tabs=policy.querySelector('[aria-label="beta_tool"]')!;
    await click([...tabs.querySelectorAll<HTMLElement>('[role="tab"]')].find(e=>e.textContent==="允许")!);
    expect(host.querySelector('[data-tools-role="workspace-state"]')?.textContent ?? host.textContent).toContain("未保存");
    await click(viewTab("工具库"));expect(host.querySelector('[data-tools-view="policy"]')).toBeNull();
    await click(viewTab("Agent 工具配置"));
    policy=host.querySelector('[data-tools-view="policy"]')!;
    expect(policy.querySelector('[aria-label="beta_tool"] [data-state="active"]')?.textContent).toBe("允许");
    expect(host.querySelector("footer")?.textContent).toContain("草稿有变更");
    expect(updateAgentToolPolicy).not.toHaveBeenCalled();expect(validateAgentToolPolicy).not.toHaveBeenCalled();
  });
  it("supports unbundled and empty packages without falling back to another package",async()=>{
    await mount();await click(button("未归入工具包1"));
    let policy=host.querySelector('[data-tools-view="policy"]')!;expect(policy.textContent).toContain("loose_tool");expect(policy.textContent).not.toContain("beta_tool");
    expect(host.textContent).not.toContain("未找到深链指定的工具包");
    await click(button("Empty0"));policy=host.querySelector('[data-tools-view="policy"]')!;
    expect(policy.textContent).toContain("当前没有可分配工具");expect(policy.textContent).not.toContain("alpha_tool");
  });
  it("keeps source/risk/category in one caption and preserves counts while searching",async()=>{
    await mount();const row=host.querySelector(".toolPermissionRow")!;const metadata=row.querySelector(".toolPermissionMeta")!;
    expect(metadata.textContent).toContain("内置");expect(metadata.textContent).toContain("高风险");expect(metadata.textContent).toContain("记忆与上下文");
    expect(row.querySelector('button[aria-label*="工具标签"]')).not.toBeNull();
    const countBefore=host.querySelector('[data-tools-role="policy-summary"]')!.textContent;
    const input=host.querySelector<HTMLInputElement>('input[placeholder="搜索可分配工具"]')!;
    await act(async()=>{const setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,"value")!.set!;setter.call(input,"beta_tool");input.dispatchEvent(new Event("input",{bubbles:true}));});
    expect(host.querySelector('[data-tools-role="policy-summary"]')!.textContent).toBe(countBefore);
    expect(host.querySelector("footer")?.parentElement?.className).toContain("agentPermissionSummaryPanel");
    expect(host.querySelector('[data-tools-role="policy-scroll"]')!.contains(host.querySelector("footer"))).toBe(false);
  });
});

describe("Tools capability handoff",()=>{
  it("loads full permissions before merging additions into a summary-only agent",async()=>{
    const agent=fixtureAgent({allowedTools:["alpha_tool"]});
    const summary={...agent,toolPolicy:undefined};
    vi.mocked(fetchAgentPolicyDetail).mockResolvedValue(agent);
    await mount("view=policy&agent=agent-a",{
      agents:[summary],tools:[tool("alpha_tool"),tool("grep_search_tool")],
      bundles:[bundle("Core",["alpha_tool","grep_search_tool"])],
      routeState:handoffState(agent,["grep_search_tool"]),
    });
    await waitForDom(()=>expect(activePolicyMode("grep_search_tool")?.textContent).toBe("允许"));
    expect(activePolicyMode("alpha_tool")?.textContent).toBe("允许");
    expect(host.querySelector('[data-tools-role="policy-summary"] strong')?.textContent).toBe("2");
    expect(updateAgentToolPolicy).not.toHaveBeenCalled();
  });
  it("stages a diagnostic tool in the real policy editor and saves only after explicit confirmation",async()=>{
    const agent=fixtureAgent({allowedTools:[]});
    const rows=[tool("grep_search_tool")];
    const bundles=[bundle("Alpha",["alpha_tool"]),bundle("Core",["grep_search_tool"])];
    await mount("view=policy&agent=agent-a",{
      agents:[agent],tools:rows,bundles,routeState:handoffState(agent,["grep_search_tool"]),
    });

    await waitForDom(()=>expect(activePolicyMode("grep_search_tool")?.textContent).toBe("允许"));
    expect(host.querySelector('[data-tools-role="policy-summary"] strong')?.textContent).toBe("1");
    expect(host.querySelector('[data-tools-role="workspace-state"]')?.textContent).toBe("未保存");
    expect(button("保存工具配置")?.disabled).toBe(false);
    expect(updateAgentToolPolicy).not.toHaveBeenCalled();
    expect(validateAgentToolPolicy).not.toHaveBeenCalled();

    const preview=policyConfiguration(agent,[],["grep_search_tool"]);
    const saved=policyConfiguration(agent,["grep_search_tool"]);
    vi.mocked(validateAgentToolPolicy).mockResolvedValue(preview);
    vi.mocked(updateAgentToolPolicy).mockResolvedValue(saved);
    await click(button("保存工具配置"));
    await waitForDom(()=>expect(updateAgentToolPolicy).toHaveBeenCalledTimes(1));

    expect(validateAgentToolPolicy).toHaveBeenCalledTimes(1);
    expect(vi.mocked(validateAgentToolPolicy).mock.calls[0]?.[0]).toBe("agent-a");
    expect(vi.mocked(validateAgentToolPolicy).mock.calls[0]?.[1]).toEqual(expect.objectContaining({
      allowedTools:["grep_search_tool"],
    }));
    expect(vi.mocked(updateAgentToolPolicy).mock.calls[0]?.[0]).toBe("agent-a");
    expect(vi.mocked(updateAgentToolPolicy).mock.calls[0]?.[1]).toEqual(expect.objectContaining({
      expectedAgentUpdatedAt:agent.updatedAt,
      expectedPolicyFingerprint:preview.policyFingerprint,
      confirmed:false,
      toolPolicy:expect.objectContaining({allowedTools:["grep_search_tool"]}),
    }));
  });

  it("ignores a handoff whose Agent revision changed after diagnostics",async()=>{
    const source=fixtureAgent({allowedTools:[],updatedAt:"2026-12-26T08:00:00Z",configRevision:7});
    const current=fixtureAgent({allowedTools:[],updatedAt:"2026-12-26T08:05:00Z",configRevision:8});
    await mount("view=policy&agent=agent-a",{
      agents:[current],tools:[tool("grep_search_tool")],bundles:[bundle("Core",["grep_search_tool"])],
      routeState:handoffState(source,["grep_search_tool"]),
    });

    await waitForDom(()=>expect(host.textContent).toContain("Agent 配置在诊断后已变化"));
    expect(activePolicyMode("grep_search_tool")?.textContent).toBe("未允许");
    expect(host.querySelector('[data-tools-role="policy-summary"] strong')?.textContent).toBe("0");
    expect(updateAgentToolPolicy).not.toHaveBeenCalled();
  });

  it("does not carry a handoff into a different Agent",async()=>{
    const source=fixtureAgent({agentId:"agent-a",agentCode:"A1",allowedTools:[]});
    const target=fixtureAgent({agentId:"agent-b",agentCode:"B1",displayName:"Other Agent",allowedTools:[]});
    await mount("view=policy&agent=agent-b",{
      agents:[source,target],tools:[tool("grep_search_tool")],bundles:[bundle("Core",["grep_search_tool"])],
      routeState:handoffState(source,["grep_search_tool"]),
    });

    await waitForDom(()=>expect(host.textContent).toContain("目标 Agent 已变化"));
    expect(activePolicyMode("grep_search_tool")?.textContent).toBe("未允许");
    expect(host.querySelector('[data-tools-role="policy-summary"] strong')?.textContent).toBe("0");
    expect(updateAgentToolPolicy).not.toHaveBeenCalled();
  });

  it("keeps blocked tools blocked instead of forcing a handoff into allowedTools",async()=>{
    const agent=fixtureAgent({allowedTools:[],blockedTools:["grep_search_tool"]});
    await mount("view=policy&agent=agent-a",{
      agents:[agent],tools:[tool("grep_search_tool")],bundles:[bundle("Core",["grep_search_tool"])],
      routeState:handoffState(agent,["grep_search_tool"]),
    });

    await waitForDom(()=>expect(host.textContent).toContain("未填入工具配置草稿：grep_search_tool 当前被禁用或不可分配"));
    expect(activePolicyMode("grep_search_tool")?.textContent).toBe("禁用");
    expect(host.querySelector('[data-tools-role="policy-summary"]')?.textContent).toContain("禁用 1");
    expect(updateAgentToolPolicy).not.toHaveBeenCalled();
  });

  it("preserves existing unsaved edits when refreshed Agent data and a handoff arrive together",async()=>{
    const initial=fixtureAgent({allowedTools:["alpha_tool"],updatedAt:"2026-12-26T08:00:00Z",configRevision:7});
    const refreshed=fixtureAgent({allowedTools:["alpha_tool"],preferredTools:["alpha_tool"],updatedAt:"2026-12-26T08:10:00Z",configRevision:8});
    const rows=[tool("alpha_tool"),tool("beta_tool"),tool("grep_search_tool")];
    const bundles=[bundle("Alpha",["alpha_tool"]),bundle("Beta",["beta_tool"]),bundle("Core",["grep_search_tool"])];
    await mount("view=policy&agent=agent-a",{agents:[initial],tools:rows,bundles});

    expect(activePolicyMode("alpha_tool")?.textContent).toBe("允许");
    await click(button("Beta1"));
    await click(policyModeTab("beta_tool","允许"));
    expect(activePolicyMode("beta_tool")?.textContent).toBe("允许");

    vi.mocked(listAgentSummaries).mockResolvedValue([refreshed]);
    await act(async()=>{
      expect(navigateForTest).not.toBeNull();
      navigateForTest!("/agents/tools?view=policy&agent=agent-a",{
        state:handoffState(refreshed,["grep_search_tool"]),
      });
    });
    await waitForDom(()=>expect(activePolicyMode("grep_search_tool")?.textContent).toBe("允许"));

    await click(button("Beta1"));
    expect(activePolicyMode("beta_tool")?.textContent).toBe("允许");
    expect(host.querySelector('[data-tools-role="workspace-state"]')?.textContent).toBe("未保存");
    expect(updateAgentToolPolicy).not.toHaveBeenCalled();
    expect(validateAgentToolPolicy).not.toHaveBeenCalled();
  });
});
