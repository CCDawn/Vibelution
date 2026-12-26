import { isFetchJsonHttpError } from "../../api/client";

export type SessionModelOptionsErrorKind =
  | "unbound_model"
  | "request_rejected"
  | "unavailable";

export type SessionModelOptionsErrorPresentation = {
  kind: SessionModelOptionsErrorKind;
  retryable: boolean;
  status: number | null;
  detail: string;
  title: string;
  message: string;
  actionLabel: string;
};

const UNBOUND_AGENT_MODEL_DETAIL = "当前会话的 Agent 尚未绑定对话模型";
const MAX_DETAIL_LENGTH = 240;

function collapseWhitespace(value: unknown) {
  return typeof value === "string" ? value.replace(/\s+/g, " ").trim() : "";
}

function normalizedIdentityText(value: string) {
  return value.normalize("NFKC").replace(/\s+/g, " ").trim().replace(/[。.!！]+$/u, "");
}

function truncateDetail(value: string) {
  return value.length > MAX_DETAIL_LENGTH ? `${value.slice(0, MAX_DETAIL_LENGTH)}…` : value;
}

type HttpFailure = {
  status: number;
  message: string;
  details: unknown;
};

function readHttpFailure(error: unknown): HttpFailure | null {
  if (isFetchJsonHttpError(error)) {
    return {
      status: error.status,
      message: collapseWhitespace(error.message),
      details: error.details,
    };
  }
  if (error && typeof error === "object") {
    const candidate = error as { status?: unknown; message?: unknown; details?: unknown };
    if (typeof candidate.status === "number") {
      return {
        status: candidate.status,
        message: collapseWhitespace(candidate.message),
        details: candidate.details,
      };
    }
  }
  return null;
}

function readServerDetail(details: unknown, fallbackMessage: string) {
  let detail = "";
  if (details && typeof details === "object" && !Array.isArray(details)) {
    const value = (details as { detail?: unknown }).detail;
    if (typeof value === "string") {
      detail = value;
    } else if (value && typeof value === "object" && !Array.isArray(value)) {
      const message = (value as { message?: unknown }).message;
      if (typeof message === "string") {
        detail = message;
      }
    }
  }
  return collapseWhitespace(detail || fallbackMessage);
}

function unavailableCopy(lang: "zh" | "en") {
  return lang === "en"
    ? {
      title: "Could not read model options",
      message: "Could not load session model options. Retry.",
      actionLabel: "Retry",
    }
    : {
      title: "模型选项读取失败",
      message: "无法从服务端读取模型选项，请重试。",
      actionLabel: "重试读取",
    };
}

function unboundCopy(lang: "zh" | "en") {
  return lang === "en"
    ? {
      title: "No dialogue model bound",
      message: "This session's Agent has no dialogue model bound yet. Choose and save one in the assistant's Models settings. Your current draft will be kept.",
      actionLabel: "Open model settings",
    }
    : {
      title: "尚未绑定对话模型",
      message: "当前会话的 Agent 尚未绑定对话模型。请先前往助手配置的“模型”页绑定并保存对话模型，当前草稿会保留。",
      actionLabel: "前往模型配置",
    };
}

function rejectedCopy(lang: "zh" | "en", detail: string) {
  if (lang === "en") {
    return {
      title: "Model options request rejected",
      message: detail || "The server rejected the model options request.",
      actionLabel: "",
    };
  }
  return {
    title: "模型选项请求被拒绝",
    message: detail || "服务端拒绝了当前模型选项请求。",
    actionLabel: "",
  };
}

/**
 * Classify failures from /api/sessions/{id}/llm-options without treating every
 * 422 as an unbound Agent model. Retry only transport/transient failures.
 */
export function describeSessionModelOptionsError(
  error: unknown,
  lang: "zh" | "en",
): SessionModelOptionsErrorPresentation {
  const failure = readHttpFailure(error);
  const status = failure?.status ?? null;
  const fallbackMessage = failure?.message
    || (error instanceof Error ? collapseWhitespace(error.message) : "");
  const fullDetail = readServerDetail(failure?.details, fallbackMessage);
  const detail = truncateDetail(fullDetail);

  if (
    status === 422
    && normalizedIdentityText(fullDetail) === UNBOUND_AGENT_MODEL_DETAIL
  ) {
    const copy = unboundCopy(lang);
    return {
      kind: "unbound_model",
      retryable: false,
      status,
      detail,
      ...copy,
    };
  }

  if (
    status !== null
    && status >= 400
    && status < 500
    && status !== 408
    && status !== 429
  ) {
    const copy = rejectedCopy(lang, detail);
    return {
      kind: "request_rejected",
      retryable: false,
      status,
      detail,
      ...copy,
    };
  }

  const copy = unavailableCopy(lang);
  return {
    kind: "unavailable",
    retryable: true,
    status,
    detail,
    ...copy,
  };
}
