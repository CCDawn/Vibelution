import styles from "./WorkbenchShell.styles";
import { useState, type ReactNode } from "react";
import { Check, FileText, GitBranch, Plus, Play, Save, Search, Square, Users } from "lucide-react";
import { VButton, VCanvasWorkbenchPage, VIconButton, VNativeButton, VNativeInput, VSelect, VSkeleton, VTabs } from "../../../components/vui";
import { WORKBENCH_LAYOUT_IDS } from "../../../components/layout/workbenchLayoutIds";
import { useShellI18n } from "../../../i18n/useShellI18n";
import { FlowEditor } from "./FlowEditor";
import { WorkflowStart } from "./WorkflowStart";
import type { Flow, Run, WorkflowMember } from "./workflowModel";
import "./workspace.css";
type Props = {
    flows: Flow[];
    flow?: Flow;
    run?: Run;
    runs: Run[];
    mode: "design" | "run";
    teamId: string;
    teams: {
        id: string;
        label: string;
    }[];
    members: WorkflowMember[];
    onTeam: (id: string) => void;
    onTaskHome?: () => void;
    onDiscussion: () => void;
    onHistory: () => void;
    onResearchLedger: () => void;
    saving: boolean;
    pending: boolean;
    loading: boolean;
    structurePending?: boolean;
    teamPending?: boolean;
    membersPending?: boolean;
    loadingLabel?: string;
    error: string;
    onReload: () => void;
    selectedId: string;
    dirty: boolean;
    inspector: ReactNode;
    notice: string;
    inspectorOpen: boolean;
    onInspectorOpen: (open: boolean) => void;
    onMode: (mode: "design" | "run") => void;
    onFlow: (id: string) => void;
    onStep: (id: string) => void;
    onRun: (id: string) => void;
    onSave: () => void;
    onStart: () => void;
    onStop: () => void;
    onCreate: () => void;
    onTemplate: (id: string) => void;
    onAddStep: () => void;
    onMembers: (memberId?: string) => void;
    onArtifact: () => void;
    onDismiss: () => void;
};
const primary = "!h-8 !min-h-8 !rounded-md !px-3 !text-vui-micro-13";
const quiet = "!h-8 !min-h-8 !border-transparent !text-[var(--fg-secondary)] !text-vui-micro-13";
const statusLabel = { running: "正在执行", waiting: "需要你确认", completed: "已完成", failed: "执行失败", stopped: "已停止" };

function MemberDirectory({ members, onMembers, lang }: Pick<Props, "members" | "onMembers"> & { lang: "zh" | "en" }) {
  const isZh = lang === "zh";
  const [query, setQuery] = useState("");
  const term = query.trim().toLowerCase();
  const results = members.filter(member => [member.name, member.detail, member.role, ...(member.responsibilities ?? [])]
    .some(value => value?.toLowerCase().includes(term)));
  return <div className={styles.part17}>
    <div className={styles.memberSearch}>
      <Search size={14} aria-hidden="true"/>
      <VNativeInput type="search" aria-label={isZh ? "搜索团队成员" : "Search team members"} placeholder={isZh ? "搜索姓名或职责" : "Search name or role"} value={query}
        className={styles.searchField} onChange={event => setQuery(event.target.value)}/>
    </div>
    {results.map(member => <VNativeButton key={member.id} className={styles.part18}
      onClick={() => onMembers(member.id)} title={member.detail || member.name}>
      <span className={styles.part19} aria-hidden="true">{member.initial}</span>
      <span className={styles.part13}>
        <span className={styles.part20}>{member.name}</span>
        {member.detail && member.detail !== member.name && <span className={styles.part21}>{member.detail}</span>}
      </span>
      {!member.available && <span className={styles.unavailable}>不可用</span>}
    </VNativeButton>)}
    {!results.length && <p role="status" className={styles.part16}>{term ? "没有匹配的成员" : "暂无团队成员"}</p>}
  </div>;
}

