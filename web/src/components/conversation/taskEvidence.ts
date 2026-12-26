import type { AssistantConversationTurn } from "../../api/types/chat";
import { consolidateSessionTurnItemsV2 } from "../../routes/chatTurnProtocol";
import type { TodoChecklistSnapshot } from "./conversationTodoChecklistModel";

/** Execution receipts describe the tools used, never assert that the user's goal was met. */
export function taskEvidence(turn: AssistantConversationTurn, plan: TodoChecklistSnapshot | undefined, lang: "zh" | "en") {
  if (turn.status !== "completed" && turn.status !== "failed") return null;
  const items = consolidateSessionTurnItemsV2(turn.turnItems);
  const tools = items.filter(item => item.type === "tool_call");
  const issues = tools.filter(item => item.status !== "completed"
    || !["", "success", "succeeded", "completed", "ok"].includes(item.semanticStatus ?? ""));
  const final = items.some(item => item.type === "agent_message" && item.phase === "final_answer" && item.text?.trim());
  if (!tools.length && !plan && turn.status !== "failed") return null;
  const passed = tools.length - issues.length;
  const state = turn.status === "failed" ? "failed" : plan?.hasUnfinished || issues.length || !final
    ? passed ? "partial" : "blocked" : "executed";
  const zh = lang === "zh";
  const titles = zh ? { failed: "执行失败", partial: "部分完成，待核对", blocked: "待核对", executed: "工具已执行" }
    : { failed: "Failed", partial: "Partial · review", blocked: "Review needed", executed: "Tools executed" };
  const label = [titles[state], tools.length ? passed + "/" + tools.length : ""].filter(Boolean).join(" ");
  const detail = [
    label,
    plan ? (zh ? "清单 " : "Checklist ") + plan.completedCount + "/" + plan.total : "",
    ...issues.slice(0, 5).map(item => item.toolName + " · " + (item.error?.code || item.semanticStatus || item.status)),
    !final ? (zh ? "未收到最终答复" : "No final answer") : "",
    zh ? "仅统计本轮工具回执，任务目标需依据结果核验。" : "Tool receipts only. Check the result against the goal.",
  ].filter(Boolean).join("\n");
  return { state, label, detail };
}
