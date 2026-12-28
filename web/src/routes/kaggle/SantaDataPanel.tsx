import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useState } from "react";
import { Globe } from "lucide-react";
import { readSantaData, santaDataCommand, type Competition, type SantaDataAction } from "../../api/kaggle";
import { VButton, VMetricChip, VPanel, VStatusChip } from "../../components/vui";
import { KaggleWindow } from "./KaggleWindow";
import { SantaResearchPanel } from "./SantaResearchPanel";
import styles from "./SantaDataPanel.styles";

export function SantaDataPanel({item,zh}:{item:Competition;zh:boolean}) {
  const t=(cn:string,en:string)=>zh?cn:en;
  const [open,setOpen]=useState(false);
  const close=useCallback(()=>setOpen(false),[]);
  const cache=useQueryClient();
  const queryKey=["santa-data",item.teamId,item.researchProjectId,item.campaignId,item.snapshotId];
  const query=useQuery({
    queryKey,queryFn:()=>readSantaData(item),
    refetchInterval:q=>["checking","waiting"].includes(q.state.data?.status ?? "") ? 1500 : 15000,
  });
  const mutation=useMutation({
    mutationFn:(action:SantaDataAction)=>santaDataCommand(item,action),
    onMutate:()=>cache.cancelQueries({queryKey}),
    onSuccess:data=>cache.setQueryData(queryKey,data),
    onSettled:()=>{void query.refetch();},
  });
  const s=query.data;
  const waiting=s?.status==="waiting";
  const busy=waiting || s?.status==="checking";
  const dataset=s?.dataset;
  const labels={
    idle:t("等待题集","Awaiting files"), checking:t("核验中","Verifying"), waiting:t("等待下载","Watching for download"),
    verified:t("本地核验通过","Verified locally"), cancelled:t("已取消等待","Cancelled"),
    expired:t("等待已到期","Expired"), failed:t("需要处理","Action required"),
  };
  const disabled=mutation.isPending || !s || query.isError;
  const toggle=()=>mutation.mutate(busy?"cancel":"wait_for_download");
  return <VPanel ariaLabel="Santa 2026" className={styles.panel}>
    <div className={styles.row}>
      <h2 className={styles.title}>Santa 2026</h2>
      {s && <VStatusChip tone={s.status==="verified"?"success":s.status==="failed"?"warning":"neutral"}>{labels[s.status]}</VStatusChip>}
      <span className={styles.note}>{t("最小化总步数 · 提交已关闭","Minimize total steps · Submissions off")}</span>
    </div>
    {dataset && <>
      <div className={styles.row}>
        <VMetricChip label={t("题目","Puzzles")} value={String(dataset.rows)}/>
        <VMetricChip label={t("练习题","Practice")} value={String(dataset.practice)}/>
        <VMetricChip label={t("样例步数","Sample steps")} value={String(dataset.sampleScore)}/>
      </div>
      <p className={styles.note}>{t("最近核验的服务器文件，仅为本地复算，来源及官方成绩未确认。","Last verified local file. Origin and official score unconfirmed.")} {new Date(dataset.verifiedAt).toLocaleString()}</p>
    </>}
    {(!dataset || busy) && <p className={styles.note}>{waiting
      ? t("请在 Kaggle 数据页下载 ZIP。关闭工作台后服务器仍会等待到 ","Download the ZIP in Kaggle. The server will keep watching until ")+new Date(s.deadlineAt!).toLocaleTimeString()
      : t("打开 Kaggle，在比赛的 Data 页下载全部数据，再检查服务器上的 santa-2026.zip。","Open Kaggle, download all data on the Data page, then check santa-2026.zip on the server.")}</p>}
    {s?.status==="failed" && <p role="status">{s.reason==="file_missing"
      ? t("服务器下载目录中还没有 santa-2026.zip。","santa-2026.zip is missing on the server.")
      : t("文件或比赛版本未通过核验，请重新下载完整题集。","The file or competition version could not be verified. Download the complete archive again.")}</p>}
    {(mutation.isError || query.isError) && <p role="alert">{t("无法更新数据状态，请在服务器工作台重试。","Cannot update data status. Retry on the server.")}</p>}
    <div className={styles.row}>
      <VButton variant="primary" icon={<Globe size={15}/>} onPress={()=>setOpen(true)}>{t("打开 Kaggle","Open Kaggle")}</VButton>
      {!busy && <VButton onPress={()=>mutation.mutate("import_existing")} isDisabled={disabled}>{t("检查服务器文件","Check server file")}</VButton>}
      <VButton variant="secondary" onPress={toggle} isDisabled={disabled}>{busy?t("取消等待","Cancel"):t("等待新下载 · 10 分钟","Watch downloads · 10 min")}</VButton>
    </div>
    {s?.updatedAt && <span className={styles.note}>{t("最近检查 ","Last check ")+new Date(s.updatedAt).toLocaleString()}</span>}
    <SantaResearchPanel item={item} zh={zh} datasetVerified={s?.status==="verified" && !!dataset?.contract && !query.isError}/>
    {open && <KaggleWindow zh={zh} close={close} url={item.snapshot.url} watching={busy}
      toggleWatch={disabled?undefined:toggle} replayed={s?.status==="verified"?dataset?.rows:undefined}/>}
  </VPanel>;
}
