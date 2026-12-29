import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  kaggleTeamId, listKaggleProjects, readCompetition, resolveKaggleProject,
  type Competition, type KaggleProject,
} from "../../api/kaggle";
import { VButton, VDialog, VInput, VPanel, VStatusChip } from "../../components/vui";
import { CampaignPanel } from "./KaggleRoute";
import styles from "./KaggleWorkspace.styles";
import { SantaDataPanel } from "./SantaDataPanel";
import { ServerBrowser } from "./ServerBrowser";

const projectsKey = ["kaggle", "native-projects"];
const projectKey = (p:string,c:string) => ["kaggle-campaign",kaggleTeamId,p,c];
const names:Record<string,string> = {
  "santa-2026":"Santa 2026",
  "squares-in-squares":"Squares in Squares",
  "playground-series-s6e12":"Playground S6E12",
};

function WorkspacePanel({item, zh}:{item:Competition;zh:boolean}) {

  if (item.snapshot.slug === "squares-in-squares" && item.localScoring) return <>
    <div className={styles.row}>
      <ServerBrowser zh={zh} competitionUrl={item.snapshot.url} />
      <span className={styles.note}>{zh ? "本地实验，提交已关闭" : "Research lead · Local experiments only"}</span>
    </div>
    <CampaignPanel item={item} zh={zh}/>
  </>;
  return <VPanel ariaLabel={item.snapshot.slug} className={styles.panel}>
    <div className={styles.row}>
      <h2 className={styles.title}>{names[item.snapshot.slug] ?? item.snapshot.slug}</h2>
      <VStatusChip tone="neutral">{zh ? "仅调研" : "Research only"}</VStatusChip>
      <ServerBrowser zh={zh} competitionUrl={item.snapshot.url}/>
    </div>
    <p className={styles.note}>{zh ? "当前项目还没有可用的实验和评分配置。可以浏览赛题，暂不启动实验。" : "Browse the competition. A verified experiment and scoring setup is required to start."}</p>
  </VPanel>;
}

export function KaggleWorkspace({zh}:{zh:boolean}) {
  const [params,setParams] = useSearchParams();
  const cache = useQueryClient();
  const [switching, setSwitching] = useState(false);
  const [url,setUrl] = useState("");
  const projects = useQuery({queryKey:projectsKey,queryFn:listKaggleProjects,refetchOnMount:"always"});
  const all = projects.data ?? [];
  const first = all.find(p=>p.slug==="santa-2026") ?? all[0];
  const explicit = params.has("kgCampaign") || params.has("kgProject");
  const pid = (explicit ? params.get("kgProject") : first?.researchProjectId) || "";
  const cid = (explicit ? params.get("kgCampaign") : first?.campaignId) || "";
  const selected = useQuery({
    queryKey:projectKey(pid,cid), enabled:Boolean(pid && cid),
    queryFn:()=>readCompetition({teamId:kaggleTeamId,researchProjectId:pid},cid),
  });
  function select(p:Pick<KaggleProject,"researchProjectId"|"campaignId">) {
    setSwitching(false);
    setParams(current=>{
      const next = new URLSearchParams(current);
      next.set("kgProject",p.researchProjectId);
      next.set("kgCampaign",p.campaignId);
      next.set("teamView","research");
      return next;
    });
  }
  const open = useMutation({
    mutationFn:resolveKaggleProject,
    onSuccess:item=>{
      cache.setQueryData(projectKey(item.researchProjectId,item.campaignId),item);
      void cache.invalidateQueries({queryKey:projectsKey});
    },
  });
  function create(value:string) {
    open.mutate(value,{onSuccess:item=>{setUrl("");select(item);}});
  }
  const text = (cn:string,en:string)=>zh?cn:en;
  const picker = <VPanel ariaLabel={text("比赛项目","Projects")} className={styles.panel}>
      <div className={styles.projectBar}>
        <div className={styles.row}>
          <h2 className={styles.title}>{text("比赛项目","Projects")}</h2>
          {all.map(p=><VButton key={p.campaignId} variant={cid===p.campaignId ? "primary":"secondary"}
            isDisabled={open.isPending} onPress={()=>select(p)}>{names[p.slug] ?? p.name}</VButton>)}
        </div>
        <div className={styles.openProject}>
          <VInput aria-label={text("比赛链接","Competition URL")} placeholder={text("粘贴 Kaggle 比赛链接","Paste a Kaggle competition URL")}
            value={url} onChange={event=>setUrl(event.target.value)}
            onKeyDown={event=>{if(event.key==="Enter" && !event.nativeEvent.isComposing && url.trim() && !open.isPending) create(url.trim());}} />
          <VButton onPress={()=>create(url.trim())} isDisabled={!url.trim() || open.isPending}>{text("打开课题","Open competition")}</VButton>
        </div>
      </div>
      {!projects.isPending && <div className={styles.row}>
        {["santa-2026","squares-in-squares"].filter(slug=>!all.some(p=>p.slug===slug)).map(slug=>
          <VButton key={slug} variant="ghost" isDisabled={open.isPending}
            onPress={()=>create("https://www.kaggle.com/competitions/"+slug)}>{text("添加 ","Add ")+names[slug]}</VButton>)}
      </div>}
      {(open.isPending || projects.isLoading || selected.isLoading) && <p role="status">{text("正在读取比赛资料…","Loading competition…")}</p>}
      {(projects.isError || open.isError || selected.isError || (explicit && (!pid || !cid))) &&
        <p role="alert">{text("无法打开课题，请核对比赛链接或重新选择项目。","Check the link or select a project again.")}</p>}
    </VPanel>;
  const item = selected.data;
  if (item?.snapshot.slug === "santa-2026") return <>
    <SantaDataPanel key={item.campaignId} item={item} zh={zh} projects={()=>setSwitching(true)}/>
    {switching && <VDialog open onOpenChange={setSwitching} size="lg" title={text("切换或添加比赛","Switch or add competition")}>
      {picker}
    </VDialog>}
  </>;
  return <div className={styles.content}>
    {picker}
    {selected.data && <WorkspacePanel key={selected.data.campaignId} item={selected.data} zh={zh}/>}
  </div>;
}
