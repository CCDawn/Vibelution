import { useShellI18n } from "../i18n/useShellI18n";
import { useState } from "react";
import { CheckCircle2, Copy as CopyIcon, Database, Eye, FileText, Link2, Pencil, XCircle } from "lucide-react";

import { updateKnowledgeSourceLifecycle } from "../api/knowledgeLifecycle";
import type {
  KnowledgeCentralSource,
  KnowledgeOwnerSource,
  KnowledgeSourceArtifact,
  KnowledgeSourceLifecycleStatus,
} from "../api/types";
import { VButton, VCheckbox, VNativeInput, VNativeTextarea, VStatusChip, VStringSelect, VTextarea } from "../components/vui";
import styles from "./MemoryKnowledgeSourceGovernancePanel.styles";

export type MemoryKnowledgeSourceOwnerType = "team" | "agent";
export type MemoryKnowledgeSourceInboxStatusFilter = "pending" | "accepted" | "rejected" | "duplicate" | "needs_more_context" | "all";

export type MemoryKnowledgeOwnerSourceDraft = {
  sourceType: string;
  sourceRef: string;
  sourceCreatedAt: string;
  capturedBy: string;
  evidenceRange: string;
  title: string;
  summary: string;
  originalContent: string;
  originalFilename: string;
  sourceHash: string;
};

export type MemoryKnowledgeSourceReviewDecision = "accepted" | "rejected" | "duplicate" | "needs_more_context";

export type MemoryKnowledgeSourceGovernancePanelCopy = {
  sourceGovernance: string;
  ownerSourceInbox: string;
  ownerScope: string;
  ownerTeam: string;
  ownerAgent: string;
  ownerId: string;
  status: string;
  useActiveKnowledgeOwner: string;
  collectOwnerSource: string;
  cancelEdit: string;
  submitSource: string;
  sourceType: string;
  titleField: string;
  originalFilename: string;
  sourceCreatedAt: string;
  capturedBy: string;
  sourceHash: string;
  sourceRef: string;
  evidenceRange: string;
  summaryField: string;
  originalContent: string;
  reviewSource: string;
  centralSourceRegistry: string;
  sourceReviewNote: string;
  centralSourceId: string;
  originalPath: string;
  curationStatus: string;
  dedupeStatus: string;
  acceptSource: string;
  needsMoreContext: string;
  markDuplicate: string;
  rejectProposal: string;
  noInboxSources: string;
  centralPath: string;
  reviewedBy: string;
  reviewedAt: string;
  attachCentralSource: string;
  noCentralSources: string;
  pendingSources: string;
  acceptedSources: string;
  rejectedSources: string;
  duplicateSources: string;
  needsMoreContextSources: string;
  allSourceStatuses: string;
  linkedKnowledgeSources: string;
  lifecycleReason: string;
  lifecycleReasonPlaceholder: string;
  withdrawLinkedSource: string;
  expireLinkedSource: string;
  restoreLinkedSource: string;
  lifecycleUpdated: string;
  lifecycleReasonRequired: string;
  noLinkedKnowledgeSources: string;
  bulkAcceptSources: string;
  bulkRejectSources: string;
  selectVisibleSources: string;
  skippedSources: string;
};

type MemoryKnowledgeSourceGovernancePanelProps = {
  copy: MemoryKnowledgeSourceGovernancePanelCopy;
  sourceOwnerType: MemoryKnowledgeSourceOwnerType;
  sourceOwnerId: string;
  sourceInboxStatus: MemoryKnowledgeSourceInboxStatusFilter;
  sourceCount: number;
  centralSourceCount: number;
  showOwnerSourceForm: boolean;
  ownerSourceDraft: MemoryKnowledgeOwnerSourceDraft;
  sourceReviewNote: string;
  duplicateCentralSourceId: string;
  ownerInboxSources: KnowledgeOwnerSource[];
  centralSources: KnowledgeCentralSource[];
  isSourceInboxPending: boolean;
  isCentralSourcesPending: boolean;
  sourceInboxErrorText?: string;
  centralSourcesErrorText?: string;
  knowledgeBusy: boolean;
  canSubmitOwnerSource: boolean;
  canAttachCentralSource: boolean;
  knowledgeBaseId: string;
  knowledgeAgentId: string;
  canReviewKnowledge: boolean;
  linkedKnowledgeSources: KnowledgeSourceArtifact[];
  onLifecycleChanged: () => void;
  onSourceOwnerTypeChange: (value: MemoryKnowledgeSourceOwnerType) => void;
  onSourceOwnerIdChange: (value: string) => void;
  onSourceInboxStatusChange: (value: MemoryKnowledgeSourceInboxStatusFilter) => void;
  onApplyActiveKnowledgeOwner: () => void;
  onShowOwnerSourceFormChange: (value: boolean) => void;
  onOwnerSourceDraftChange: (draft: MemoryKnowledgeOwnerSourceDraft) => void;
  onSourceReviewNoteChange: (value: string) => void;
  onDuplicateCentralSourceIdChange: (value: string) => void;
  onSubmitOwnerSource: () => void;
  onReviewOwnerSource: (source: KnowledgeOwnerSource, decision: MemoryKnowledgeSourceReviewDecision) => void;
  selectedInboxSourceIds: string[];
  onToggleInboxSourceSelection: (inboxSourceId: string) => void;
  onToggleVisibleInboxSources: () => void;
  onBulkReviewOwnerSource: (decision: "accepted" | "rejected") => void;
  onAttachCentralSource: (centralSourceId: string) => void;
  formatTimestamp: (value: string) => string;
};

