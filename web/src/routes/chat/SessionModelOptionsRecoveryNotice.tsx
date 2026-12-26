import { VButton, VRouteLinkButton, VStateSurface } from "../../components/vui";
import type { SessionModelOptionsErrorPresentation } from "./sessionModelOptionsError";

type SessionModelOptionsRecoveryNoticeProps = {
  error: SessionModelOptionsErrorPresentation;
  configHref?: string;
  onRetry?: () => void;
  className?: string;
};

export function SessionModelOptionsRecoveryNotice({
  error,
  configHref,
  onRetry,
  className,
}: SessionModelOptionsRecoveryNoticeProps) {
  const actions = error.kind === "unbound_model"
    ? (configHref
      ? <VRouteLinkButton to={configHref}>{error.actionLabel}</VRouteLinkButton>
      : undefined)
    : (error.retryable && onRetry
      ? <VButton onPress={onRetry}>{error.actionLabel}</VButton>
      : undefined);
  return (
    <VStateSurface
      tone={error.kind === "unbound_model" ? "unavailable" : "error"}
      density="compact"
      bodyScrollable
      className={className}
      title={error.title}
      actions={actions}
      data-testid="session-model-options-recovery"
      data-kind={error.kind}
    >
      {error.message}
    </VStateSurface>
  );
}