export function WorkbenchShell(props: Props) {
  const { lang } = useShellI18n();
  const isZh = lang === "zh";
  const [leftTab, setLeftTab] = useState("flows");
  const [bottomTab, setBottomTab] = useState("messages");
  const [railOpen, setRailOpen] = useState(false);
  const { flow, run, mode } = props;
  const active = run?.status === "running" || run?.status === "waiting";
  const currentFlow = mode === "run" && run ? run.flow : flow;
  const editorVisible = Boolean(currentFlow || props.structurePending);
  const selectStep = (id: string) => { props.onStep(id); props.onInspectorOpen(true); };
  const visibleFlows = props.flows;
  const membersPending = props.membersPending ?? props.teamPending;
  const hasValidTeam = Boolean(props.teamId) && props.teams.some(team => team.id === props.teamId);
  const researchLedgerDisabled = !hasValidTeam || Boolean(props.teamPending) || Boolean(props.loading);

  const rail = <div className={styles.part1}>
    <div className={styles.part2}>
      <span className={styles.part3}><Users size={15}/></span>
      {props.teamPending ? <span className={styles.pendingTeam}><VSkeleton className={styles.pendingName}/></span> : <VSelect aria-label={isZh ? "切换团队" : "Switch team"} selectedKey={props.teamId} options={props.teams} onSelectionChange={key => props.onTeam(String(key))} className={styles.part4}/>}
    </div>
    <div className={styles.part5}><VTabs aria-label={isZh ? "工作区导航" : "Workspace navigation"} value={leftTab} onValueChange={setLeftTab} items={[{ id: "flows", label: "流程" }, { id: "members", label: "成员" }]} listClassName="!h-8 !w-full !border-0 !bg-[var(--vui-surface-row)] !p-0.5" triggerClassName="!h-7 !min-h-7 !flex-1 !py-0 !text-vui-2xs data-[state=active]:!text-[var(--fg-primary)]"/></div>
    <div className={styles.part6}>
      {leftTab === "flows" ? <>
        <div className={styles.part7}><span className={styles.part8}>我的流程 <span className={styles.part9}>{props.loading ? "" : visibleFlows.length}</span></span><VIconButton label="新建流程" icon={<Plus size={14}/>} variant="ghost" className={styles.part10} isDisabled={props.loading} onClick={() => { setRailOpen(false); props.onCreate(); }}/></div>
        {props.loading && !visibleFlows.length ? <div className={styles.part11} aria-hidden="true">{[0,1,2].map(index => <div key={index} className={styles.pendingFlowRow}><VSkeleton shape="block" className={styles.pendingFlowIcon}/><span className={styles.pendingFlowCopy}><VSkeleton/><VSkeleton className={styles.pendingFlowDetail}/></span></div>)}</div> : visibleFlows.length ? <div className={styles.part11}>{visibleFlows.map(item => <VNativeButton key={item.id} aria-pressed={flow?.id === item.id} onClick={() => { props.onFlow(item.id); setRailOpen(false); }} className={"flex w-full items-start gap-2.5 rounded-lg border px-3 py-3 text-left transition-colors " + (flow?.id === item.id ? "border-[var(--vui-status-info-bg)] bg-[var(--vui-status-info-bg)] text-[var(--accent-cool)]" : "border-transparent hover:bg-[var(--vui-surface-row-hover)]")}>
          <GitBranch size={15} className={styles.part12}/><span className={styles.part13}><span className={styles.part14}>{props.loading ? <span className={styles.pendingFlowTitle}><span className={styles.pendingInvisible}>{item.name}</span><VSkeleton className={styles.pendingFill}/></span> : item.name}</span><span className={styles.part15}>{props.loading ? <span className={styles.pendingFlowTitle}><span className={styles.pendingInvisible}>{item.steps.length} 个步骤 · {item.fields.length} 个输入</span><VSkeleton className={styles.pendingFill}/></span> : <>{item.steps.length} 个步骤 · {item.fields.length} 个输入</>}</span></span>
        </VNativeButton>)}</div> : <p className={styles.part16}>还没有流程</p>}
      </> : <MemberDirectory key={props.teamId} members={props.members} onMembers={props.onMembers} lang={lang}/>}
      {mode === "run" && flow && <section className={styles.part22}><h2 className={styles.part23}>运行记录</h2>{props.runs.filter(item => item.flow.id === flow.id).map((item, index) => <VButton key={item.id} variant="ghost" aria-pressed={run?.id === item.id} className={styles.part24} onClick={() => props.onRun(item.id)}><span>运行 {props.runs.filter(entry => entry.flow.id === flow.id).length - index}</span><span>{statusLabel[item.status]}</span></VButton>)}</section>}
    </div>
    <div className={styles.part25}>
      <VNativeButton disabled={membersPending} onClick={() => props.onMembers()} className={styles.part26} aria-label={isZh ? "查看团队成员" : "View team members"}><span className={styles.part27}>{membersPending ? [0,1,2,3].map(index => <VSkeleton key={index} shape="circle" className={styles.pendingAvatar}/>) : props.members.slice(0,6).map((member,index) => <span key={member.id} className={"flex h-6 w-6 items-center justify-center rounded-full border-2 border-[var(--vui-surface-rail)] text-vui-micro-9 " + (index < 3 ? "bg-[var(--vui-status-info-bg)] text-[var(--accent-cool)]" : "bg-[var(--vui-surface-row)] text-[var(--fg-secondary)]")}>{member.initial}</span>)}</span><span className={styles.part28}><span className={styles.part29}/>{membersPending ? <span className={styles.pendingSummary}><span className={styles.pendingSummaryText}>正在读取成员</span><VSkeleton className={styles.pendingSummaryBar}/></span> : <>{props.members.filter(member => member.available).length} 位成员可用</>}</span></VNativeButton>
      <div className={styles.part30}><span className={styles.part58}>{props.onTaskHome && <VButton variant="ghost" className={styles.part32} onClick={props.onTaskHome}>{isZh ? "发起协作" : "Start task"}</VButton>}<VButton variant="ghost" className={styles.part32} onClick={props.onDiscussion}>团队讨论</VButton><VButton variant="ghost" className={styles.part32} onClick={props.onHistory}>已有记录</VButton><VButton variant="ghost" className={styles.part32} isDisabled={researchLedgerDisabled} onClick={props.onResearchLedger}>{isZh ? "科研账本" : "Research ledger"}</VButton></span></div>
    </div>
  </div>;

  const compactToolbar = <div data-team-workspace-toolbar className={styles.part33}>
    <div className={styles.part34}><h1 className={styles.part35}>{props.loading && editorVisible ? <span className={styles.pendingFlowTitle}><span className={styles.pendingInvisible}>{flow?.name || "流程工作台"}</span><VSkeleton className={styles.pendingFill}/></span> : flow?.name || "流程工作台"}</h1>{flow && <span className={styles.part36}>{props.loading ? <VSkeleton className={styles.pendingSaved}/> : props.dirty ? "未保存" : <><Check size={12}/>已保存</>}</span>}</div>
    {editorVisible ? <div className={styles.part37}><VTabs aria-label={isZh ? "工作模式" : "Work mode"} value={mode} onValueChange={value => props.onMode(value as "design" | "run")} items={[{ id: "design", label: "设计" }, { id: "run", label: "运行" }]} listClassName="!h-8 !border-0 !bg-[var(--vui-surface-row)] !p-0.5" triggerClassName="!h-7 !min-h-7 !px-3 !py-0 !text-vui-2xs"/><span className={styles.part31}><VButton variant="ghost" className={quiet} icon={<Save size={13}/>} isPending={props.saving} isDisabled={props.loading || props.saving || props.pending} onClick={props.onSave}>保存</VButton>{mode === "run" && active ? <VButton className={quiet} icon={<Square size={12}/>} isPending={props.pending || Boolean(run?.stopRequested)} isDisabled={props.pending || Boolean(run?.stopRequested)} onClick={props.onStop}>{run?.stopRequested ? "正在停止" : "停止"}</VButton> : <VButton variant="primary" className={primary} icon={<Play size={12}/>} isPending={props.pending} isDisabled={props.loading || props.saving || props.pending} onClick={props.onStart}>{mode === "design" ? "试运行" : "开始运行"}</VButton>}</span></div> : null}
  </div>;

  const canvas = <div className={styles.part39}>{compactToolbar}{props.error ? <div className={styles.part41}>流程暂未读取成功，请重新读取。</div> : editorVisible ? <>
    <div className={styles.part42}><span className={styles.part43}><GitBranch size={13}/>{mode === "design" ? "流程编排" : "执行过程"}<span className={styles.part44}>{props.loading ? <VSkeleton className={styles.pendingSaved}/> : <>· {currentFlow?.steps.length} 个步骤</>}</span></span>{mode === "design" ? <VButton variant="ghost" className={styles.part45} icon={<Plus size={13}/>} onClick={props.onAddStep}>添加步骤</VButton> : <span className={styles.part46}>{run ? run.stopRequested && run.status === "running" ? "正在停止" : statusLabel[run.status] : "尚未开始"}</span>}</div>
    <div className={styles.part47}><FlowEditor loading={props.loading} flow={currentFlow} selectedId={props.selectedId || currentFlow?.steps[0]?.id || ""} mode={mode} run={run} members={props.members} onSelect={selectStep} onAdd={props.onAddStep}/></div>
    {mode === "run" && run && <div className={styles.part48}><VTabs aria-label={isZh ? "运行内容" : "Run content"} value={bottomTab} onValueChange={setBottomTab} items={[{ id: "messages", label: "协作记录" }, { id: "artifacts", label: "产物" }]} listClassName="!border-0 !bg-transparent !p-0" triggerClassName="!px-2.5"/>{bottomTab === "messages" ? <div className={styles.part49} aria-live="polite">{run.messages.map((message,index) => <p key={index} className={styles.part50}><span className={styles.part44}>{String(index+1).padStart(2,"0")}</span>{message}</p>)}</div> : run.status === "completed" || run.status === "waiting" || run.attempts?.some(attempt => attempt.status === "completed") ? <VButton variant="ghost" onClick={props.onArtifact} className={styles.part51} icon={<FileText size={15}/>}>查看产物</VButton> : <p className={styles.part52}>完成相关步骤后，产物会显示在这里。</p>}</div>}
  </> : <WorkflowStart lang={lang} loading={props.loading} onTemplate={props.onTemplate} onCreate={props.onCreate}/> }</div>;

  return <div aria-busy={props.loading || undefined} data-team-workspace-loading={props.loading || undefined} className={styles.part53}>
    {props.loading && <span role="status" className={styles.srOnly}>{props.loadingLabel || "正在读取流程…"}</span>}
    {props.notice && <div role="status" className={styles.part54}><span>{props.notice}</span><VButton variant="ghost" className={styles.part45} onClick={props.onDismiss}>关闭提示</VButton></div>}
    {props.error && <div role="alert" className={styles.part55}><span>{props.error}</span><VButton variant="ghost" onClick={props.onReload}>重新读取</VButton></div>}
    <main inert={props.loading || undefined} className={styles.part56}><VCanvasWorkbenchPage hideHeader chrome="embedded" lang={lang} title={isZh ? "团队流程工作台" : "Team workflow workbench"} ariaLabel={isZh ? "团队流程工作台" : "Team workflow workbench"} domainRecipe="generic-team-workspace" className={styles.part57} layoutId={WORKBENCH_LAYOUT_IDS.teams} resize={{ sidebar:{id:"flows",defaultWidth:224,minWidth:200,maxWidth:280},aside:{id:"flow-inspector",defaultWidth:312,minWidth:280,maxWidth:400} }} rail={rail} railClassName="!overflow-hidden !rounded-none !border-0" canvas={canvas} canvasClassName="!rounded-none !border-0 !bg-[var(--vui-surface-chat)]" inspector={props.inspector} inspectorClassName="!rounded-none !border-0 !border-l !border-[var(--vui-border-subtle)] !bg-[var(--vui-surface-chat)]" responsive={{enabled:true,rail:{label:"流程与成员",open:railOpen,onOpenChange:setRailOpen},inspector:{label:mode === "design" ? "节点配置" : "运行详情",open:props.inspectorOpen,onOpenChange:props.onInspectorOpen}}}/></main>
  </div>;
}
