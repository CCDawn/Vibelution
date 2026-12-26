import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { VButton, VDialog } from "../vui";
import type { ComposerStarter } from "./composerPromptSuggestionModel";

type DraftEdit = {
  sessionId: string;
  before: string;
  start: number;
  end: number;
  command: string;
};

export function useStarterDraft(
  sessionId: string,
  draft: string,
  input: RefObject<HTMLTextAreaElement | null>,
  change: (value: string) => void,
  zh: boolean,
) {
  const [choice, setChoice] = useState<DraftEdit | null>(null);
  const [undo, setUndo] = useState<(DraftEdit & { after: string }) | null>(null);
  // Keep the timeline callback stable as the composer changes on each keystroke.
  const current = useRef(draft);
  current.current = draft;
  const activate = useCallback((starter: ComposerStarter) => {
    const before = current.current;
    if (!before) {
      change(starter.command);
      requestAnimationFrame(() => input.current?.focus());
      return;
    }
    setChoice({
      sessionId, before, command: starter.command,
      start: input.current?.selectionStart ?? before.length,
      end: input.current?.selectionEnd ?? before.length,
    });
  }, [sessionId, input, change]);

  // Invalidate the snapshot on edits, submission, and session changes.
  const pending = choice?.sessionId === sessionId && choice.before === draft ? choice : null;
  const reversible = undo?.sessionId === sessionId && undo.after === draft ? undo : null;
  useEffect(() => {
    if (choice && !pending) setChoice(null);
    if (undo && !reversible) setUndo(null);
  }, [choice, pending, undo, reversible]);

  function focusAt(start: number, end = start) {
    const field = input.current;
    requestAnimationFrame(() => {
      if (!field?.isConnected || field !== input.current) return;
      field.focus();
      field.setSelectionRange(start, end);
    });
  }

  function apply(action: "insert" | "replace" | "cancel") {
    if (!pending || current.current !== pending.before) return;
    setChoice(null);
    const { before, command, start, end } = pending;
    if (action === "cancel") {
      focusAt(start, end);
      return;
    }
    // Insertion never removes even a highlighted part of the draft.
    const after = action === "insert" ? before.slice(0, end) + command + before.slice(end) : command;
    setUndo({ ...pending, after });
    change(after);
    focusAt(action === "insert" ? end + command.length : command.length);
  }

  function restore() {
    if (!reversible || current.current !== reversible.after) return;
    setUndo(null);
    change(reversible.before);
    focusAt(reversible.start, reversible.end);
  }

  return {
    activate,
    restore: reversible ? restore : null,
    dialog: pending ? (
      <VDialog
        open
        onOpenChange={(open) => { if (!open) apply("cancel"); }}
        title={zh ? "如何使用示例？" : "How would you like to use this example?"}
        description={zh ? "插入会保留原文。替换会换掉整段草稿，继续编辑前可以撤销。" : "Insert keeps your draft. Replace changes the entire draft. You can undo before editing further."}
        size="md"
        footer={(
          <>
            <VButton type="button" variant="secondary" onPress={() => apply("cancel")}>{zh ? "取消" : "Cancel"}</VButton>
            <VButton type="button" variant="secondary" onPress={() => apply("replace")}>{zh ? "替换草稿" : "Replace draft"}</VButton>
            <VButton type="button" variant="primary" onPress={() => apply("insert")}>{zh ? "在光标处插入" : "Insert at cursor"}</VButton>
          </>
        )}
      >
        {pending.command}
      </VDialog>
    ) : null,
  };
}
