import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

import sessionContextMenuStyles from "./SessionContextMenu.styles";
import { isSessionRenameDisabled, sessionContextMenuStyle } from "./SessionContextMenu";

const menuSource = readFileSync(resolve(import.meta.dirname, "SessionContextMenu.tsx"), "utf8");

describe("SessionContextMenu", () => {
  it("offers session actions through VDropdownMenu without agent-only items", () => {
    expect(menuSource).toContain("VDropdownMenu");
    expect(menuSource).toContain('aria-label={lang === "zh" ? "会话操作" : "Session actions"}');
    expect(menuSource).toContain('id: "add-to-review"');
    expect(menuSource).toContain('id: "rename"');
    expect(menuSource).toContain('id: "delete"');
    expect(menuSource).toContain('t("addSessionToReview")');
    expect(menuSource).toContain('t("renameSession")');
    expect(menuSource).toContain('t("deleteSession")');
    expect(menuSource).not.toContain('role="menuitem"');
  });

  it("disables rename for read-only sessions while keeping writable archived sessions renameable", () => {
    expect(isSessionRenameDisabled({ readOnly: true })).toBe(true);
    expect(isSessionRenameDisabled({ readOnly: false })).toBe(false);
    expect(isSessionRenameDisabled({})).toBe(false);
    expect(isSessionRenameDisabled({
      readOnly: false,
      archiveState: { status: "archived", source: "session_archive" },
    })).toBe(false);
    expect(menuSource).toContain("const renameDisabled = isSessionRenameDisabled(session)");
    expect(menuSource).toContain("disabled: renameDisabled");
    expect(menuSource).toContain("title: renameTitle");
  });

  it("offers a copy-link action and no Agent configuration action", () => {
    expect(menuSource).toContain('id: "copy-link"');
    expect(menuSource).toContain("/chat?");
    expect(menuSource).not.toContain('id: "open-agent-config"');
    expect(menuSource).toContain('t("clearSessionHistory")');
    expect(menuSource).not.toContain('role="menuitem"');
  });

  it("reports copy-link failures through the shared clipboard helper and VToast", () => {
    expect(menuSource).toContain("copyTextToClipboard");
    expect(menuSource).toContain("useVToast");
    expect(menuSource).toContain('toast(t("copyFailed"), { tone: "danger" })');
    expect(menuSource).not.toContain("document.execCommand");
  });

  it("wires pending labels and busy aria for async actions", () => {
    expect(menuSource).toContain("const busy = addToReviewPending || clearHistoryPending");
    expect(menuSource).toContain('"aria-busy": busy ? "true" : undefined');
    expect(menuSource).toContain("addToReviewDisabled");
    expect(menuSource).toContain("clearHistoryDisabled");
    expect(menuSource).toContain("deleteDisabled");
    expect(menuSource).toContain('t("addingSessionToReview")');
    expect(menuSource).toContain('t("clearingSessionHistory")');
  });

  it("clamps the menu inside the visible viewport", () => {
    expect(sessionContextMenuStyle({ x: 900, y: 700 }, { width: 960, height: 720 })).toEqual({
      left: 772,
      // Menu height estimate grew from 232 to 260 with the report-library action.
      top: 460,
    });
    expect(sessionContextMenuStyle({ x: 24, y: 32 }, undefined)).toEqual({
      left: 24,
      top: 32,
    });
  });

  it("renders as a floating overlay instead of a document-flow action block", () => {
    expect(menuSource).toContain("position={position}");
    expect(menuSource).toContain("contentClassName={styles.sessionContextMenu}");
    expect(menuSource).toContain("itemClassName={styles.sessionContextMenuItem}");
    expect(menuSource).toContain("dangerItemClassName={styles.sessionContextMenuDanger}");
    expect(sessionContextMenuStyles.sessionContextMenu).toContain("z-[80]");
    expect(sessionContextMenuStyles.sessionContextMenu).toContain("w-[188px]");
    expect(sessionContextMenuStyles.sessionContextMenuItem).toContain("!w-full");
    expect(sessionContextMenuStyles.sessionContextMenuItem).toContain("justify-start");
    expect(sessionContextMenuStyles.sessionContextMenuDanger).toContain("var(--state-error)");
    expect(sessionContextMenuStyles.sessionContextMenuDanger).not.toContain("accent-warm");
  });
});
