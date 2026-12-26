import { fetchJson } from "./client";

export type Evidence = {
  projectId: string; project: string; roundId: string; roundTitle: string;
  objective: string; roundStatus: string; experimentId: string; title: string;
  status: string; summary: string; updatedAt: string; planned: number;
  decided: number; conflicting: boolean; entries: number;
};
export type KnowledgeHint = {
  baseId: string; itemId: string; revision: number; title: string;
  summary: string; updatedAt: string; sourceCount: number;
};
export type EvidencePage = {
  teamId: string; items: Evidence[]; hasMore: boolean;
  knowledge: KnowledgeHint[]; knowledgeUnavailable: boolean;
};
export type EvidenceRequest = {
  query: string; mode: "archive" | "rejected" | "suggest"; page: number; agentId?: string;
};

export function findEvidence(teamId: string, request: EvidenceRequest, signal: AbortSignal) {
  return fetchJson<EvidencePage>(
    `/api/teams/${encodeURIComponent(teamId)}/research-r3/evidence`,
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request), signal },
  );
}
