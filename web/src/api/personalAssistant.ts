import { fetchJson } from "./client";
import type {
  PersonalAssistantHumanAttentionResponse,
  PersonalAssistantOverview,
  PersonalAssistantSettings,
  PersonalAssistantSettingsResponse,
} from "./types/personalAssistant";

export function fetchPersonalAssistantSettings(options?: { signal?: AbortSignal }): Promise<PersonalAssistantSettingsResponse> {
  return fetchJson("/api/personal-assistant/settings", { signal: options?.signal });
}

/** Partial settings patch; only provided keys are updated server-side. */
export function updatePersonalAssistantSettings(payload: {
  displayName?: string;
  preferences?: Partial<PersonalAssistantSettings["preferences"]>;
}): Promise<PersonalAssistantSettingsResponse> {
  return fetchJson("/api/personal-assistant/settings", {
    method: "PATCH", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function fetchPersonalAssistantHumanAttention(options?: { signal?: AbortSignal }): Promise<PersonalAssistantHumanAttentionResponse> {
  return fetchJson("/api/personal-assistant/human-attention", { signal: options?.signal });
}

export async function fetchPendingWork(signal: AbortSignal) {
  const page = (offset: number) => fetchJson<PersonalAssistantOverview>(
    `/api/personal-assistant/overview?includeTaskOutcomes=true&limit=100&offset=${offset}`, { signal });
  const first = await page(0);
  const rows = [...first.sessions];
  const attention = [...first.attention];
  let next = first.pagination?.nextOffset;
  let offset = 0;
  while (next != null && next > offset) {
    offset = next;
    const more = await page(offset);
    if (more.pagination?.revision !== first.pagination?.revision) {
      throw new Error("Overview changed during pagination");
    }
    rows.push(...more.sessions);
    attention.push(...more.attention);
    next = more.pagination?.nextOffset;
  }
  return { ...first, sessions: rows, attention };
}
