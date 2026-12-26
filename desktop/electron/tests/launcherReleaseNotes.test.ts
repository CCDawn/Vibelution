import { execFile, execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as gitProcess from "../src/process/gitProcess.js";
import { withLauncherReleaseNotes } from "../src/process/launcherReleaseNotes.js";

vi.mock("node:child_process", async (importOriginal) => {
  const actual = await importOriginal<typeof import("node:child_process")>();
  return { ...actual, execFile: vi.fn(actual.execFile) };
});

const mockedExecFile = vi.mocked(execFile);
const cleanupRoots: string[] = [];

type FixtureRepo = {
  root: string;
  run: (args: string[]) => string;
  commit: (message: string, files: Record<string, string | null>) => string;
};

function gitFixture(): FixtureRepo {
  const base = mkdtempSync(resolve(tmpdir(), "launcher-release-notes-"));
  cleanupRoots.push(base);
  const root = resolve(base, "repo");
  mkdirSync(root);
  const emptyConfig = resolve(base, "empty.gitconfig");
  writeFileSync(emptyConfig, "", "utf8");

  const env: NodeJS.ProcessEnv = {};
  for (const [key, value] of Object.entries(process.env)) {
    if (!key.toUpperCase().startsWith("GIT_")) env[key] = value;
  }
  env.GIT_CONFIG_NOSYSTEM = "1";
  env.GIT_CONFIG_GLOBAL = emptyConfig;

  const run = (args: string[]) => execFileSync("git", [
    "-c", "user.name=Vibelution Test",
    "-c", "user.email=vibelution-test@example.invalid",
    "-c", "commit.gpgsign=false",
    "-c", "core.autocrlf=false",
    ...args,
  ], { cwd: root, env, encoding: "utf8", windowsHide: true, stdio: ["ignore", "pipe", "pipe"] });
  run(["init", "-q"]);

  const commit = (message: string, files: Record<string, string | null>) => {
    for (const [name, content] of Object.entries(files)) {
      const target = resolve(root, name);
      if (content === null) rmSync(target, { force: true });
      else writeFileSync(target, content, "utf8");
    }
    run(["add", "-A", "--", "."]);
    run(["commit", "-q", "-m", message]);
    return run(["rev-parse", "HEAD"]).trim();
  };
  return { root, run, commit };
}

function freshnessFor(runningCommit: string, availableCommit: string, extra: Record<string, unknown> = {}) {
  return {
    current: false,
    label: "Launcher 落后本地代码",
    updateAvailable: true,
    runningBuild: {
      kind: "unpackaged",
      id: "b".repeat(64),
      electronTree: "a".repeat(40),
      sourceCommit: runningCommit,
    },
    availableBuild: {
      kind: "unpackaged",
      id: "c".repeat(64),
      electronTree: "a".repeat(40),
      sourceCommit: availableCommit,
    },
    availableBuildState: "ready",
    activeWorkState: "idle",
    ...extra,
  };
}

beforeEach(() => {
  mockedExecFile.mockClear();
});

afterEach(() => {
  for (const root of cleanupRoots.splice(0)) rmSync(root, { recursive: true, force: true });
  mockedExecFile.mockClear();
});

describe("Launcher release notes", () => {
  it("keeps the first five changes compatible while returning all eight with prefix cleanup", async () => {
    const repo = gitFixture();
    const running = repo.commit("base", {
      VERSION: "8.8.2\n",
      "CHANGELOG.md": "# Changelog\n\n## Unreleased\n- existing entry\n\n## 1.0.0 - 2026-01-01\n- old item\n",
    });
    const longChange = "长".repeat(180);
    const available = repo.commit("next", {
      VERSION: "8.9.4\n",
      "CHANGELOG.md": [
        "# Changelog",
        "",
        "## Unreleased",
        "- existing entry",
        "",
        "- **feat:** first change",
        "* fix: second change",
        "2. chore: third change",
        "- [x] fourth change",
        `> - ${longChange}`,
        "- sixth change",
        "- seventh change",
        "- eighth change",
        "",
        "## 1.1.0 - 2026-01-02",
        "- old item",
        "",
      ].join("\n"),
    });
    const freshness = freshnessFor(running, available, { extraField: { kept: true } });
    writeFileSync(resolve(repo.root, "VERSION"), "99.0.0\n", "utf8");
    writeFileSync(resolve(repo.root, "CHANGELOG.md"), "# Changelog\n- worktree must not appear\n", "utf8");

    const result = await withLauncherReleaseNotes(repo.root, freshness);

    expect(result).toEqual({
      ...freshness,
      releaseNotes: {
        runningVersion: "8.8.2",
        availableVersion: "8.9.4",
        changes: [
          "first change",
          "second change",
          "third change",
          "fourth change",
          longChange.slice(0, 160),
        ],
        changeCount: 8,
        fullChanges: [
          "first change",
          "second change",
          "third change",
          "fourth change",
          longChange.slice(0, 160),
          "sixth change",
          "seventh change",
          "eighth change",
        ],
      },
    });
    const notes = result.releaseNotes as { changes: string[]; fullChanges: string[]; changeCount: number };
    expect(notes.changes).toHaveLength(5);
    expect(notes.fullChanges).toHaveLength(8);
    expect(notes.changeCount).toBe(8);
    expect(notes.fullChanges.every((item) => item.length <= 160)).toBe(true);
  });

  it("keeps an accurate count while bounding the full change list", async () => {
    const repo = gitFixture();
    const running = repo.commit("running", {
      VERSION: "1.0.0\n",
      "CHANGELOG.md": "# Changelog\n\n## 1.0.0\n- base\n",
    });
    const entries = Array.from({ length: 105 }, (_, index) => `- change ${index + 1}`);
    const available = repo.commit("available", {
      VERSION: "2.0.0\n",
      "CHANGELOG.md": ["# Changelog", "", "## 1.0.0", "- base", ...entries, ""].join("\n"),
    });

    const notes = (await withLauncherReleaseNotes(repo.root, freshnessFor(running, available))).releaseNotes as {
      changes: string[];
      fullChanges: string[];
      changeCount: number;
    };
    expect(notes.changeCount).toBe(105);
    expect(notes.changes).toEqual(["change 1", "change 2", "change 3", "change 4", "change 5"]);
    expect(notes.fullChanges).toHaveLength(100);
    expect(notes.fullChanges.at(-1)).toBe("change 100");
  });

  it("uses diskHeadCommit only for a not_built candidate", async () => {
    const repo = gitFixture();
    const running = repo.commit("running", {
      VERSION: "1.0.0\n",
      "CHANGELOG.md": "# Changelog\n\n## 1.0.0\n- base\n",
    });
    const built = repo.commit("built", {
      VERSION: "2.0.0\n",
      "CHANGELOG.md": "# Changelog\n\n## 1.0.0\n- base\n- target from build\n",
    });
    const disk = repo.commit("disk", {
      VERSION: "3.0.0\n",
      "CHANGELOG.md": "# Changelog\n\n## 1.0.0\n- base\n- target from build\n- target from disk\n",
    });

    const ready = freshnessFor(running, built, { diskHeadCommit: disk });
    expect((await withLauncherReleaseNotes(repo.root, ready)).releaseNotes).toEqual({
      runningVersion: "1.0.0",
      availableVersion: "2.0.0",
      changes: ["target from build"],
      changeCount: 1,
      fullChanges: ["target from build"],
    });

    const pending = {
      ...ready,
      availableBuildState: "not_built",
      availableBuild: { ...(ready.availableBuild as Record<string, unknown>), sourceCommit: running },
      diskHeadCommit: built,
    };
    expect((await withLauncherReleaseNotes(repo.root, pending)).releaseNotes).toEqual({
      runningVersion: "1.0.0",
      availableVersion: "2.0.0",
      changes: ["target from build"],
      changeCount: 1,
      fullChanges: ["target from build"],
    });
  });

  it("withholds changes when the available commit is not a newer descendant", async () => {
    const repo = gitFixture();
    const older = repo.commit("older", {
      VERSION: "1.0.0\n",
      "CHANGELOG.md": "# Changelog\n\n## 1.0.0\n- legacy item\n- retained item\n",
    });
    const newer = repo.commit("newer", {
      VERSION: "2.0.0\n",
      "CHANGELOG.md": "# Changelog\n\n## 1.0.0\n- retained item\n- newer item\n",
    });

    const result = await withLauncherReleaseNotes(repo.root, freshnessFor(newer, older));

    expect(result.releaseNotes).toEqual({
      runningVersion: "2.0.0",
      availableVersion: "1.0.0",
      changes: [],
      changeCount: 0,
      fullChanges: [],
    });
  });

  it("withholds changes when candidate histories do not share an ancestry", async () => {
    const repo = gitFixture();
    const running = repo.commit("running", {
      VERSION: "1.0.0\n",
      "CHANGELOG.md": "# Changelog\n\n## 1.0.0\n- running item\n",
    });
    repo.run(["checkout", "-q", "--orphan", "side"]);
    const side = repo.commit("side", {
      VERSION: "9.0.0\n",
      "CHANGELOG.md": "# Changelog\n\n## 9.0.0\n- side item\n",
    });

    expect((await withLauncherReleaseNotes(repo.root, freshnessFor(running, side))).releaseNotes).toEqual({
      runningVersion: "1.0.0",
      availableVersion: "9.0.0",
      changes: [],
      changeCount: 0,
      fullChanges: [],
    });
  });

  it("does not produce a diff when either snapshot is missing", async () => {
    const missingChangelogRepo = gitFixture();
    const running = missingChangelogRepo.commit("running", {
      VERSION: "1.0.0\n",
      "CHANGELOG.md": "# Changelog\n\n## 1.0.0\n- base\n",
    });
    const missingChangelog = missingChangelogRepo.commit("next", {
      VERSION: "2.0.0\n",
      "CHANGELOG.md": null,
    });
    expect((await withLauncherReleaseNotes(
      missingChangelogRepo.root,
      freshnessFor(running, missingChangelog),
    )).releaseNotes).toEqual({
      runningVersion: "1.0.0",
      availableVersion: "2.0.0",
      changes: [],
      changeCount: 0,
      fullChanges: [],
    });

    const missingVersionRepo = gitFixture();
    const noVersion = missingVersionRepo.commit("no version", {
      VERSION: null,
      "CHANGELOG.md": "# Changelog\n\n## 1.0.0\n- base\n",
    });
    const withVersion = missingVersionRepo.commit("with version", {
      VERSION: "2.0.0\n",
      "CHANGELOG.md": "# Changelog\n\n## 1.0.0\n- base\n- new item\n",
    });
    expect((await withLauncherReleaseNotes(
      missingVersionRepo.root,
      freshnessFor(noVersion, withVersion),
    )).releaseNotes).toEqual({
      availableVersion: "2.0.0",
      changes: [],
      changeCount: 0,
      fullChanges: [],
    });
  });

  it("never infers commits from checkout HEAD or shorthand hashes", async () => {
    const repo = gitFixture();
    const head = repo.commit("head", {
      VERSION: "9.9.9\n",
      "CHANGELOG.md": "# Changelog\n\n## 9.9.9\n- must not be inferred\n",
    });
    const shorthand = freshnessFor(head.slice(0, 12), "HEAD", { diskHeadCommit: head });
    expect(await withLauncherReleaseNotes(repo.root, shorthand)).toEqual(shorthand);

    const rawCommitFields = {
      current: false,
      label: "keep",
      runningCommit: head,
      headCommit: head,
      diskHeadCommit: head,
      availableBuildState: "ready",
    };
    expect(await withLauncherReleaseNotes(repo.root, rawCommitFields)).toEqual(rawCommitFields);

    const missingObjects = freshnessFor("f".repeat(40), "e".repeat(40), { marker: "keep" });
    expect(await withLauncherReleaseNotes(repo.root, missingObjects)).toEqual(missingObjects);
  });

  it("does not fall through to a console launcher if silent Git is unavailable", async () => {
    const executable = vi.spyOn(gitProcess, "resolveNoConsoleGitExecutable").mockReturnValue(null);
    const state = { runningBuild: { sourceCommit: "a".repeat(40) }, availableBuild: { sourceCommit: "b".repeat(40) },
      availableBuildState: "ready" };
    try {
      const calls = mockedExecFile.mock.calls.length;
      expect(await withLauncherReleaseNotes("unavailable-git", state)).toEqual(state);
      expect(executable).toHaveBeenCalled();
      expect(mockedExecFile.mock.calls).toHaveLength(calls);
    } finally {
      executable.mockRestore();
    }
  });

  it("deduplicates concurrent and repeated refreshes and runs hidden read-only git", async () => {
    const repo = gitFixture();
    const running = repo.commit("running", {
      VERSION: "1.0.0\n",
      "CHANGELOG.md": "# Changelog\n\n## 1.0.0\n- base\n",
    });
    const available = repo.commit("available", {
      VERSION: "2.0.0\n",
      "CHANGELOG.md": "# Changelog\n\n## 1.0.0\n- base\n- cached change\n",
    });
    const freshness = freshnessFor(running, available);

    const concurrent = await Promise.all([
      withLauncherReleaseNotes(repo.root, freshness),
      withLauncherReleaseNotes(repo.root, freshness),
      withLauncherReleaseNotes(repo.root, freshness),
    ]);
    for (const result of concurrent) {
      expect(result.releaseNotes).toEqual({
        runningVersion: "1.0.0",
        availableVersion: "2.0.0",
        changes: ["cached change"],
        changeCount: 1,
        fullChanges: ["cached change"],
      });
    }

    const calls = mockedExecFile.mock.calls as unknown as Array<[string, string[], Record<string, unknown>]>;
    expect(calls).toHaveLength(5);
    for (const [command, args, options] of calls) {
      expect(command).toBe("git");
      expect(args).not.toContain("HEAD");
      expect(options).toMatchObject({
        cwd: repo.root,
        windowsHide: true,
        shell: false,
        timeout: 2000,
      });
      expect(options.env).not.toHaveProperty("GIT_DIR");
    }

    const cached = await withLauncherReleaseNotes(repo.root, freshness);
    expect(mockedExecFile).toHaveBeenCalledTimes(5);
    expect(cached.releaseNotes).toEqual({
      runningVersion: "1.0.0",
      availableVersion: "2.0.0",
      changes: ["cached change"],
      changeCount: 1,
      fullChanges: ["cached change"],
    });
  });

  it("leaves original freshness untouched when git times out or fails", async () => {
    const repo = gitFixture();
    const running = repo.commit("running", {
      VERSION: "1.0.0\n",
      "CHANGELOG.md": "# Changelog\n\n## 1.0.0\n- base\n",
    });
    const available = repo.commit("available", {
      VERSION: "2.0.0\n",
      "CHANGELOG.md": "# Changelog\n\n## 1.0.0\n- base\n- new\n",
    });
    const freshness = freshnessFor(running, available, { marker: { kept: true } });
    const realImplementation = mockedExecFile.getMockImplementation();
    expect(realImplementation).toBeTypeOf("function");

    mockedExecFile.mockImplementation(((...args: unknown[]) => {
      const callback = args[args.length - 1] as (error: unknown, stdout?: string, stderr?: string) => void;
      queueMicrotask(() => callback(
        Object.assign(new Error("git timed out"), { killed: true, code: null, signal: "SIGTERM" }),
        "",
        "",
      ));
      return { kill: () => true } as never;
    }) as never);
    try {
      expect(await withLauncherReleaseNotes(repo.root, freshness)).toEqual(freshness);
      expect(mockedExecFile).toHaveBeenCalledTimes(5);
      expect(await withLauncherReleaseNotes(repo.root, freshness)).toEqual(freshness);
      expect(mockedExecFile).toHaveBeenCalledTimes(5);
    } finally {
      mockedExecFile.mockImplementation(realImplementation as never);
    }

    const nonRepository = mkdtempSync(resolve(tmpdir(), "launcher-release-notes-nonrepo-"));
    cleanupRoots.push(nonRepository);
    expect(await withLauncherReleaseNotes(
      nonRepository,
      freshnessFor("a".repeat(40), "b".repeat(40), { label: "keep" }),
    )).toEqual(freshnessFor("a".repeat(40), "b".repeat(40), { label: "keep" }));
  });
});
