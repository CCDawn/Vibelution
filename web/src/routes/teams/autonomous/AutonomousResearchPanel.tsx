import styles from "./AutonomousResearchPanel.styles";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import {
  isFetchJsonHttpError,
  listAutonomousResearchRuns,
  previewAutonomousResearch,
  resumeAutonomousResearch,
  startAutonomousResearch,
  stopAutonomousResearch,
  type Mission,
  type Plan,
  type RoundView,
  type RunView,
} from "../../../api/autonomousResearch";
import { VButton, VChip, VFieldRow, VNativeSelect, VSurface, VTextarea } from "../../../components/vui";
import { ResearchComparison } from "./ResearchComparison";
import { researchCopy, type ResearchCopy } from "./researchCopy";

const initialMission: Mission = { goal: "", domain: "retrieval", mode: "local", maxTrials: 3 };
const singleRoundStages: RunView["stage"][] = ["plan", "propose", "execute", "review", "decide", "done"];
const multiRoundStages: RunView["stage"][] = ["plan", "propose", "challenge", "allocate", "execute", "review", "decide", "done"];
const trialLimits = [1, 2, 3, 4];
const scenarioCandidates = { retrieval: 3, compression: 4 };
const statusTones = {
  running: "info",
  completed: "success",
  failed: "danger",
  blocked: "warning",
  stopped: "neutral",
} as const;

type Action = "preview" | "start" | "resume" | "stop";
type ActionError = { action: Action; detail: string; conflict: boolean; launchUnconfirmed: boolean };
type PanelProps = { teamId: string; lang: string; onBack?: () => void };
type StartIntent = { planHash: string; requestId: string; started: boolean };

function errorDetail(error: unknown) {
  return error instanceof Error ? error.message : "";
}

