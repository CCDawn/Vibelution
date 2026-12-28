export type InstanceWindowRole = "workbench" | "launcher";

export type InstanceWindowTitleSource = {
  currentId?: string;
  currentShortName?: string;
  currentWorkbenchTitle?: string;
  currentLauncherTitle?: string;
  items?: Array<WorkbenchIdentity & { current?: boolean; launcherTitle?: string }>;
};

export function instanceWindowTitle(role: InstanceWindowRole, shortName = "main"): string {
  const name = String(shortName || "main").trim() || "main";
  if (role === "launcher") return "Vibelution 启动管理";
  return name === "main" ? "Vibelution 工作台" : "Vibelution 测试工作台";
}

type WorkbenchIdentity = {
  shortName?: string;
  workbenchTitle?: string;
  kind?: string;
  path?: string;
  branch?: string;
};

export function workbenchDisplayTitle(item: WorkbenchIdentity, observed?: string): string {
  // A previously open window can still report the old branch-suffixed title.
  for (const title of [observed, item.workbenchTitle]) {
    if (title?.trim() && !/^Vibelution (?:测试)?工作台 · /.test(title)) return title;
  }
  const name = item.shortName || (item.kind && item.kind !== "main" ? "branch" : "main");
  if (name === "main" && /(?:^|[\\/])Vibelution-dev[\\/]?$/i.test(item.path || "")) {
    return "Vibelution 开发工作台";
  }
  // Older servers expose the absolute checkout in the external worktree ID.
  const leaf = item.path?.replaceAll("\\", "/").match(/\/releases\/(vibe-[0-9a-f]{7,12})$/)?.[1];
  if (leaf && name === "branch+" + leaf && (!item.branch || item.branch === "detached")) {
    return "Vibelution 工作台";
  }
  return instanceWindowTitle("workbench", name);
}

export function currentInstanceWindowTitle(
  role: InstanceWindowRole,
  payload: InstanceWindowTitleSource | null | undefined,
): string {
  const current = payload?.items?.find((item) => item.current);
  if (role === "launcher") {
    return payload?.currentLauncherTitle || current?.launcherTitle || instanceWindowTitle(role);
  }
  return workbenchDisplayTitle({
    ...current,
    path: current?.path || payload?.currentId?.replace(/^worktree:/, ""),
    shortName: current?.shortName || payload?.currentShortName,
  }, payload?.currentWorkbenchTitle);
}
