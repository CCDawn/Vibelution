import { useState } from "react";
import type { TeamResearchLedgerWorkflow } from "../../api/teamResearchLedger";
import { VButton, VStatusChip } from "../../components/vui";
import { TeamResearchHandoffPanel } from "./TeamResearchHandoffPanel";
import styles from "./TeamResearchWorkflow.module.css";

export const phases = {
  collecting: ["回收中", "Collecting"],
  verified: ["结果已校验", "Verified"],
  reviewing: ["复核中", "Reviewing"],
  review_ready: ["待验收", "Ready for review"],
  recorded: ["已入库", "Recorded"],
  drafted: ["下一轮已起草", "Next round drafted"],
  blocked: ["回收受阻", "Blocked"],
} as const;

export function TeamResearchWorkflow({ data, lang, onRound }: {
  data: TeamResearchLedgerWorkflow;
  lang: "zh" | "en";
  onRound: (id: string) => void;
}) {
  const [showHandoff, setShowHandoff] = useState(false);
  const run = data.automation;
  if (!run || run.teamId !== data.teamId || !Object.hasOwn(phases, run.stage)) return null;
  const project = data.projects.find(item => item.rounds.some(row => row.roundId === run.roundId));
  const current = project?.rounds.find(item => item.roundId === run.roundId);
  if (!project || !current) return null;
  const zh = lang === "zh";
  const next = project.rounds.find(item => item.roundId === run.nextRoundId);
  return (
    <>
      <div className={styles.flowControls} data-testid="research-automation" data-stage={run.stage}>
        <strong>{zh ? "科研工作流" : "Research workflow"}</strong>
        <span>{zh ? "已回收" : "Collected"} {run.completedLanes}/{run.totalLanes}</span>
        <VStatusChip tone={run.stage === "blocked" ? "danger" : run.knowledgeId ? "success" : "neutral"}>
          {phases[run.stage][zh ? 0 : 1]}
        </VStatusChip>
        <VButton variant="secondary" density="compact" onPress={() => onRound(run.roundId)}>
          {zh ? "查看本轮" : "Current round"}
        </VButton>
        {run.knowledgeId && <span>{zh ? "团队知识库" : "Team knowledge"} · {run.knowledgeId}</span>}
        {next && <VButton variant="secondary" density="compact" onPress={() => onRound(next.roundId)}>
          {zh ? "查看下一轮" : "Next round"}
        </VButton>}
        <VButton variant="secondary" density="compact" data-testid="research-handoff-toggle"
          aria-expanded={showHandoff} onPress={() => setShowHandoff(value => !value)}>
          {showHandoff ? (zh ? "收起交接" : "Hide handoff") : (zh ? "交接摘要" : "Handoff")}
        </VButton>
        <time dateTime={run.updatedAt}>{new Date(run.updatedAt).toLocaleString(zh ? "zh-CN" : "en-US")}</time>
      </div>
      {showHandoff && <TeamResearchHandoffPanel
        key={[run.teamId, run.roundId, run.updatedAt, current.updatedAt, next?.updatedAt].join("/")}
        run={run} current={current} next={next} lang={lang}
      />}
    </>
  );
}
