export type InstanceWindowRole = "workbench" | "launcher";

export function instanceWindowTitle(
  role: InstanceWindowRole,
  shortName = process.env.VIBELUTION_INSTANCE_SHORT_NAME || "main",
  workspaceRoot = ""
): string {
  const name = String(shortName || "main").trim() || "main";
  if (role === "launcher") return "Vibelution 启动管理";
  // The renderer replaces this startup title with the Launcher identity.
  if (name !== "main") return "Vibelution 测试工作台";
  return /(?:^|[\\/])Vibelution-dev[\\/]?$/i.test(workspaceRoot)
    ? "Vibelution 开发工作台" : "Vibelution 工作台";
}