function newRequestId() {
  if (globalThis.crypto.randomUUID) return globalThis.crypto.randomUUID();
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function PlanSummary({ plan, copy, compact }: { plan: Plan; copy: ResearchCopy; compact?: boolean }) {
  const members = [...plan.members, ...(plan.pool ?? [])];
  return (
    <>
      <p className={styles.goal}>{plan.mission.goal}</p>
      <p className={styles.meta}>
        {copy.domains[plan.mission.domain]} · {copy.modes[plan.mission.mode]} · {copy.trialLimit(plan.mission.maxTrials)}
        {plan.version === 2 && ` · ${copy.roundLimit(plan.mission.maxRounds ?? 1)}`}
      </p>
      {!compact && <dl className={styles.members}>
        {members.map(({ role, name, agentId }) => (
          <div className={styles.member} key={agentId}>
            <dt className={styles.muted}>{copy.roles[role]}</dt>
            <dd className={styles.name}>{name}</dd>
          </div>
        ))}
      </dl>}
    </>
  );
}

function RunStatus({ run, copy }: { run: RunView; copy: ResearchCopy }) {
  return <VChip tone={statusTones[run.status]}>{copy.statuses[run.status]}</VChip>;
}

function decisionLabel(decision: string, copy: ResearchCopy) {
  return decision === "promote" || decision === "retain" || decision === "reject" ? copy.decisions[decision] : decision;
}

function RoundDetails({ round, copy, locale }: { round: RoundView; copy: ResearchCopy; locale: string }) {
  const notes = [
    { label: copy.allocation, text: round.allocation },
    { label: copy.review, text: round.review },
    { label: round.decision ? copy.conclusion : copy.assignment, text: round.reason },
  ].filter(({ text }) => text);

  return (
    <div className={styles.roundBody}>
      <ul aria-label={copy.roles.proposer} className={styles.proposals}>
        {round.proposals.map(({ agentId, name, candidate, reason, error }) => (
          <li key={agentId} className={styles.member}>
            <VSurface tone="inset" className={styles.section}>
              <p className={styles.name}>{name}</p>
              <p className={styles.wrap}>{error ? copy.proposalFailed : candidate || copy.proposalPending}</p>
              {(error || reason) && (
                <details>
                  <summary className={styles.summary}>{copy.roundDetails}</summary>
                  <p className={styles.message}>{error || reason}</p>
                </details>
              )}
            </VSurface>
          </li>
        ))}
      </ul>
      {round.challenge ? (
        <details open={round.challenge.length <= 160}>
          <summary className={styles.summary}>{copy.roles.critic} · {round.critic.name}</summary>
          <p className={styles.message}>{round.challenge}</p>
        </details>
      ) : (
        <p className={styles.meta}>{copy.roles.critic} · {round.critic.name}</p>
      )}
      {round.options.length > 0 && (
        <p className={styles.wrap}><strong>{copy.acceptedCandidates}</strong> · {round.options.join(" · ")}</p>
      )}
      {round.trials.length > 0 && <ResearchComparison trials={round.trials} copy={copy} locale={locale} />}
      {round.sampleResults && Object.keys(round.sampleResults).length > 0 && (
        <details>
          <summary className={styles.summary}>{round.trials[0]?.evidence.metrics[0]?.unit === "bytes" ? copy.sampleBytes : copy.sampleRanks}</summary>
          {Object.entries(round.sampleResults).map(([name, values]) => (
            <p key={name} className={styles.wrap}><strong>{name}</strong> · {values.join(" / ")}</p>
          ))}
        </details>
      )}
      {notes.length > 0 && (
        <details>
          <summary className={styles.summary}>{copy.roundDetails}</summary>
          <dl className={styles.verdict}>
            {notes.map(({ label, text }) => (
              <div key={label}><dt className={styles.title}>{label}</dt><dd className={styles.message}>{text}</dd></div>
            ))}
          </dl>
        </details>
      )}
    </div>
  );
}

function MultiRoundProgress({ run, copy, locale }: { run: RunView; copy: ResearchCopy; locale: string }) {
  const rounds = run.rounds ?? [];
  const latest = rounds.at(-1);
  const { maxRounds, maxTrials } = run.plan.mission;
  const activeRole = run.stage === "review" ? "reviewer"
    : run.stage === "allocate" || run.stage === "decide" ? "lead"
    : run.stage === "execute" ? "executor" : null;
  const activeName = run.stage === "propose" ? latest?.proposals.filter((p) => !p.candidate && !p.error).map((p) => p.name).join(" · ")
    : run.stage === "challenge" ? latest?.critic.name
    : run.plan.members.find((member) => member.role === activeRole)?.name;
  const { modelCalls = 0, modelLimit = 0 } = run;
  return (
    <div className={styles.section}>
      <div className={styles.controls}>
        {activeName && run.status === "running" && <strong>{copy.stages[run.stage]} · {activeName}</strong>}
        <VChip tone="info">{copy.roundProgress(latest?.number ?? 0, maxRounds ?? 1)}</VChip>
        <VChip>{copy.trialsLeft(Math.max(0, maxTrials - run.trials.length), maxTrials)}</VChip>
        {modelLimit > 0 && <VChip>{copy.modelsLeft(Math.max(0, modelLimit - modelCalls), modelLimit)}</VChip>}
      </div>
      {run.status === "completed" && (
        <div className={styles.section}>
          <strong>{copy.decision} · {decisionLabel(run.decision, copy)}</strong>
          <ResearchComparison trials={run.trials} copy={copy} locale={locale} />
        </div>
      )}
      {!latest && run.status === "running" && <p className={styles.muted}>{copy.awaitingRound}</p>}
      {rounds.slice().reverse().map((round) => (
        <VSurface as="div" tone="row" key={round.number}>
          <details open={round === latest && run.status !== "completed"}>
            <summary className={styles.summary}>
              {copy.round(round.number)}{round.decision && ` · ${decisionLabel(round.decision, copy)}`}
            </summary>
            <RoundDetails round={round} copy={copy} locale={locale} />
          </details>
        </VSurface>
      ))}
    </div>
  );
}

function RunDetails({ run, pending, copy, locale, onTransition }: {
  run: RunView;
  pending: Action | null;
  copy: ResearchCopy;
  locale: string;
  onTransition: (action: "resume" | "stop", run: RunView) => void;
}) {
  const canResume = run.status === "blocked" && !run.stopping;
  const canStop = run.status === "running" || run.status === "blocked";
  const multiRound = run.plan.version === 2;
  const stages = multiRound ? multiRoundStages : singleRoundStages;
  const decisionText = decisionLabel(run.decision, copy);
  return (
    <VSurface as="article" tone="card" padding="normal" className={styles.group}>
      <header className={styles.header}>
        <h3 className={styles.title}>{copy.run}</h3>
        <div className={styles.controls}>
          <RunStatus run={run} copy={copy} />
          {canStop && (
            <VButton variant="danger" isDisabled={pending !== null} isPending={pending === "stop"} onClick={() => onTransition("stop", run)}>
              {copy.stop}
            </VButton>
          )}
          {canResume && (
            <VButton isDisabled={pending !== null} isPending={pending === "resume"} onClick={() => onTransition("resume", run)}>
              {copy.resume}
            </VButton>
          )}
        </div>
      </header>
      <PlanSummary plan={run.plan} copy={copy} compact={multiRound} />
      <ol className={multiRound ? styles.multiRoundStages : styles.stages}>
        {stages.map((stage, index) => (
          <li key={stage} aria-current={run.stage === stage ? "step" : undefined}>
            <div aria-hidden="true" className={index < stages.indexOf(run.stage) || run.status === "completed"
              ? styles.complete
              : stage === run.stage ? styles.current : styles.pending} />
            {copy.stages[stage]}
          </li>
        ))}
      </ol>
      {run.reason && (
        <VSurface as="div" tone="inset" className={styles.wrap}>
          <h4 className={styles.title}>
            {multiRound && !canStop ? copy.endReason : run.status === "completed" ? copy.nextStep : copy.failure}
          </h4>
          <p className={styles.message}>{run.reason}</p>
        </VSurface>
      )}
      {multiRound ? <MultiRoundProgress run={run} copy={copy} locale={locale} /> : (
        <>
          <ResearchComparison trials={run.trials} copy={copy} locale={locale} />
          {(run.review || decisionText) && (
            <dl className={styles.verdict}>
              {run.review && <div><dt className={styles.title}>{copy.review}</dt><dd className={styles.message}>{run.review}</dd></div>}
              {decisionText && <div><dt className={styles.title}>{copy.decision}</dt><dd className={styles.message}>{decisionText}</dd></div>}
            </dl>
          )}
        </>
      )}
    </VSurface>
  );
}

export function AutonomousResearchPanel({ teamId, lang, onBack }: PanelProps) {
  return <TeamResearchContent key={teamId} teamId={teamId} lang={lang} onBack={onBack} />;
}

function TeamResearchContent({ teamId, lang, onBack }: PanelProps) {
  const locale = lang.toLowerCase().startsWith("zh") ? "zh" : "en";
  const copy = researchCopy[locale];
  const [mission, setMission] = useState(initialMission);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [pending, setPending] = useState<Action | null>(null);
  const [actionError, setActionError] = useState<ActionError | null>(null);
  const [selectedRunId, setSelectedRunId] = useState("");
  const busy = useRef(false);
  const intent = useRef<StartIntent | null>(null);
  const queryClient = useQueryClient();
  const queryKey = ["autonomousResearchRuns", teamId] as const;
  const history = useQuery({
    queryKey,
    queryFn: ({ signal }) => listAutonomousResearchRuns(teamId, signal),
    refetchInterval: (query) => query.state.data?.runs.some((run) => run.status === "running") ? 450 : 4_000,
    retry: false,
  });
  const runs = history.data?.runs ?? [];
  const selectedRun = runs.find(({ runId }) => runId === selectedRunId) ?? runs[0];
  const dateFormat = new Intl.DateTimeFormat(locale, { dateStyle: "short", timeStyle: "short" });
  const goal = mission.goal.trim();
  const native = mission.mode === "native";
  const maxRounds = mission.maxRounds ?? 1;

  function editMission(change: Partial<Mission>) {
    if (busy.current) return;
    setMission((current) => {
      const next = { ...current, ...change };
      next.maxTrials = Math.min(next.maxTrials, scenarioCandidates[next.domain]);
      return next;
    });
    setPlan(null);
    intent.current = null;
    setActionError(null);
  }

  async function perform(action: Action, request: () => Promise<void>) {
    if (busy.current) return;
    busy.current = true;
    setPending(action);
    setActionError(null);
    try {
      await request();
    } catch (error) {
      const status = isFetchJsonHttpError(error) ? error.status : null;
      setActionError({
        action,
        detail: errorDetail(error),
        conflict: (action === "resume" || action === "stop") && (status === 409 || status === 412),
        launchUnconfirmed: action === "start" && (status === null || status >= 500),
      });
    } finally {
      busy.current = false;
      setPending(null);
    }
  }

  async function recordRun(run: RunView) {
    // Discard any GET already in flight before publishing the mutation view.
    await queryClient.cancelQueries({ queryKey, exact: true });
    queryClient.setQueryData<{ runs: RunView[] }>(queryKey, (previous) => {
      const runs = previous?.runs ?? [];
      if (!runs.some(({ runId }) => runId === run.runId)) return { runs: [run, ...runs] };
      return { runs: runs.map((current) => current.runId === run.runId && current.revision <= run.revision ? run : current) };
    });
    setSelectedRunId(run.runId);
    void queryClient.invalidateQueries({ queryKey, exact: true });
  }

  function preview() {
    if (goal.length < 2 || goal.length > 500) return;
    void perform("preview", async () => {
      setPlan(null);
      const nextPlan = await previewAutonomousResearch(teamId, { ...mission, goal });
      if (intent.current?.planHash !== nextPlan.planHash) intent.current = null;
      setPlan(nextPlan);
    });
  }

  function start() {
    if (!plan || intent.current?.started) return;
    void perform("start", async () => {
      const current = intent.current ?? { planHash: plan.planHash, requestId: newRequestId(), started: false };
      intent.current = current;
      const run = await startAutonomousResearch(teamId, {
        mission: plan.mission,
        planHash: plan.planHash,
        requestId: current.requestId,
      });
      current.started = true;
      await recordRun(run);
    });
  }

  function transition(action: "resume" | "stop", run: RunView) {
    const request = action === "resume" ? resumeAutonomousResearch : stopAutonomousResearch;
    void perform(action, async () => {
      await recordRun(await request(teamId, run.runId, run.revision));
    });
  }

  return (
    <section className={styles.panel}>
      <header className={styles.intro}>
        <div className={styles.header}>
          <h2 className={styles.heading}>{copy.title}</h2>
          {onBack && <VButton density="compact" onPress={onBack}>{locale === "zh" ? "返回科研账本" : "Back to ledger"}</VButton>}
        </div>
        <p className={styles.muted}>{copy.scope}</p>
      </header>
      <div className={styles.columns}>
        <div className={styles.group}>
          <VSurface tone="card" padding="normal" className={styles.form}>
            <VFieldRow label={copy.goal}>
              <VTextarea value={mission.goal} maxLength={500} rows={2} disabled={pending !== null}
                onChange={(event) => editMission({ goal: event.currentTarget.value })} />
            </VFieldRow>
            <div className={native ? styles.nativeFields : styles.fields}>
              <VFieldRow label={copy.domain}>
                <VNativeSelect value={mission.domain} disabled={pending !== null}
                  onChange={(event) => editMission({ domain: event.currentTarget.value as Mission["domain"] })}>
                  <option value="retrieval">{copy.domains.retrieval}</option>
                  <option value="compression">{copy.domains.compression}</option>
                </VNativeSelect>
              </VFieldRow>
              <VFieldRow label={copy.mode}>
                <VNativeSelect value={mission.mode} disabled={pending !== null}
                  onChange={(event) => {
                    const mode = event.currentTarget.value as Mission["mode"];
                    editMission({ mode, maxRounds: undefined });
                  }}>
                  <option value="local">{copy.modes.local}</option>
                  <option value="native">{copy.modes.native}</option>
                </VNativeSelect>
              </VFieldRow>
              {native && (
                <VFieldRow label={copy.maxRounds}>
                  <VNativeSelect value={maxRounds} disabled={pending !== null}
                    onChange={(event) => {
                      const rounds = Number(event.currentTarget.value);
                      editMission({ maxRounds: rounds === 1 ? undefined : rounds, maxTrials: Math.max(rounds, mission.maxTrials) });
                    }}>
                    {[1, 2, 3].map((count) => <option key={count} value={count}>{count}</option>)}
                  </VNativeSelect>
                </VFieldRow>
              )}
              <VFieldRow label={native ? copy.candidateBudget : copy.maxTrials}>
                <VNativeSelect value={mission.maxTrials} disabled={pending !== null}
                  onChange={(event) => editMission({ maxTrials: Number(event.currentTarget.value) })}>
                  {trialLimits.slice(0, scenarioCandidates[mission.domain]).map((count) => <option key={count} value={count} disabled={count < maxRounds}>{count}</option>)}
                </VNativeSelect>
              </VFieldRow>
            </div>
            <p className={styles.muted}>
              {copy.modeHints[mission.mode]}{native && ` · ${copy.availableCandidates(scenarioCandidates[mission.domain])}`}
            </p>
            <div>
              <VButton isDisabled={pending !== null || goal.length < 2} isPending={pending === "preview"} onClick={preview}>
                {copy.preview}
              </VButton>
            </div>
            {plan && (
              <VSurface tone="inset" className={styles.section}>
                {!intent.current?.started && <>
                  <h3 className={styles.title}>{copy.previewHeading}</h3>
                  <PlanSummary plan={plan} copy={copy} />
                </>}
                <div>
                  <VButton variant="primary" isPending={pending === "start"} isDisabled={pending !== null || intent.current?.started}
                    onClick={start}>
                    {intent.current?.started ? copy.started : copy.start}
                  </VButton>
                </div>
              </VSurface>
            )}
            {actionError && (actionError.action === "preview" || actionError.action === "start") && (
              <ActionAlert error={actionError} copy={copy} />
            )}
          </VSurface>
          <VSurface tone="card" padding="normal" className={styles.section}>
            <details open>
              <summary className={styles.summary}>{copy.history}</summary>
              <div className={styles.roundBody}>
                <div>
                  <VButton isPending={history.isPending} onClick={() => void history.refetch()}>{copy.refresh}</VButton>
                </div>
                {history.isPending && <p role="status">{copy.loading}</p>}
                {history.isError && <p role="alert">{copy.readError}{history.error.message && ` · ${history.error.message}`}</p>}
                {history.isSuccess && runs.length === 0 && <p className={styles.muted}>{copy.noRuns}</p>}
                {runs.length > 0 && (
                  <VFieldRow label={copy.run}>
                    <VNativeSelect value={selectedRun?.runId} disabled={pending !== null}
                      onChange={(event) => { setSelectedRunId(event.currentTarget.value); setActionError(null); }}>
                      {runs.map((run) => {
                        const date = new Date(run.createdAt);
                        const time = Number.isNaN(date.getTime()) ? run.createdAt : dateFormat.format(date);
                        return (
                          <option key={run.runId} value={run.runId}>
                            {time} · {copy.statuses[run.status]} · {run.plan.mission.goal}
                          </option>
                        );
                      })}
                    </VNativeSelect>
                  </VFieldRow>
                )}
              </div>
            </details>
            {actionError && (actionError.action === "resume" || actionError.action === "stop") && (
              <ActionAlert error={actionError} copy={copy} />
            )}
          </VSurface>
        </div>
        {selectedRun && <RunDetails key={selectedRun.runId} run={selectedRun} pending={pending} copy={copy} locale={locale} onTransition={transition} />}
      </div>
    </section>
  );
}

function ActionAlert({ error, copy }: { error: ActionError; copy: ResearchCopy }) {
  const message = error.conflict ? copy.revisionConflict : copy[`${error.action}Error`];
  return (
    <p role="alert" className={styles.alert}>
      {error.launchUnconfirmed ? copy.launchUnconfirmed : message}
      {error.detail && ` · ${error.detail}`}
    </p>
  );
}
