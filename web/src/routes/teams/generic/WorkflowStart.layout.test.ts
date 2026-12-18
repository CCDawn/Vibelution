import { describe, expect, it } from "vitest";

import styles from "./WorkflowStart.styles";
import source from "./WorkflowStart.tsx?raw";

function classTokens(className: string): string[] {
  return className.split(/\s+/).filter(Boolean);
}

describe("WorkflowStart layout contract", () => {
  it("uses one template column on 390px screens and restores two columns from sm upward", () => {
    const tokens = classTokens(styles.templates);

    expect(tokens).toContain("grid");
    expect(tokens).toContain("grid-cols-1");
    expect(tokens).toContain("sm:grid-cols-2");
    expect(tokens).not.toContain("grid-cols-2");
    expect(styles.templates).not.toContain("whitespace-nowrap");
  });

  it("tightens narrow-screen padding while keeping desktop spacing", () => {
    expect(classTokens(styles.content)).toEqual(expect.arrayContaining([
      "px-4",
      "py-6",
      "sm:px-8",
      "sm:py-10",
    ]));
    expect(classTokens(styles.card)).toEqual(expect.arrayContaining(["p-4", "sm:p-5"]));
    expect(classTokens(styles.header)).toEqual(expect.arrayContaining(["mb-4", "sm:mb-6"]));
  });

  it("lets template titles wrap naturally instead of collapsing into one-character columns", () => {
    const nameTokens = classTokens(styles.name);

    expect(classTokens(styles.heading)).toContain("min-w-0");
    expect(nameTokens).toContain("min-w-0");
    expect(nameTokens).toContain("flex-1");
    expect(styles.name).toMatch(/\[overflow-wrap:anywhere\]|break-words/);
    expect(nameTokens).not.toContain("truncate");
    expect(nameTokens).not.toContain("whitespace-nowrap");
    expect(classTokens(styles.count)).toEqual(expect.arrayContaining(["shrink-0", "whitespace-nowrap"]));
    expect(classTokens(styles.title)).toContain("min-w-0");
  });

  it("keeps the WorkflowStart markup wired to the responsive style slots", () => {
    expect(source).toMatch(/className=\{\[[^\]]*styles\.canvas\b/);
    expect(source).toMatch(/className=\{\[?styles\.content\b/);
    expect(source).toContain('className={styles.templates}');
    expect(source).toContain('className={styles.card}');
    expect(source).toContain('className={styles.heading}');
    expect(source).toContain('className={styles.name}');
    expect(source).toContain('className={styles.count}');
  });
});
