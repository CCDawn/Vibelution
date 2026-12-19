/**
 * Memoized ANSI-artifact sanitization for narration lanes.
 *
 * Streaming transcript frames re-render many unchanged cells alongside the one
 * changing cell: running the three global regexes over a 900KB thought on every
 * render is pure waste when the string is identical. Keep a tiny identity-based
 * LRU (string identity is checked with `===`; unchanged state strings short
 * circuit in O(1)) so unchanged text is sanitized once.
 */
import * as ansiSanitize from "./conversationAnsiSanitize";

type SanitizedCacheEntry = {
  raw: string;
  clean: string;
  trimmed?: string;
};

// A long transcript renders hundreds of distinct cells in one pass; an
// 8-entry window thrashed on every row render and re-ran the global regexes on
// unchanged 900KB thoughts. Keep a bounded count AND character budget so big
// payloads stay capped while ordinary rows keep their sanitized result.
const SANITIZED_CACHE_LIMIT = 192;
const SANITIZED_CACHE_MAX_CHARS = 6_000_000;
const entries: SanitizedCacheEntry[] = [];
let cachedChars = 0;

function findEntry(raw: string): SanitizedCacheEntry | undefined {
  for (let index = 0; index < entries.length; index += 1) {
    const entry = entries[index];
    if (entry.raw === raw) {
      if (index > 0) {
        entries.splice(index, 1);
        entries.unshift(entry);
      }
      return entry;
    }
  }
  return undefined;
}

function getOrCreateEntry(raw: string): SanitizedCacheEntry {
  const existing = findEntry(raw);
  if (existing) {
    return existing;
  }
  const entry: SanitizedCacheEntry = {
    raw,
    clean: ansiSanitize.stripAnsiArtifacts(raw),
  };
  entries.unshift(entry);
  cachedChars += raw.length;
  while (entries.length > SANITIZED_CACHE_LIMIT || cachedChars > SANITIZED_CACHE_MAX_CHARS) {
    const evicted = entries.pop();
    if (!evicted) {
      break;
    }
    cachedChars -= evicted.raw.length;
  }
  return entry;
}

export function stripAnsiArtifactsCached(text: string): string {
  return getOrCreateEntry(String(text ?? "")).clean;
}

export function stripAnsiArtifactsTrimmedCached(text: string): string {
  const entry = getOrCreateEntry(String(text ?? ""));
  if (entry.trimmed === undefined) {
    entry.trimmed = entry.clean.trim();
  }
  return entry.trimmed;
}

/** Test isolation helper: clears the module-level cache. */
export function resetConversationSanitizedTextCacheForTests() {
  entries.length = 0;
  cachedChars = 0;
}
