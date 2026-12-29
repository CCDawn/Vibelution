import { useState } from "react";
import { CheckCircle2, Circle, CircleAlert, FlaskConical, Lightbulb, LoaderCircle, PauseCircle, ScanSearch, ShieldCheck, Waypoints } from "lucide-react";
import type { Competition, CouncilAnswers, CouncilRound, CouncilState, MonitorReceipt, NativeReceipt, ResearchState } from "../../api/kaggle";
import { VButton } from "../../components/vui";
import { LayoutPair, ScoreChart, routeName } from "./SquaresPlots";
import { SquaresRoundCode } from "./SquaresCodePanel";
import { RoundScores, SquaresEvolutionTrials } from "./SquaresEvolutionPanel";
import styles from "./SquaresMonitor.styles";

const members = [
  ["method", "方法研究员", "Method", Lightbulb],
  ["engineer", "实验工程师", "Engineer", FlaskConical],
  ["critic", "质疑者", "Critic", ScanSearch],
  ["reviewer", "独立评审员", "Reviewer", ShieldCheck],
  ["lead", "科研负责人", "Lead", Waypoints],
] as const;
type Role = keyof CouncilAnswers;

function result(answers: CouncilAnswers, role: Role, zh: boolean, evolution: boolean) {
  switch (role) {
    case "method":
    case "engineer": return (role==="method" ? "A · " : "B · ") + (routeName(answers[role]?.route,zh) ?? "—");
    case "critic": return answers.critic && (zh ? "质疑 " : "Challenges ") + answers.critic.challenge;
    case "reviewer": {
      const verdict = answers.reviewer?.verdict;
      if (!verdict) return;
      if (verdict === "neither") return zh ? "均否决" : "Neither admitted";
      return (zh ? "准入 " : "Admits ") + (verdict === "both" ? "A / B" : verdict);
    }
    case "lead": return answers.lead && (answers.lead.choice === "stop" ? (zh?"停止":"Stop") :
      (evolution ? (zh ? "偏好 " : "Prefers ") : (zh ? "选择 " : "Chose ")) + answers.lead.choice);
  }
}

type MonitorProps = {
  item: Competition; council: CouncilState; status: ResearchState["status"];
  runId: string; baseline?: number; zh: boolean; receipts: NativeReceipt[]; decision?: NativeReceipt|null;
};
export function MemberProgress({ row, phase, status, zh, receipts, decision, evolution }: {
  row: CouncilRound; phase: string; evolution: boolean;
  receipts: Array<MonitorReceipt & Partial<NativeReceipt>>;
  decision?: (MonitorReceipt & Partial<NativeReceipt>) | null;
} & Pick<MonitorProps, "status"|"zh">) {
  const [expanded, expand] = useState<Role>();
  const done = members.filter(([role])=>row.answers[role]).length;
  const running = status === "running";
  return <div className={styles.agents}>
    <div className={styles.header}>
      <strong>{zh ? "智能体进展" : "Agent progress"}</strong>
      <span aria-live="polite">{done} / 5 {zh ? "已完成" : "complete"}</span>
    </div>
    <div className={styles.steps} aria-hidden="true">
      {members.map(([role])=><span key={role} className={row.answers[role] ? styles.complete :
        running && phase === role ? styles.active : styles.step}/>)}
    </div>
    {members.map(([role, cn, en, Icon])=>{
      const name=zh?cn:en;
      const turns = receipts.filter(t=>t.round===row.round && t.role===role);
      const active = phase===role && !row.answers[role];
      const live = decision?.round === row.round && decision.role === role ? decision : null;
      const latest = live ?? turns.at(-1);
      const attempts = turns.length + (live && (!live.taskId || !turns.some(t=>t.taskId===live.taskId)) ? 1 : 0);
      const retry = attempts > 1 ? (zh ? `重试 ${attempts-1} 次` : `${attempts-1} retries`) : "";
      const failed = active && status==="blocked";
      const paused = active && status==="paused";
      const answer = row.answers[role];
      const finished = status==="completed" || status==="stopped";
      const State = answer ? CheckCircle2 : failed ? CircleAlert : paused ? PauseCircle : active && running ? LoaderCircle : Circle;
      const state = answer ? (zh?"已完成":"Done") : failed ? (zh?"需处理":"Blocked") :
        paused ? (zh?"已暂停":"Paused") : active && running ? (zh?"进行中":"Active") :
        finished ? (zh?"未完成":"Unfinished") : (zh?"等待":"Waiting");
      const usage = turns.reduce((n,t)=>n+(t.inputTokens??0)+(t.outputTokens??0),0);
      return <div key={role}>
        <div className={styles.member}>
          <VButton variant={expanded===role?"secondary":"ghost"} aria-expanded={expanded===role}
            icon={<Icon size={16}/>} onPress={()=>expand(expanded===role?undefined:role)}>{name}</VButton>
          <div className={styles.memberInfo}>
            <span className={styles.small}>{result(row.answers,role,zh,evolution) ?? "—"}</span>
            {retry && <span className={styles.warn}>{retry}</span>}
          </div>
          <span className={answer ? styles.ok : failed ? styles.warn : active ? styles.highlight : styles.small}>
            <span className={styles.status}><State size={15} className={State===LoaderCircle?styles.spin:undefined}/>{state}</span>
          </span>
        </div>
        {expanded===role && <div className={styles.answer}>
          <strong>{name} · {state}</strong>
          {latest?.modelId && <span className={styles.small}>{latest.modelId} · {attempts} {zh?"次调用":"calls"} · {usage.toLocaleString()} {zh?"已记录 tokens":"recorded tokens"}</span>}
          {answer && ("hypothesis" in answer ? <><p>{answer.hypothesis}</p><p>{answer.falsifier}</p></> :
            "counterexample" in answer ? <><p>{answer.counterexample}</p><p>{answer.test}</p></> :
            <p>{answer.reason}</p>)}
        </div>}
      </div>;
    })}
  </div>;
}

