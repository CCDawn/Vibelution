import "../design/route-css/workbench-secondary.tailwind.css";
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { getLauncherBranchInstances, isLauncherProjectNotSelected, listLauncherProjects, selectLauncherProject } from "../api/launcher";
import { queryKeys } from "../api/queryKeys";
import { VButton, VDenseOpsPage, VStateSurface, useVToast } from "../components/vui";
import { useLauncherLanguage } from "../i18n/useLauncherLanguage";
import { LauncherRoute } from "./LauncherRoute";
import styles from "./LauncherProjectRoute.styles";

/** A project is selected independently of the resident assistant and its window. */
export function LauncherProjectRoute() {
  const lang = useLauncherLanguage();
  const client = useQueryClient();
  const projects = useQuery({ queryKey:queryKeys.launcherBranchInstances(), queryFn:()=>getLauncherBranchInstances(), retry:false });
  const [pending,setPending] = useState(false);
  const [error,setError] = useState("");
  const { toast } = useVToast();
  const zh = lang === "zh";
  const unselected = isLauncherProjectNotSelected(projects.error);
  const catalog = useQuery({
    queryKey: ["launcher", "project-choices"], queryFn: listLauncherProjects,
    enabled: unselected, retry: false, gcTime: 0, refetchOnWindowFocus: false,
  });
  async function selectProject(id?: string) {
    if (pending) return;
    setPending(true);
    setError("");
    try {
      const result = await selectLauncherProject(id);
      if (!result.connected) return;
      if (result.remembered === false) toast(zh ? "已打开项目，但未能保存选择，下次需要重新选择。" : "Project opened. Could not save your selection.", {tone:"warning"});
      await Promise.all([
        client.invalidateQueries({queryKey:queryKeys.launcherBranchInstances()}),
        client.invalidateQueries({queryKey:queryKeys.launcherStatus()}),
        client.invalidateQueries({queryKey:["launcher-assistant", "project-index"]}),
      ]);
    } catch {
      setError(zh ? "无法打开项目，请检查目录和连接后重试。" : "Check the project folder and connection, then retry.");
      void catalog.refetch();
    } finally { setPending(false); }
  }
  if (projects.isPending) return <VStateSurface fill tone="loading" title={zh ? "正在读取项目…" : "Loading project…"}/>;
  if (!unselected) return <LauncherRoute/>;
  const choices = catalog.data?.projects ?? [];
  const partial = catalog.isError || catalog.data?.partial;
  return <VDenseOpsPage title={zh ? "项目与分支" : "Projects & branches"} className={styles.page} bodyClassName={styles.body}>
    <div className={styles.list}>
      <div className={styles.header}>
        <span className={styles.count}>{zh ? "可选项目" : "Available projects"}</span>
        <VButton variant="ghost" isPending={catalog.isFetching} isDisabled={pending}
          onPress={()=>{setError(""); void catalog.refetch();}}>{zh ? "重新查找" : "Find again"}</VButton>
        <VButton variant={choices.length ? "secondary" : "primary"} isPending={pending}
          onClick={()=>void selectProject()}>{zh ? "选择项目" : "Select project"}</VButton>
      </div>
      {error && <VStateSurface tone="error" title={error}/>}
      {partial && <p role="status" className={styles.meta}>{zh ? "部分项目来源暂时不可用，请检查连接后重新查找。" : "Some locations are unavailable. Check your connection and try again."}</p>}
      {choices.map(item=><div className={styles.row} key={item.id}>
        <div className={styles.label}>
          <strong>{item.name}</strong>
          <span className={styles.meta}>{[item.recent && (zh ? "上次选择" : "Last selected"),
            item.source === "server" && (zh ? "服务器" : "Server"), item.root].filter(Boolean).join(" · ")}</span>
        </div>
        <VButton variant="primary" isDisabled={!item.available || pending || catalog.isFetching}
          aria-label={(zh ? "打开 " : "Open ") + item.name} onPress={()=>void selectProject(item.id)}>
          {item.available ? (zh ? "打开" : "Open") : (zh ? "目录不可用" : "Unavailable")}
        </VButton>
      </div>)}
      {!choices.length && (catalog.isFetching
        ? <VStateSurface tone="loading" title={zh ? "正在查找项目…" : "Looking for projects…"}/>
        : <VStateSurface tone="empty" title={zh ? "选择一个本地项目" : "Select a local project"}>
          {zh ? "可以选择本机或已挂载的服务器项目目录。选定后，下次打开助理会自动恢复。" : "Select a local or mounted server project. Your choice will be restored next time."}
        </VStateSurface>)}
    </div>
  </VDenseOpsPage>;
}