const SOURCE_INBOX_STATUSES: MemoryKnowledgeSourceInboxStatusFilter[] = [
  "pending",
  "accepted",
  "rejected",
  "duplicate",
  "needs_more_context",
  "all",
];

const sourceLabels: Record<string, [string, string]> = {
  manual_user_entry: ["手动录入", "Manual entry"],
  team_chat_refinement: ["团队对话整理", "Team conversation"],
  external_search_refinement: ["外部搜索整理", "Web research"],
  pdf_refinement: ["PDF 文档整理", "PDF document"],
  agent_authored: ["助手撰写", "Written by an assistant"],
  runtime_evidence_refinement: ["运行记录整理", "Runtime records"],
};

const SOURCE_TYPES = Object.keys(sourceLabels);


function sourceInboxStatusLabel(copy: MemoryKnowledgeSourceGovernancePanelCopy, status: MemoryKnowledgeSourceInboxStatusFilter | string) {
  if (status === "pending") {
    return copy.pendingSources;
  }
  if (status === "accepted") {
    return copy.acceptedSources;
  }
  if (status === "rejected") {
    return copy.rejectedSources;
  }
  if (status === "duplicate") {
    return copy.duplicateSources;
  }
  if (status === "needs_more_context") {
    return copy.needsMoreContextSources;
  }
  return copy.allSourceStatuses;
}

function sourceIsReviewable(source: KnowledgeOwnerSource) {
  return source.status === "pending" || source.status === "needs_more_context";
}

