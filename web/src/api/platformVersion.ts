import { readGuardedEventStream } from "./guardedEventStream";
import {
  detectUiLanguage,
  fetchJson,
  fetchWithControl,
  isFetchAbortError,
  isFetchJsonHttpError,
} from "./client";

export type PlatformVersionLanguage = "zh" | "en";

/** Route files must not import api/client directly; resolve language here. */
export function resolvePlatformVersionLanguage(): PlatformVersionLanguage {
  return detectUiLanguage();
}

export type PlatformVersionEntry = {
  seq: number;
  version: string;
  build: number;
  head_sha: string;
  head_subject: string;
  kind: string;
  summary: string;
  changelog_digest: string;
  recorded_at: string;
  anchor: string;
};

export type PlatformVersionCadence = {
  major: number;
  minor: number;
  patch: number;
  patchPerMinor: number;
  minorPerMajor: number;
};

export type PlatformVersionSnapshot = {
  ledgerPath: string;
  currentVersion: string;
  build: number;
  cadence: PlatformVersionCadence;
  progress: { patchInMinor: number; minorInMajor: number };
  fileVersion: string;
  fileBehind: boolean;
  unreleasedPending: boolean;
  unreleasedSummary: string;
  lastError?: string;
  entries: PlatformVersionEntry[];
};

export type PlatformVersionFrame = {
  type: string;
  snapshot?: PlatformVersionSnapshot;
  entry?: PlatformVersionEntry;
};

export type PlatformVersionStreamState =
  | "connecting"
  | "connected"
  | "reconnecting"
  | "unavailable";

const PLATFORM_VERSION_STREAM_URL = "/api/platform-version/stream";
const PLATFORM_VERSION_STREAM_RECONNECT_MS = 3_000;
const PERMANENT_PLATFORM_VERSION_STREAM_STATUSES = new Set([401, 403, 404, 410]);

export function fetchPlatformVersionSnapshot(): Promise<PlatformVersionSnapshot> {
  return fetchJson<PlatformVersionSnapshot>("/api/platform-version");
}

function parsePlatformVersionFrame(rawData: string): PlatformVersionFrame | null {
  try {
    const payload: unknown = JSON.parse(rawData);
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) return null;
    const type = (payload as { type?: unknown }).type;
    if (typeof type !== "string" || !type) return null;
    return payload as PlatformVersionFrame;
  } catch {
    // A malformed frame must not tear down a live position stream.
    return null;
  }
}

/**
 * Read one authenticated platform-version SSE connection. The backend owns
 * settlement and heartbeats; this consumer only mirrors JSON frames.
 */
export async function consumePlatformVersionEventStream(options: {
  signal: AbortSignal;
  onOpen?: () => void;
  onFrame: (frame: PlatformVersionFrame) => void;
}): Promise<void> {
  await readGuardedEventStream({
    url: PLATFORM_VERSION_STREAM_URL,
    signal: options.signal,
    onOpen: options.onOpen,
    onFrame: ({ data }) => {
      const frame = parsePlatformVersionFrame(data);
      if (frame) options.onFrame(frame);
    },
  }, fetchWithControl);
}

/**
 * Live position stream. Settlement is owned by the backend watcher; this only
 * mirrors frames, so the page never becomes a second writer of the version.
 */
export function subscribePlatformVersionEvents(options: {
  onFrame: (frame: PlatformVersionFrame) => void;
  onStateChange?: (state: PlatformVersionStreamState) => void;
}): () => void {
  let closed = false;
  let controller: AbortController | null = null;
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  let lastState: PlatformVersionStreamState | null = null;

  const publishState = (state: PlatformVersionStreamState): void => {
    if (closed || lastState === state) return;
    lastState = state;
    options.onStateChange?.(state);
  };

  const scheduleReconnect = (): void => {
    if (closed) return;
    publishState("reconnecting");
    if (reconnectTimer !== null) return;
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      void connect();
    }, PLATFORM_VERSION_STREAM_RECONNECT_MS);
  };

  async function connect(): Promise<void> {
    if (closed) return;
    const current = new AbortController();
    controller = current;
    try {
      await consumePlatformVersionEventStream({
        signal: current.signal,
        onOpen: () => {
          if (closed || current.signal.aborted) return;
          publishState("connected");
        },
        onFrame: (frame) => {
          if (closed || current.signal.aborted) return;
          options.onFrame(frame);
        },
      });
      if (!closed && !current.signal.aborted) scheduleReconnect();
    } catch (error) {
      if (closed || current.signal.aborted || isFetchAbortError(error)) return;
      if (
        isFetchJsonHttpError(error)
        && PERMANENT_PLATFORM_VERSION_STREAM_STATUSES.has(error.status)
      ) {
        publishState("unavailable");
        return;
      }
      scheduleReconnect();
    } finally {
      if (controller === current) controller = null;
    }
  }

  publishState("connecting");
  void connect();

  return () => {
    closed = true;
    if (reconnectTimer !== null) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    controller?.abort();
    controller = null;
  };
}
