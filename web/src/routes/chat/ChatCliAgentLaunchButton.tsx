import { Terminal } from "lucide-react";
import { useRef, useState } from "react";

import { launchCliAgentTerminalSession, listCliAgentAdapters, type CliAgentLaunchMode } from "../../api/cliAgents";
import { VButton, VConfirmDialog, VErrorSummary, VFieldRow, VInput, VStack, VStringSelect } from "../../components/vui";
import styles from "./ChatCliAgentLaunchButton.styles";
import { describeChatRouteError } from "./chatCodingRouteViewModel";

type ChatCliAgentLaunchButtonProps = {
  lang: "zh" | "en";
  sourceSessionId: string;
  onLaunched: (cliRunId: string) => Promise<void>;
};

const CODEX_ADAPTER_ID = "codex_code";

export function ChatCliAgentLaunchButton({ lang, sourceSessionId, onLaunched }: ChatCliAgentLaunchButtonProps) {
  const zh = lang === "zh";
  const title = zh ? "启动 Codex CLI" : "Launch Codex CLI";
  const modeLabel = zh ? "权限模式" : "Access mode";
  const triggerRef = useRef<HTMLButtonElement>(null);
  const launchPendingRef = useRef(false);
  const [open, setOpen] = useState(false);
  const [codexAvailable, setCodexAvailable] = useState<boolean>();
  const [loadingAdapters, setLoadingAdapters] = useState(false);
  const [cwd, setCwd] = useState("");
  const [mode, setMode] = useState<CliAgentLaunchMode>("readonly");
  const [pending, setPending] = useState(false);
  const [runId, setRunId] = useState("");
  const [error, setError] = useState("");

  async function openDialog() {
    setOpen(true);
    setLoadingAdapters(true);
    setCodexAvailable(undefined);
    setError("");
    try {
      const { adapters } = await listCliAgentAdapters();
      setCodexAvailable(adapters.some((adapter) => adapter.id === CODEX_ADAPTER_ID && adapter.available));
    } catch (error) {
      setError(describeChatRouteError(error, zh ? "无法检查 Codex CLI 是否可用" : "Could not check Codex CLI availability"));
    } finally {
      setLoadingAdapters(false);
    }
  }

  async function launch() {
    if (launchPendingRef.current || (!runId && (!codexAvailable || (mode === "worktree" && !cwd.trim())))) return;
    launchPendingRef.current = true;
    setPending(true);
    setError("");
    let launchedRunId = runId;
    try {
      if (!launchedRunId) {
        const result = await launchCliAgentTerminalSession({
          agentType: CODEX_ADAPTER_ID,
          sourceSessionId,
          cwd: cwd.trim(),
          mode,
        });
        launchedRunId = result.cliRunId;
        setRunId(launchedRunId);
      }
      await onLaunched(launchedRunId);
      setOpen(false);
      setCwd("");
      setMode("readonly");
      setRunId("");
    } catch (error) {
      const fallback = launchedRunId
        ? (zh ? "Codex CLI 已启动，暂时无法打开终端" : "Codex CLI started, but the terminal could not be opened")
        : (zh ? "Codex CLI 启动失败" : "Could not launch Codex CLI");
      setError(describeChatRouteError(error, fallback));
    } finally {
      launchPendingRef.current = false;
      setPending(false);
    }
  }

  return (
    <>
      <VButton
        ref={triggerRef}
        type="button"
        variant="ghost"
        density="compact"
        title={title}
        aria-label={title}
        aria-haspopup="dialog"
        isDisabled={loadingAdapters}
        icon={<Terminal size={14} aria-hidden="true" />}
        onPress={() => { void openDialog(); }}
      >
        <span className={styles.label}>Codex</span>
      </VButton>
      <VConfirmDialog
        open={open}
        title={title}
        confirmLabel={runId ? (zh ? "打开终端" : "Open terminal") : (zh ? "启动" : "Launch")}
        cancelLabel={zh ? "取消" : "Cancel"}
        confirmPending={pending}
        confirmDisabled={!runId && (!codexAvailable || (mode === "worktree" && !cwd.trim()))}
        hideClose={pending}
        onConfirm={() => { void launch(); }}
        onOpenChange={(nextOpen) => { if (!launchPendingRef.current) setOpen(nextOpen); }}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          triggerRef.current?.focus();
        }}
      >
        <VStack>
          {loadingAdapters && <p role="status">{zh ? "正在检查 Codex CLI…" : "Checking Codex CLI…"}</p>}
          {codexAvailable === false && !runId && (
            <p role="status">{zh ? "当前运行环境没有可用的 Codex CLI。" : "Codex CLI is unavailable in this runtime."}</p>
          )}
          {!runId && (
            <>
              <VFieldRow
                label={zh ? "工作目录" : "Working directory"}
                description={mode === "worktree"
                  ? (zh ? "输入已有 Git worktree 的路径。" : "Enter the path to an existing Git worktree.")
                  : (zh ? "留空使用当前项目目录。" : "Leave blank to use the current project directory.")}
              >
                <VInput
                  value={cwd}
                  isDisabled={pending}
                  onChange={(event) => setCwd(event.currentTarget.value)}
                />
              </VFieldRow>
              <VFieldRow label={modeLabel}>
                <VStringSelect
                  ariaLabel={modeLabel}
                  value={mode}
                  isDisabled={pending}
                  onValueChange={(value) => setMode(value === "worktree" ? "worktree" : "readonly")}
                  options={[
                    { value: "readonly", label: zh ? "只读" : "Read-only" },
                    { value: "worktree", label: zh ? "允许写入 worktree" : "Allow edits in a worktree" },
                  ]}
                />
              </VFieldRow>
            </>
          )}
          {error && <VErrorSummary summary={error} />}
        </VStack>
      </VConfirmDialog>
    </>
  );
}