export function MemoryKnowledgeSourceGovernancePanel({
  copy,
  sourceOwnerType,
  sourceOwnerId,
  sourceInboxStatus,
  sourceCount,
  centralSourceCount,
  showOwnerSourceForm,
  ownerSourceDraft,
  sourceReviewNote,
  duplicateCentralSourceId,
  ownerInboxSources,
  centralSources,
  isSourceInboxPending,
  isCentralSourcesPending,
  sourceInboxErrorText,
  centralSourcesErrorText,
  knowledgeBusy,
  canSubmitOwnerSource,
  canAttachCentralSource,
  knowledgeBaseId,
  knowledgeAgentId,
  canReviewKnowledge,
  linkedKnowledgeSources,
  onLifecycleChanged,
  onSourceOwnerTypeChange,
  onSourceOwnerIdChange,
  onSourceInboxStatusChange,
  onApplyActiveKnowledgeOwner,
  onShowOwnerSourceFormChange,
  onOwnerSourceDraftChange,
  onSourceReviewNoteChange,
  onDuplicateCentralSourceIdChange,
  onSubmitOwnerSource,
  onReviewOwnerSource,
  selectedInboxSourceIds,
  onToggleInboxSourceSelection,
  onToggleVisibleInboxSources,
  onBulkReviewOwnerSource,
  onAttachCentralSource,
  formatTimestamp,
}: MemoryKnowledgeSourceGovernancePanelProps) {
  const { lang } = useShellI18n();
  const sourceLabel = (type: string) => sourceLabels[type]?.[lang === "zh" ? 0 : 1] ?? type;
  const [lifecycleReasons, setLifecycleReasons] = useState<Record<string, string>>({});
  const [lifecycleBusySourceId, setLifecycleBusySourceId] = useState("");
  const [lifecycleError, setLifecycleError] = useState("");
  const [lifecycleNotice, setLifecycleNotice] = useState("");

  const updateLinkedSourceLifecycle = async (source: KnowledgeSourceArtifact, status: KnowledgeSourceLifecycleStatus) => {
    const reason = String(lifecycleReasons[source.sourceArtifactId] || "").trim();
    if (!knowledgeBaseId || !knowledgeAgentId || !canReviewKnowledge || !reason) {
      setLifecycleError(copy.lifecycleReasonRequired);
      return;
    }
    setLifecycleBusySourceId(source.sourceArtifactId);
    setLifecycleError("");
    setLifecycleNotice("");
    try {
      await updateKnowledgeSourceLifecycle(knowledgeBaseId, source.sourceArtifactId, {
        status,
        reason,
        actorAgentId: knowledgeAgentId,
      });
      setLifecycleReasons((previous) => ({ ...previous, [source.sourceArtifactId]: "" }));
      setLifecycleNotice(copy.lifecycleUpdated);
      onLifecycleChanged();
    } catch (error) {
      setLifecycleError(error instanceof Error ? error.message : String(error));
    } finally {
      setLifecycleBusySourceId("");
    }
  };

  return (
    <section className={styles.managementPanel}>
      <div className={styles.managementHeader}>
        <div>
          <p className={styles.panelEyebrow}>{copy.sourceGovernance}</p>
          <h2>{copy.ownerSourceInbox}</h2>
        </div>
        <span className={styles.countPill}>{sourceCount}</span>
      </div>
      <div className={styles.sourceGovernanceControls}>
        <label>
          <span>{copy.ownerScope}</span>
          <VStringSelect
            ariaLabel={copy.ownerTeam}
            value={sourceOwnerType}
            onValueChange={(value) => onSourceOwnerTypeChange(value as MemoryKnowledgeSourceOwnerType)}
            options={[
              { value: "team", label: copy.ownerTeam },
              { value: "agent", label: copy.ownerAgent },
            ]}
          />
        </label>
        <label>
          <span>{copy.ownerId}</span>
          <VNativeInput value={sourceOwnerId} onChange={(event) => onSourceOwnerIdChange(event.target.value)} />
        </label>
        <label>
          <span>{copy.status}</span>
          <VStringSelect
            ariaLabel={copy.status}
            value={sourceInboxStatus}
            onValueChange={(value) => onSourceInboxStatusChange(value as MemoryKnowledgeSourceInboxStatusFilter)}
            options={SOURCE_INBOX_STATUSES.map((status) => ({
              value: status,
              label: sourceInboxStatusLabel(copy, status),
            }))}
          />
        </label>
        <VButton type="button" className={styles.detailActionButton} onClick={onApplyActiveKnowledgeOwner}
          icon={<Database size={14}/>}
        >
          <span>{copy.useActiveKnowledgeOwner}</span>
        </VButton>
      </div>
      <div className={styles.sourceGovernanceGrid}>
        <div className={styles.sourceGovernanceColumn}>
          <div className={styles.managementHeader}>
            <div>
              <p className={styles.panelEyebrow}>{copy.collectOwnerSource}</p>
              <h3>{copy.ownerSourceInbox}</h3>
            </div>
            <VButton type="button" className={styles.primaryActionButton} onClick={() => onShowOwnerSourceFormChange(!showOwnerSourceForm)}
              icon={<Pencil size={15} />}
            >
              <span>{showOwnerSourceForm ? copy.cancelEdit : copy.submitSource}</span>
            </VButton>
          </div>
          {showOwnerSourceForm ? (
            <>
              <div className={styles.knowledgeFormGrid}>
                <label>
                  <span>{copy.sourceType}</span>
                  <VStringSelect
                    ariaLabel={copy.sourceType}
                    value={ownerSourceDraft.sourceType}
                    onValueChange={(sourceType) => onOwnerSourceDraftChange({ ...ownerSourceDraft, sourceType })}
                    options={SOURCE_TYPES.map((type) => ({ value: type, label: sourceLabel(type) }))}
                  />
                </label>
                <label>
                  <span>{copy.titleField}</span>
                  <VNativeInput value={ownerSourceDraft.title} onChange={(event) => onOwnerSourceDraftChange({ ...ownerSourceDraft, title: event.target.value })} />
                </label>
                <label>
                  <span>{copy.originalFilename}</span>
                  <VNativeInput value={ownerSourceDraft.originalFilename} onChange={(event) => onOwnerSourceDraftChange({ ...ownerSourceDraft, originalFilename: event.target.value })} />
                </label>
                <label>
                  <span>{copy.sourceCreatedAt}</span>
                  <VNativeInput value={ownerSourceDraft.sourceCreatedAt} onChange={(event) => onOwnerSourceDraftChange({ ...ownerSourceDraft, sourceCreatedAt: event.target.value })} />
                </label>
                <label>
                  <span>{copy.capturedBy}</span>
                  <VNativeInput value={ownerSourceDraft.capturedBy} onChange={(event) => onOwnerSourceDraftChange({ ...ownerSourceDraft, capturedBy: event.target.value })} />
                </label>
                <label>
                  <span>{copy.sourceHash}</span>
                  <VNativeInput value={ownerSourceDraft.sourceHash} onChange={(event) => onOwnerSourceDraftChange({ ...ownerSourceDraft, sourceHash: event.target.value })} />
                </label>
                <label className={styles.wideField}>
                  <span>{copy.sourceRef}</span>
                  <VNativeTextarea rows={2} value={ownerSourceDraft.sourceRef} onChange={(event) => onOwnerSourceDraftChange({ ...ownerSourceDraft, sourceRef: event.target.value })} />
                </label>
                <label className={styles.wideField}>
                  <span>{copy.evidenceRange}</span>
                  <VNativeTextarea rows={2} value={ownerSourceDraft.evidenceRange} onChange={(event) => onOwnerSourceDraftChange({ ...ownerSourceDraft, evidenceRange: event.target.value })} />
                </label>
                <label className={styles.wideField}>
                  <span>{copy.summaryField}</span>
                  <VNativeTextarea rows={2} value={ownerSourceDraft.summary} onChange={(event) => onOwnerSourceDraftChange({ ...ownerSourceDraft, summary: event.target.value })} />
                </label>
                <label className={styles.wideField}>
                  <span>{copy.originalContent}</span>
                  <VNativeTextarea rows={4} value={ownerSourceDraft.originalContent} onChange={(event) => onOwnerSourceDraftChange({ ...ownerSourceDraft, originalContent: event.target.value })} />
                </label>
              </div>
              <div className={styles.formActionRow}>
                <VButton type="button" className={styles.primaryActionButton} onClick={onSubmitOwnerSource} isDisabled={!canSubmitOwnerSource}
                  icon={<Link2 size={15} />}
                >
                  <span>{copy.collectOwnerSource}</span>
                </VButton>
              </div>
            </>
          ) : (
            <VButton type="button"
                contentLayout="plain" className={styles.collapsedFormButton} onClick={() => onShowOwnerSourceFormChange(true)}>
              <Pencil size={15} />
              <span>{copy.submitSource}</span>
              <small>{sourceLabel(ownerSourceDraft.sourceType)}</small>
            </VButton>
          )}
        </div>
        <div className={styles.sourceGovernanceColumn}>
          <div className={styles.managementHeader}>
            <div>
              <p className={styles.panelEyebrow}>{copy.reviewSource}</p>
              <h3>{copy.centralSourceRegistry}</h3>
            </div>
            <span className={styles.countPill}>{centralSourceCount}</span>
          </div>
          <div className={styles.sourceGovernanceControls}>
            <label>
              <span>{copy.sourceReviewNote}</span>
              <VNativeInput value={sourceReviewNote} onChange={(event) => onSourceReviewNoteChange(event.target.value)} />
            </label>
            <label>
              <span>{copy.centralSourceId}</span>
              <VNativeInput value={duplicateCentralSourceId} onChange={(event) => onDuplicateCentralSourceIdChange(event.target.value)} />
            </label>
          </div>
          {(() => {
            const reviewableIds = ownerInboxSources
              .filter((source) => sourceIsReviewable(source))
              .map((source) => source.inboxSourceId);
            const selectedReviewableCount = reviewableIds.filter((id) => selectedInboxSourceIds.includes(id)).length;
            return reviewableIds.length ? (
              <div className={styles.sourceGovernanceControls} data-inbox-bulk-toolbar="true">
                <VCheckbox
                  aria-label={copy.selectVisibleSources}
                  isSelected={selectedReviewableCount === reviewableIds.length}
                  onChange={() => onToggleVisibleInboxSources()}
                >
                  <span>{copy.selectVisibleSources} ({selectedReviewableCount}/{reviewableIds.length})</span>
                </VCheckbox>
                <VButton
                  type="button"
                  className={styles.detailActionButton}
                  isDisabled={knowledgeBusy || selectedReviewableCount === 0}
                  onClick={() => onBulkReviewOwnerSource("accepted")}
                  icon={<CheckCircle2 size={14} />}
                >
                  <span>{copy.bulkAcceptSources}</span>
                </VButton>
                <VButton
                  type="button"
                  className={styles.detailActionButton}
                  isDisabled={knowledgeBusy || selectedReviewableCount === 0}
                  onClick={() => onBulkReviewOwnerSource("rejected")}
                  icon={<XCircle size={14} />}
                >
                  <span>{copy.bulkRejectSources}</span>
                </VButton>
              </div>
            ) : null;
          })()}
          <div className={styles.sourceRecordList}>
            {ownerInboxSources.map((source) => {
              const reviewable = sourceIsReviewable(source);
              const selected = selectedInboxSourceIds.includes(source.inboxSourceId);
              return (
                <article key={source.inboxSourceId} className={styles.sourceRecord} data-inbox-source-selected={selected || undefined}>
                  <div className={styles.sourceRecordHeader}>
                    {reviewable ? (
                      <VCheckbox
                        aria-label={source.title || source.inboxSourceId}
                        isSelected={selected}
                        onChange={() => onToggleInboxSourceSelection(source.inboxSourceId)}
                      />
                    ) : null}
                    <strong>{source.title || source.inboxSourceId}</strong>
                    <VStatusChip tone={reviewable ? "success" : "neutral"}>{source.status}</VStatusChip>
                  </div>
                  <p>{source.summary || sourceLabel(source.sourceType)}</p>
                  <div className={styles.sourceRecordMeta}>
                    <span>{copy.originalPath}: {source.originalPath || "-"}</span>
                    <span>{copy.sourceHash}: {source.sourceHash || "-"}</span>
                    <span>{copy.curationStatus}: {source.curationStatus || "-"}</span>
                    <span>{copy.dedupeStatus}: {source.dedupeStatus || "-"}</span>
                  </div>
                  <div className={styles.sourceRecordActions}>
                    <VButton type="button" className={styles.detailActionButton} isDisabled={knowledgeBusy || !reviewable} onClick={() => onReviewOwnerSource(source, "accepted")}
                      icon={<CheckCircle2 size={14}/>}
                    >
                      <span>{copy.acceptSource}</span>
                    </VButton>
                    <VButton type="button" className={styles.detailActionButton} isDisabled={knowledgeBusy || !reviewable} onClick={() => onReviewOwnerSource(source, "needs_more_context")}
                      icon={<Eye size={14}/>}
                    >
                      <span>{copy.needsMoreContext}</span>
                    </VButton>
                    <VButton
                      type="button"
                      className={styles.detailActionButton}
                      isDisabled={knowledgeBusy || !reviewable || !duplicateCentralSourceId.trim()}
                      onClick={() => onReviewOwnerSource(source, "duplicate")}

                        icon={<CopyIcon size={14}/>}
                      >
                        <span>{copy.markDuplicate}</span>
                      </VButton>
                    <VButton type="button" className={styles.detailActionButton} isDisabled={knowledgeBusy || !reviewable} onClick={() => onReviewOwnerSource(source, "rejected")}
                      icon={<XCircle size={14}/>}
                    >
                      <span>{copy.rejectProposal}</span>
                    </VButton>
                  </div>
                </article>
              );
            })}
            {sourceInboxErrorText ? (
              <section className={styles.emptyDetail} role="alert">
                <FileText size={20} />
                <strong>{sourceInboxErrorText}</strong>
              </section>
            ) : null}
            {!isSourceInboxPending && !sourceInboxErrorText && !ownerInboxSources.length ? (
              <section className={styles.emptyDetail}>
                <FileText size={20} />
                <strong>{copy.noInboxSources}</strong>
              </section>
            ) : null}
          </div>
        </div>
      </div>
      <section className={styles.linkedSourceLifecycle} aria-label={copy.linkedKnowledgeSources}>
        <div className={styles.managementHeader}>
          <div>
            <p className={styles.panelEyebrow}>{copy.sourceGovernance}</p>
            <h3>{copy.linkedKnowledgeSources}</h3>
          </div>
          <span className={styles.countPill}>{linkedKnowledgeSources.length}</span>
        </div>
        {lifecycleError ? <p className={styles.lifecycleError} role="alert">{lifecycleError}</p> : null}
        {lifecycleNotice ? <p className={styles.lifecycleNotice} role="status">{lifecycleNotice}</p> : null}
        {linkedKnowledgeSources.map((source) => {
          const sourceStatus = String(source.status || "active");
          const sourcePending = lifecycleBusySourceId === source.sourceArtifactId;
          const lifecycleDisabled = !canReviewKnowledge || !knowledgeBaseId || !knowledgeAgentId || knowledgeBusy || sourcePending;
          return (
            <article key={source.sourceArtifactId} className={styles.linkedSourceRow}>
              <div className={styles.sourceRecordHeader}>
                <strong>{source.title || source.sourceArtifactId}</strong>
                <VStatusChip tone={sourceStatus === "active" ? "success" : "warning"}>{sourceStatus}</VStatusChip>
              </div>
              <p>{source.summary || sourceLabel(source.sourceType)}</p>
              <span className={styles.statusPillMuted}>{source.sourceArtifactId}</span>
              {source.expiresAt ? <span className={styles.statusPillMuted}>{copy.status}: {source.expiresAt}</span> : null}
              <label className={styles.lifecycleReasonField}>
                <span>{copy.lifecycleReason}</span>
                <VTextarea
                  rows={2}
                  value={lifecycleReasons[source.sourceArtifactId] || ""}
                  placeholder={copy.lifecycleReasonPlaceholder}
                  isDisabled={lifecycleDisabled}
                  onChange={(event) => setLifecycleReasons((previous) => ({ ...previous, [source.sourceArtifactId]: event.target.value }))}
                />
              </label>
              <div className={styles.sourceRecordActions}>
                {sourceStatus === "active" ? (
                  <>
                    <VButton type="button" isDisabled={lifecycleDisabled || !lifecycleReasons[source.sourceArtifactId]?.trim()} isPending={sourcePending} onPress={() => void updateLinkedSourceLifecycle(source, "withdrawn")}>
                      {copy.withdrawLinkedSource}
                    </VButton>
                    <VButton type="button" isDisabled={lifecycleDisabled || !lifecycleReasons[source.sourceArtifactId]?.trim()} isPending={sourcePending} onPress={() => void updateLinkedSourceLifecycle(source, "expired")}>
                      {copy.expireLinkedSource}
                    </VButton>
                  </>
                ) : (
                  <VButton type="button" isDisabled={lifecycleDisabled || !lifecycleReasons[source.sourceArtifactId]?.trim()} isPending={sourcePending} onPress={() => void updateLinkedSourceLifecycle(source, "active")}>
                    {copy.restoreLinkedSource}
                  </VButton>
                )}
              </div>
            </article>
          );
        })}
        {!linkedKnowledgeSources.length ? <p className={styles.statusPillMuted}>{copy.noLinkedKnowledgeSources}</p> : null}
      </section>
      <div className={styles.sourceRecordList}>
        {centralSources.map((source) => (
          <article key={source.centralSourceId} className={styles.sourceRecord}>
            <div className={styles.sourceRecordHeader}>
              <strong>{source.title || source.centralSourceId}</strong>
              <VStatusChip tone="neutral">{source.status}</VStatusChip>
            </div>
            <p>{source.summary || sourceLabel(source.sourceType)}</p>
            <div className={styles.sourceRecordMeta}>
              <span>{copy.centralSourceId}: {source.centralSourceId}</span>
              <span>{copy.centralPath}: {source.centralPath || "-"}</span>
              <span>{copy.originalPath}: {source.originOriginalPath || "-"}</span>
              <span>{copy.reviewedBy}: {source.acceptedByAgentId || "-"}</span>
              <span>{copy.reviewedAt}: {formatTimestamp(source.acceptedAt)}</span>
            </div>
            <div className={styles.sourceRecordActions}>
              <VButton type="button" className={styles.detailActionButton} isDisabled={!canAttachCentralSource} onClick={() => onAttachCentralSource(source.centralSourceId)}
                icon={<Link2 size={14} />}
              >
                <span>{copy.attachCentralSource}</span>
              </VButton>
            </div>
          </article>
        ))}
        {centralSourcesErrorText ? (
          <section className={styles.emptyDetail} role="alert">
            <Database size={20} />
            <strong>{centralSourcesErrorText}</strong>
          </section>
        ) : null}
        {!isCentralSourcesPending && !centralSourcesErrorText && !centralSources.length ? (
          <section className={styles.emptyDetail}>
            <Database size={20} />
            <strong>{copy.noCentralSources}</strong>
          </section>
        ) : null}
      </div>
    </section>
  );
}