export function SquaresMonitor(props: MonitorProps) {
  const {item,council,zh,runId,baseline,status}=props;
  const evolution = council.evolution === true;
  const [selected,select] = useState<number>();
  const latest=council.rounds.at(-1);
  const row=council.rounds.find(r=>r.round===selected) ?? latest;
  if (!row) return <div role="status">{zh?"等待首轮任务":"Waiting for the first round"}</div>;
  const ready = row.adaptive?.verificationRunId && row.fixed?.verificationRunId &&
    row.adaptive.score!=null && row.fixed.score!=null;
  const phase = row===latest ? council.phase : "done";
  return <div className={styles.body}>
    <div className={styles.header}>
      <div className={styles.row} role="group" aria-label={zh ? "实验轮次" : "Experiment rounds"}>{[1,2,3].map(n=>
        <VButton key={n} variant={row.round===n?"primary":"secondary"} aria-pressed={row.round===n}
          isDisabled={!council.rounds.some(r=>r.round===n)}
          onPress={()=>select(n===latest?.round ? undefined : n)}>{zh?`第 ${n} 轮`:`Round ${n}`}</VButton>
      )}</div>
      {row!==latest && <VButton variant="ghost" onPress={()=>select(undefined)}>{zh?"跟随最新一轮":"Follow latest"}</VButton>}
    </div>
    <div className={styles.columns}>
      <div className={styles.left}>
        <MemberProgress key={row.round} row={row} phase={phase} status={status} zh={zh} receipts={props.receipts}
          decision={props.decision} evolution={evolution}/>
        <ScoreChart rounds={council.rounds} baseline={baseline} zh={zh} evolution={evolution}/>
        {evolution && <RoundScores round={row} zh={zh} />}
      </div>
      {evolution ? <div className={styles.left} key={row.round}>
        <SquaresEvolutionTrials round={row} runningFixed={phase === "fixed" && status === "running"} zh={zh} />
        {ready && <LayoutPair item={item} runId={runId} round={row} zh={zh} evolution />}
        <SquaresRoundCode round={row} zh={zh} roleLabel={role => {
          const member = members.find(([key]) => role === key);
          return member?.[zh ? 1 : 2] ?? role;
        }} />
      </div> : ready ? <LayoutPair key={row.round} item={item} runId={runId} round={row} zh={zh}/> :
        <div className={styles.figures}>
          <div className={styles.empty}>
            <div>{zh?"本轮配对结果":"Round results"}</div>
            {(["adaptive","fixed"] as const).map(arm=>
              <strong key={arm} className={arm==="adaptive"?styles.highlight:styles.ok}>
                {arm==="adaptive" ? (zh?"团队选路":"Team") : (zh?"固定对照":"Control")} · {row[arm]?.score?.toFixed(6) ??
                  (row[arm]?.outcome==="failed" ? (zh?"失败":"Failed") : phase===arm && status==="running" ? (zh?"求解与复核中":"Verifying") : "—")}
              </strong>)}
            <small>{status==="running" ? (zh?"两组复核后显示布局":"Layouts appear after verification") :
              (zh?"本轮暂无已复核的配对布局":"No verified pair")}</small>
          </div>
        </div>}
    </div>
  </div>;
}
