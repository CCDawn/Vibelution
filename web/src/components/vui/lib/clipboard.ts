/**
 * Shared clipboard write for VUI primitives and conversation copy actions.
 * Prefers the async Clipboard API, then falls back to a hidden textarea +
 * `document.execCommand("copy")`. Never throws: resolves `false` on SSR,
 * missing APIs, permission denial or a failed fallback.
 */
export async function copyTextToClipboard(text: string): Promise<boolean> {
  let textArea: HTMLTextAreaElement | null = null;
  try {
    const clipboard = typeof navigator !== "undefined" ? navigator.clipboard : undefined;
    if (clipboard && typeof clipboard.writeText === "function") {
      try {
        await clipboard.writeText(text);
        return true;
      } catch {
        // Permission denied or an insecure context: try the legacy fallback.
      }
    }
    if (typeof document === "undefined" || !document.body) {
      return false;
    }
    textArea = document.createElement("textarea");
    textArea.value = text;
    textArea.setAttribute("readonly", "true");
    textArea.style.position = "fixed";
    textArea.style.top = "0";
    textArea.style.left = "-9999px";
    textArea.style.opacity = "0";
    textArea.style.pointerEvents = "none";
    document.body.appendChild(textArea);
    textArea.select();
    const copied =
      typeof document.execCommand === "function" ? document.execCommand("copy") : false;
    return copied === true;
  } catch {
    return false;
  } finally {
    textArea?.remove();
  }
}
