import styles from "./GenericWorkflowWorkspace.styles";
import { useEffect, useState, type ReactNode } from "react";
import { Check, FileText, Play, Plus } from "lucide-react";
import { VButton, VConfirmDialog, VDialog, VInput, VRouteLinkButton, VSelect, VTextarea } from "../../../components/vui";
import type { Team } from "../../../api/types";
import { useShellI18n } from "../../../i18n/useShellI18n";
import { WorkflowDesignFields, WorkflowDesignFooter, WorkflowInspectorFrame } from "./WorkflowInspector";
import { WorkflowWorkspaceLoading } from "./WorkflowWorkspaceLoading";
import { TaskEvidence } from "../TeamEvidence";
import { WorkbenchShell } from "./WorkbenchShell";
import { agentCenterConfigRoute } from "../../agentCenterRoutes";
import { workflowTeamParams } from "./workspaceRouteModel";
import { WorkflowArtifactDialog } from "./WorkflowArtifactDialog";
import { useWorkflowWorkspace } from "./useWorkflowWorkspace";
import { createWorkflow, workflowTemplateOptions } from "./workflowTemplates";
import { copyFlow, KIND_LABEL, memberName, missingInputLabels, workflowMembers, type Flow, type InputField, type Step } from "./workflowModel";
const primary = styles.surface1;
const field = styles.text1;
const muted = styles.text2;
const statusLabel = { running: "运行中", waiting: "等待确认", completed: "已完成", failed: "执行失败", stopped: "已停止" } as const;
function SectionTitle({ children, extra }: {
    children: ReactNode;
    extra?: ReactNode;
}) {
    return <div className={styles.row1}><h3 className={styles.heading1}>{children}</h3>{extra}</div>;
}
function Field({ label, children }: {
    label: string;
    children: ReactNode;
}) {
    return <div className={styles.grid1}><div className={styles.caption1}>{label}</div>{children}</div>;
}
type Props = {
    team: Team;
    teams: {
        id: string;
        label: string;
    }[];
    onTeam: (id: string) => void;
    onTaskHome?: () => void;
    onDiscussion: () => void;
    onHistory: () => void;
    onResearchLedger: () => void;
};
export function GenericWorkflowWorkspace({ team, teams, onTeam, onTaskHome, onDiscussion, onHistory, onResearchLedger }: Props) {
    const { lang } = useShellI18n();
    const isZh = lang === "zh";
    const workspace = useWorkflowWorkspace(team.teamId);
    const { flows, flow, runs, run, dirty, editFlow } = workspace;
    const flowId = flow?.id || "";
    const members = workflowMembers(team);
    const ownerName = (id: string) => memberName(id, members);
    const [mode, setMode] = useState<"design" | "run">("design");
    const [selectedId, setSelectedId] = useState("");
    const [launchFlow, setLaunchFlow] = useState<Flow | null>(null);
    const [launchTeamId, setLaunchTeamId] = useState("");
    const [launchKey, setLaunchKey] = useState("");
    const firstOwner = launchFlow?.steps.find(step => step.kind === "agent")?.owner || "";
    const [values, setValues] = useState<Record<string, string>>({});
    const [formError, setFormError] = useState("");
    const [notice, setNotice] = useState("");
    const [feedback, setFeedback] = useState({ scope: "", text: "" });
    const reviewScope = JSON.stringify([team.teamId, run?.id, run?.revision]);
    const reason = feedback.scope === reviewScope ? feedback.text : "";
    const returnTo = run?.flow.steps[run.current]?.returnTo;
    const delivery = run?.flow.steps.find(item => item.id === returnTo);
    const [showCreate, setShowCreate] = useState(false);
    const [newName, setNewName] = useState("");
    const [createTemplate, setCreateTemplate] = useState("blank");
    const [showAddStep, setShowAddStep] = useState(false);
    const [stepName, setStepName] = useState("");
    const [stepKind, setStepKind] = useState<"agent" | "human">("agent");
    const [directory, setDirectory] = useState<{ memberId?: string } | null>(null);
    const selectedMember = members.find(member => member.id === directory?.memberId);
    const [showArtifact, setShowArtifact] = useState(false);
    const [deleteStepId, setDeleteStepId] = useState("");
    const [inspectorOpen, setInspectorOpen] = useState(false);
    useEffect(() => { setLaunchFlow(null); setFormError(""); setNotice(""); setDirectory(null); }, [team.teamId, flowId]);
    const displayedFlow = mode === "run" && run ? run.flow : flow;
    const step = displayedFlow?.steps.find(item => item.id === selectedId) ?? displayedFlow?.steps[0];
    const active = run?.status === "running" || run?.status === "waiting";
    const currentAttempt = run?.attempts?.filter(item => item.nodeId === run.flow.steps[run.current]?.id).at(-1);
    const currentSessionUrl = currentAttempt?.sessionId ? `/chat?${new URLSearchParams({ session: currentAttempt.sessionId, turn: currentAttempt.turnId })}` : "";
    function selectFlow(id: string) { workspace.selectFlow(id); setSelectedId(""); setNotice(""); setInspectorOpen(false); }
    function editStep(patch: Partial<Step>) { editFlow(current => ({ ...current, steps: current.steps.map(item => item.id === (selectedId || current.steps[0]?.id) ? { ...item, ...patch } : item) })); }
    function editField(id: string, patch: Partial<InputField>) { editFlow(current => ({ ...current, fields: current.fields.map(item => item.id === id ? { ...item, ...patch } : item) })); }
    async function save() { const saved = await workspace.save(); if (saved)
        setNotice("流程已保存。"); }
    async function openRun() {
        const saved = await workspace.save();
        if (!saved)
            return;
        setLaunchFlow(copyFlow(saved));
        setLaunchTeamId(team.teamId);
        setLaunchKey(crypto.randomUUID());
        setValues({});
        setFormError("");
    }
    function updateValue(id: string, value: string) { setValues(current => ({ ...current, [id]: value })); setLaunchKey(crypto.randomUUID()); }
    async function startRun() {
        if (!launchFlow || launchTeamId !== team.teamId || launchFlow.id !== flowId)
            return;
        const missing = missingInputLabels(launchFlow, values);
        if (missing.length) {
            setFormError(`请填写：${missing.join("、")}`);
            return;
        }
        const started = await workspace.start(launchFlow, values, launchKey);
        if (started) {
            setMode("run");
            setLaunchFlow(null);
            setSelectedId(started.flow.steps[started.current]?.id || "input");
            setInspectorOpen(false);
        }
    }
    async function reviseRun() {
        const revised = await workspace.command("revise", reason.trim());
        if (revised) {
            setSelectedId(revised.flow.steps[revised.current].id);
            setFeedback({ scope: "", text: "" });
        }
    }
    async function confirmRun() {
        const continued = await workspace.command("confirm");
        if (continued)
            setSelectedId(continued.flow.steps[continued.current]?.id || "deliver");
    }
    function addField() {
        editFlow(current => ({ ...current, fields: [...current.fields, { id: `field-${crypto.randomUUID()}`, label: "新输入项", kind: "text", required: false, options: [] }] }));
    }
    function createFlow() {
        if (!newName.trim())
            return;
        workspace.addFlow(createWorkflow(newName, createTemplate, members));
        setMode("design");
        setSelectedId("");
        setInspectorOpen(false);
        setShowCreate(false);
    }
    function addStep() {
        if (!stepName.trim())
            return;
        const id = `step-${crypto.randomUUID()}`;
        editFlow(current => { const steps = [...current.steps]; steps.splice(Math.max(1, steps.length - 1), 0, { id, label: stepName.trim(), kind: stepKind, owner: stepKind === "human" ? "用户" : members.find(member => member.available)?.id || "", instruction: "" }); return { ...current, steps }; });
        setSelectedId(id);
        setShowAddStep(false);
        setInspectorOpen(true);
    }
    function moveStep(direction: -1 | 1) {
        editFlow(current => { const steps = [...current.steps]; const index = steps.findIndex(item => item.id === selectedId); const target = index + direction; if (index < 1 || target < 1 || target >= steps.length - 1)
            return current; [steps[index], steps[target]] = [steps[target], steps[index]]; return { ...current, steps }; });
    }
    if (workspace.loading && !flow) return <WorkflowWorkspaceLoading teamId={team.teamId} teams={teams}/>;
    const inspector = displayedFlow && <WorkflowInspectorFrame title={mode === "design" ? (isZh ? "节点配置" : "Node configuration") : (isZh ? "运行详情" : "Run details")} detail={mode === "design" ? step ? KIND_LABEL[step.kind] : "流程配置" : run ? run.stopRequested && run.status === "running" ? "正在停止" : statusLabel[run.status] : "准备运行"} footer={
      mode === "design" ? <WorkflowDesignFooter lang={lang} step={step} saving={workspace.saving} dirty={dirty} pending={workspace.pending} onSave={() => { void save(); }} onMove={moveStep} onDelete={() => setDeleteStepId(selectedId)}/> : run?.status === "waiting" ? <><VButton density="normal" variant="primary" className={[primary, styles.row6].filter(Boolean).join(" ")} isPending={workspace.pending} isDisabled={workspace.pending} onClick={confirmRun} icon={<Check size={15}/>}>确认并继续</VButton><VButton density="normal" isDisabled={workspace.pending || Boolean(returnTo && !reason.trim())} onClick={reviseRun}>退回补充</VButton></> : run?.status === "failed" ? <VButton density="normal" variant="primary" className={[primary, styles.control3].filter(Boolean).join(" ")} isPending={workspace.pending} isDisabled={workspace.pending} onClick={() => void workspace.command("retry")}>重试当前步骤</VButton> : run?.status === "completed" ? <VButton density="normal" variant="primary" className={[primary, styles.control3].filter(Boolean).join(" ")} onClick={() => setShowArtifact(true)} icon={<FileText size={14}/>}>查看交付文档</VButton> : !active ? <VButton density="normal" variant="primary" className={[primary, styles.control3].filter(Boolean).join(" ")} onClick={openRun} icon={<Play size={14}/>}>开始新运行</VButton> : <span className={[styles.caption5, muted].filter(Boolean).join(" ")}>执行记录会随流程更新</span>
    }>
      {mode === "design" && step ? <>
        <WorkflowDesignFields lang={lang} flow={displayedFlow} step={step} members={members} onStep={editStep} onField={editField} onAddField={addField} onRemoveField={id => editFlow(current => ({ ...current, fields: current.fields.filter(item => item.id !== id) }))}/>
      </> : mode === "run" && run ? <>
        <div><SectionTitle>本次任务</SectionTitle><dl className={styles.grid4}>{run.flow.fields.map(item => <div key={item.id}><dt className={[styles.caption5, muted].filter(Boolean).join(" ")}>{item.label}</dt><dd className={styles.text4}>{run.values[item.id] || "未填写"}</dd></div>)}</dl></div>
        {step && <div className={styles.control2}><SectionTitle>所选步骤</SectionTitle><p className={styles.text5}>{step.label}</p><p className={[styles.caption6, muted].filter(Boolean).join(" ")}>{KIND_LABEL[step.kind]} · {ownerName(step.owner)}</p><p className={[styles.caption7, muted].filter(Boolean).join(" ")}>{step.instruction || "此步骤没有额外执行要求。"}</p></div>}
        <div className={styles.control2}><SectionTitle>当前步骤</SectionTitle><p className={styles.text5}>{run.status === "completed" ? "所有步骤已完成" : run.flow.steps[run.current]?.label || "等待执行"}</p><p className={[styles.caption7, muted].filter(Boolean).join(" ")}>{run.status === "waiting" ? "当前步骤等待确认，请按执行要求检查后继续。" : run.status === "failed" ? "本次步骤执行失败，输入与已完成记录已保留。请查看错误后重试。" : run.status === "completed" ? "交付文档和执行记录可在下方查看。" : run.status === "stopped" ? "本次运行已停止，输入与执行记录已保留。" : "团队正在执行，你可以查看过程记录。"}</p></div>
        {run.status === "waiting" && <div className={styles.grid5}>
          <VButton variant="secondary" onClick={() => setShowArtifact(true)}>查看交付与复核</VButton>
          <Field label={delivery ? "退回给 " + ownerName(delivery.owner) + " 补做并重新复核" : "退回上一步"}>
            <VTextarea aria-label="退回原因" rows={3} maxLength={1000} value={reason} className={styles.feedback}
              placeholder={delivery ? "退回时必填，请说明缺口及需要补充的证据" : "退回原因（可选）"}
              onChange={event => setFeedback({ scope: reviewScope, text: event.target.value })}/>
          </Field>
        </div>}
        {!!run.revisionNotes?.length && <div className={styles.grid4}>
          <SectionTitle>退回记录</SectionTitle>
          {run.revisionNotes.map(note => {
            const attempt = run.attempts?.find(item => item.key === note.deliveryKey);
            return <div key={note.deliveryKey} className={styles.control2}>
              <p className={styles.text4}>{note.reason}</p>
              {attempt && <VRouteLinkButton variant="ghost" to={"/chat?" + new URLSearchParams({ session: attempt.sessionId, turn: attempt.turnId })}>
                {ownerName(attempt.agentId)} · 第 {attempt.number} 次交付
              </VRouteLinkButton>}
            </div>;
          })}
        </div>}
        {run.error && <div className={styles.grid1}><p role="alert" className={styles.caption8}>{run.error}</p>{currentSessionUrl && <VRouteLinkButton to={currentSessionUrl} variant="ghost">打开原生会话</VRouteLinkButton>}</div>}<p className={[styles.caption4, muted].filter(Boolean).join(" ")}>运行使用启动时保存的流程，后续设计修改留在草稿中。</p>
      </> : <><p className={[styles.text6, muted].filter(Boolean).join(" ")}>开始一次运行，填写这条流程定义的输入。</p><div className={styles.grid5}>{displayedFlow.fields.map(item => <div key={item.id} className={styles.row3}><span>{item.label}</span><span className={[styles.caption5, muted].filter(Boolean).join(" ")}>{item.required ? "必填" : "选填"}</span></div>)}</div></>}
  </WorkflowInspectorFrame>;
    return <><WorkbenchShell flows={flows} flow={flow} run={run} runs={runs} mode={mode} selectedId={selectedId} dirty={dirty} inspector={inspector} notice={notice} teamId={team.teamId} teams={teams} onTeam={onTeam} members={members} onTaskHome={onTaskHome} onDiscussion={onDiscussion} onHistory={onHistory} onResearchLedger={onResearchLedger} saving={workspace.saving} pending={workspace.pending} loading={workspace.loading} error={workspace.error} onReload={workspace.reload} inspectorOpen={inspectorOpen} onInspectorOpen={setInspectorOpen} onMode={value => { setMode(value); setInspectorOpen(false); }} onFlow={selectFlow} onStep={setSelectedId} onRun={id => { const item = runs.find(entry => entry.id === id); workspace.selectRun(id); setSelectedId(item?.flow.steps[Math.min(item.current, item.flow.steps.length - 1)]?.id || "input"); }} onSave={() => save()} onStart={openRun} onStop={() => void workspace.command("stop")} onCreate={() => { setNewName(""); setCreateTemplate("blank"); setShowCreate(true); }} onTemplate={id => { setNewName(workflowTemplateOptions.find(item => item.id === id)?.label.replace(/模板$/, "") || ""); setCreateTemplate(id); setShowCreate(true); }} onAddStep={() => { setStepName(""); setShowAddStep(true); }} onMembers={memberId => setDirectory({ memberId })} onArtifact={() => setShowArtifact(true)} onDismiss={() => setNotice("")}/>
    <VDialog className={styles.control4} open={Boolean(launchFlow)} onOpenChange={open => { if (!open)
        setLaunchFlow(null); }} title={isZh ? "开始一次运行" : "Start a run"} description={launchFlow?.name} size="lg" footer={<><VButton density="normal" onClick={() => setLaunchFlow(null)}>取消</VButton><VButton type="submit" form="launch-form" density="normal" variant="primary" className={primary} isPending={workspace.pending} isDisabled={workspace.pending} icon={<Play size={14}/>}>开始运行</VButton></>}>
      <form id="launch-form" onSubmit={event => { event.preventDefault(); startRun(); }} className={styles.grid6}>
        {launchFlow?.fields.map(item => <div key={item.id} className={styles.grid5}><label htmlFor={`run-${item.id}`} className={styles.text7}>{item.label}{item.required && <span className={styles.text8} aria-label={isZh ? "必填" : "Required"}>*</span>}</label>{item.kind === "paragraph" ? <VTextarea id={`run-${item.id}`} aria-label={item.label} aria-required={item.required} value={values[item.id] || ""} onChange={event => updateValue(item.id, event.target.value)} rows={4} placeholder={`请输入${item.label}`} className={styles.text9}/> : item.kind === "select" ? <VSelect id={`run-${item.id}`} aria-label={item.label} selectedKey={values[item.id] || null} placeholder={`请选择${item.label}`} options={item.options.map(option => ({ id: option, label: option }))} onSelectionChange={key => updateValue(item.id, String(key))}/> : <VInput id={`run-${item.id}`} aria-label={item.label} aria-required={item.required} value={values[item.id] || ""} onChange={event => updateValue(item.id, event.target.value)} placeholder={`请输入${item.label}`} className={field}/>}</div>)}
        {launchFlow && launchTeamId === team.teamId && launchFlow.fields.some(item => item.id === "goal") &&
          <TaskEvidence key={team.teamId} teamId={team.teamId} zh={isZh} goal={values.goal || ""}
            agentId={firstOwner} agentName={ownerName(firstOwner)} sources={values.sources || ""}
            onChange={launchFlow.fields.some(item => item.id === "sources" && item.kind === "paragraph")
              ? value => updateValue("sources", value) : undefined} />}
        {launchFlow?.fields.length === 0 && <p className={[styles.text6, muted].filter(Boolean).join(" ")}>此流程无需额外输入，可以直接开始。</p>}
        {(formError || workspace.error) && <p role="alert" className={styles.surface3}>{formError || workspace.error}</p>}
      </form>
    </VDialog>
    <VDialog className={styles.control4} open={showCreate} onOpenChange={setShowCreate} title={isZh ? "创建你的流程" : "Create your flow"} description="定义入口、协作步骤和交付结果。" footer={<><VButton onClick={() => setShowCreate(false)}>取消</VButton><VButton variant="primary" className={primary} isDisabled={!newName.trim()} disabledReason="请先填写流程名称" onClick={createFlow}>创建流程</VButton></>}><div className={styles.grid6}><Field label="流程名称"><VInput aria-label={isZh ? "流程名称" : "Flow name"} value={newName} onChange={event => setNewName(event.target.value)} placeholder={isZh ? "给流程起一个名字" : "Name this flow"} className={field}/></Field><Field label="起点"><VSelect aria-label={isZh ? "流程起点" : "Flow start"} selectedKey={createTemplate} onSelectionChange={key => setCreateTemplate(String(key))} options={workflowTemplateOptions}/></Field></div></VDialog>
    <VDialog className={styles.control4} open={showAddStep} onOpenChange={setShowAddStep} title={isZh ? "添加步骤" : "Add step"} description="配置后，步骤会加入当前流程。" footer={<><VButton onClick={() => setShowAddStep(false)}>取消</VButton><VButton variant="primary" className={primary} isDisabled={!stepName.trim()} disabledReason="请先填写步骤名称" onClick={addStep}>添加步骤</VButton></>}><div className={styles.grid6}><Field label="步骤名称"><VInput aria-label={isZh ? "新步骤名称" : "New step name"} value={stepName} onChange={event => setStepName(event.target.value)} placeholder={isZh ? "例如：核对数据" : "e.g. Verify data"} className={field}/></Field><Field label="步骤类型"><VSelect aria-label={isZh ? "新步骤类型" : "New step type"} selectedKey={stepKind} onSelectionChange={key => setStepKind(key as "agent" | "human")} options={[{ id: "agent", label: "Agent 任务" }, { id: "human", label: "人工确认" }]}/></Field></div></VDialog>
    <VDialog className={styles.control4} open={Boolean(directory && (!directory.memberId || selectedMember))}
      onOpenChange={open => { if (!open) setDirectory(null); }} title={selectedMember ? (isZh ? "成员详情" : "Member details") : (isZh ? "团队成员" : "Team members")}
      footer={selectedMember && (dirty || workspace.saving
        ? <span className={styles.memberDetail}>保存流程后可打开 Agent 管理</span>
        : <VRouteLinkButton to={agentCenterConfigRoute({
            agentId: selectedMember.id, returnLabel: "teams",
            returnTo: `/teams?${workflowTeamParams(new URLSearchParams(), team.teamId)}`,
          })}>在 Agent 管理中查看</VRouteLinkButton>)}>
      <div className={styles.grid6}>
        {(selectedMember ? [selectedMember] : members).map(member => <div key={member.id} className={styles.row7}>
          <span className={styles.grid7} aria-hidden="true">{member.initial}</span>
          <div className={styles.profile}>
            <p className={styles.text7}>{member.name} · {member.available ? "可用" : "不可用"}</p>
            {selectedMember && <p className={styles.memberDetail}>{team.name}</p>}
            {member.detail && <p className={styles.memberDetail}>{member.detail}</p>}
            {selectedMember && member.responsibilities?.map((item, index) => <p key={index} className={styles.memberDetail}>{item}</p>)}
            {selectedMember && displayedFlow && <p className={styles.memberDetail}>
              负责步骤 · {displayedFlow.steps.filter(item => item.owner === member.id).map(item => item.label).join("、") || "未分配"}
            </p>}
          </div>
        </div>)}
        {!members.length && <p>暂无团队成员</p>}
      </div>
    </VDialog>
    <VConfirmDialog open={Boolean(deleteStepId)} onOpenChange={open => { if (!open)
        setDeleteStepId(""); }} title={isZh ? "删除步骤" : "Delete step"} description="删除后需要重新添加才能恢复。已保存的运行记录不会改变。" confirmLabel="删除步骤" onConfirm={() => { editFlow(current => ({ ...current, steps: current.steps.filter(item => item.id !== deleteStepId) })); setSelectedId("input"); setDeleteStepId(""); }}/>
    <WorkflowArtifactDialog teamId={team.teamId} run={run} open={showArtifact} onOpenChange={setShowArtifact}/>
  </>;
}
