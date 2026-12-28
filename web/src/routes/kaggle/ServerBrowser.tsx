import { useEffect, useRef, useState } from "react";
import { Monitor, RefreshCw } from "lucide-react";
import {
  downloadServerSanta, replayBrowserSanta, serverBrowserAction, watchSantaZip, type BrowserMode,
  type SantaReplay, type ServerBrowserAction, type ServerBrowserReport,
} from "../../api/kaggle";
import { VButton, VInput, VMetricChip, VPanel, VStatusChip, VStringSelect } from "../../components/vui";
import styles from "./ServerBrowser.styles";

const santa = "https://www.kaggle.com/competitions/santa-2026";

type TabController = { forwardWheel?: (element: HTMLElement | null) => Promise<void> };

function TabPreview({ zh }: { zh: boolean }) {
  const video = useRef<HTMLVideoElement>(null);
  const stream = useRef<MediaStream | null>(null);
  const generation = useRef(0);
  const controller = useRef<TabController | null>(null);
  const [wheel, setWheel] = useState<"off" | "on" | "denied">("off");
  const [phase, setPhase] = useState<"idle" | "choosing" | "sharing" | "error">("idle");
  function stop() {
    generation.current++;
    stream.current?.getTracks().forEach(track => track.stop());
    stream.current = null;
    controller.current = null;
    if (video.current) video.current.srcObject = null;
  }
  useEffect(() => () => stop(), []);
  async function start() {
    stop();
    const id = generation.current;
    setPhase("choosing");
    try {
      setWheel("off");
      const Controller = (window as Window & {CaptureController?: new () => TabController}).CaptureController;
      const control = Controller ? new Controller() : undefined;
      const selected = await navigator.mediaDevices.getDisplayMedia({
        video: { displaySurface: "browser" }, audio: false, selfBrowserSurface: "exclude",
        monitorTypeSurfaces: "exclude", surfaceSwitching: "exclude", controller: control,
      } as DisplayMediaStreamOptions);
      const [track] = selected.getVideoTracks();
      if (generation.current !== id || !video.current || track?.getSettings().displaySurface !== "browser") {
        selected.getTracks().forEach(t => t.stop());
        if (generation.current === id) setPhase("error");
        return;
      }
      controller.current = control ?? null;
      stream.current = selected;
      track.onended = () => { if (generation.current === id) { stop(); setPhase("idle"); } };
      video.current.srcObject = selected;
      setPhase("sharing");
    } catch { if (generation.current === id) setPhase("error"); }
  }
  return <>
    <div className={styles.row}>
      <VButton variant="secondary" isDisabled={phase === "choosing"} onPress={() => {
        if (phase === "sharing") { stop(); setPhase("idle"); } else void start();
      }}>{phase === "sharing" ? (zh ? "停止预览" : "Stop preview") : (zh ? "选择标签页预览" : "Preview a tab")}</VButton>
      {phase === "sharing" && controller.current?.forwardWheel &&
        <VButton variant="secondary" onPress={async () => {
          const current = controller.current;
          if (!current?.forwardWheel || !video.current) return;
          try {
            await current.forwardWheel(wheel === "on" ? null : video.current);
            if (current === controller.current) setWheel(wheel === "on" ? "off" : "on");
          } catch { if (current === controller.current) setWheel("denied"); }
        }}>{wheel === "on" ? (zh ? "停止同步滚动" : "Stop scrolling") : (zh ? "同步滚动" : "Forward scroll")}</VButton>}
      {phase === "sharing" && wheel === "denied" && <span role="status">{zh ? "未授权滚动" : "Scroll permission unavailable"}</span>}
      <span className={styles.muted}>{zh ? "请只选择比赛标签。画面仅在本页显示，不上传。登录时请停止预览。" :
        "Select the competition tab only. Local preview only. Stop before signing in."}</span>
    </div>
    {phase === "error" && <p role="status">{zh ? "未共享标签页。仍可在原窗口操作。" : "No tab shared. Use the original window."}</p>}
    <video ref={video} className={styles.video} hidden={phase !== "sharing"} autoPlay muted playsInline />
  </>;
}

export function ServerBrowser({zh, competitionUrl}: {zh:boolean; competitionUrl:string}) {
  const url = competitionUrl.trim() || santa;
  const [mode, setMode] = useState<BrowserMode>("existing");
  return <BrowserTask key={url + ":" + mode} mode={mode} setMode={setMode} url={url} zh={zh}/>;
}

function BrowserTask({zh,url,mode,setMode}: {zh:boolean;url:string;mode:BrowserMode;setMode:(m:BrowserMode)=>void}) {
  const [state,setState] = useState<ServerBrowserReport>();
  const [account,setAccount] = useState("");
  const [file,setFile] = useState<File>();
  const [result,setResult] = useState<SantaReplay>();
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const locked = useRef(false);
  const [waitFor,setWaitFor] = useState<"api"|"zip">();
  const waiting = !!waitFor;
  const job = useRef(0);
  const timer = useRef<number | undefined>(undefined);
  function invalidate() {
    job.current++;
    window.clearTimeout(timer.current);
  }
  useEffect(() => () => invalidate(), []);
  function stopWaiting() {
    invalidate();
    setWaitFor(undefined);
  }
  const [manual,setManual] = useState(false);
  const text = (cn:string,en:string) => zh ? cn : en;
  const title = text("服务器浏览器","Server browser");
  const isSanta = /^https:\/\/(?:www\.)?kaggle\.com\/(?:competitions|c)\/santa-2026(?:\/|$)/.test(url);
  // A single, explicit read-only grant. Polling never performs a web click.
  function awaitEntry() {
    if (locked.current || waiting || manual || !isSanta || state?.api !== "match" || state.entered !== false) return;
    const owner = account.trim();
    const id = ++job.current;
    const end = Date.now() + 10 * 60_000;
    setWaitFor("api"); setError(""); setResult(undefined);
    async function check() {
      if (id !== job.current) return;
      try {
        if (Date.now() >= end) throw new Error();
        const report = await serverBrowserAction("probe",url,owner,mode);
        if (id !== job.current) return;
        setState(report);
        if (report.api !== "match" || report.page === "login" || report.entered === null || Date.now() >= end) {
          if (report.page === "login") setManual(true);
          throw new Error();
        }
        if (!report.entered) {
          timer.current = window.setTimeout(check, 15_000);
          return;
        }
        setWaitFor(undefined);
        locked.current = true;
        setBusy(true);
        try { setResult(await downloadServerSanta(owner)); }
        finally { locked.current = false; setBusy(false); }
      } catch {
        if (id === job.current) {
          stopWaiting();
          setError(text("等待已停止，请重新核验本机账号和报名状态。","Paused. Recheck the local account and entry."));
        }
      }
    }
    timer.current = window.setTimeout(check, 15_000);
  }
  async function awaitZip() {
    if (locked.current || waiting || !isSanta) return;
    const id = ++job.current;
    const end = Date.now() + 10 * 60_000;
    setWaitFor("zip"); setError(""); setResult(undefined);
    async function poll(previous: string | null) {
      if (id !== job.current) return;
      try {
        if (Date.now() >= end) throw new Error();
        const response = await watchSantaZip(previous);
        if (id !== job.current) return;
        if (response.replay) {
          stopWaiting();
          setResult(response.replay);
        } else timer.current = window.setTimeout(() => void poll(response.version), 5000);
      } catch {
        if (id === job.current) {
          stopWaiting();
          setError(text("已停止等待，未能回放新下载的 ZIP。请手动选择文件。","Stopped waiting. Choose a ZIP manually."));
        }
      }
    }
    await poll(null);
  }
  async function run(action:ServerBrowserAction | "archive" | "download") {
    if (locked.current || waiting) return;
    locked.current = true;
    setBusy(true); setError(""); setResult(undefined);
    const previous = state;
    if (action !== "archive") setState(undefined);
    try {
      if (action === "archive" && file && isSanta) {
        if (file.size > 32 * 1024 * 1024 || !file.size) throw new Error();
        setResult(await replayBrowserSanta(file));
      } else if (action === "download" && isSanta && !manual && previous?.api === "match" && previous.entered) {
        setResult(await downloadServerSanta(account.trim()));
      } else if (action !== "archive" && action !== "download") {
        const report = await serverBrowserAction(action,url,account.trim(),mode);
        setState(report);
        if (action === "takeover" || report.page === "login") setManual(true);
        if ((action === "inspect" && report.page === "competition") ||
          (action === "probe" && report.api === "match" && report.page !== "login")) setManual(false);
      }
    } catch {
      setError(action === "archive" ? text("请核对 Santa 2026 完整原始 ZIP，最大 32 MiB。","Check the original Santa ZIP (32 MiB max).") :
        text("未完成操作。请检查服务器桌面、比赛链接和本机授权。","Check the server desktop, competition URL and local authorization."));
    } finally { locked.current = false; setBusy(false); }
  }
  const page = state && ({
    unknown: text("未定位网页","No page identified"),login: text("等待网页登录","Sign-in required"),
    competition: text("找到 Kaggle 窗口，身份未核实","Kaggle window found, identity unverified"),
    opening: text("已请求打开，请刷新","Open requested, refresh to check"),
    ambiguous: text("多个窗口，请手动切换","Multiple windows, switch manually"),
  })[state.page];
  const api = state && ({
    missing: text("未安装本机客户端","Client missing"), unchecked: text("未核验","Unchecked"),
    match: text("账号匹配","Account matched"), mismatch: text("账号不匹配","Mismatch"), unknown:text("不可用","Unavailable"),
  })[state.api];
  return <VPanel ariaLabel={title} className={styles.box}>
    <div className={styles.row}>
      <Monitor size={16} aria-hidden="true"/><h2 className={styles.heading}>{title}</h2>
      <VStatusChip tone="neutral">{text("仅下载与回放","Download and replay only")}</VStatusChip>
      {manual && <VStatusChip tone="warning">{text("人工接管中","Manual control")}</VStatusChip>}
    </div>
    <div className={styles.row}>
      <VStringSelect ariaLabel={text("服务器浏览器资料","Server browser profile")} value={mode}
        isDisabled={busy || waiting} onValueChange={value=>setMode(value as BrowserMode)}
        options={[
          {value:"existing",label:text("复用服务器 Vibelution Chrome","Existing server Vibelution Chrome")},
          {value:"competition",label:text("按比赛隔离","Separate competition profile")},
          {value:"guest",label:text("访客窗口","Guest window")},
        ]}/>
      <span className={styles.muted}>{mode==="existing" ? text("复用已有登录。","Reuse existing sign-in.") :
        mode==="guest" ? text("关闭所有访客窗口后结束会话。","Close all guest windows to end the session.") :
        text("单独保存该比赛的登录。","Sign-in saved separately for this competition.")}
        {text(" 留空比赛链接时使用 Santa 2026。"," Defaults to Santa 2026 when the URL is blank.")}</span>
    </div>
    <div className={styles.row}>
      <VButton isDisabled={busy || waiting} onPress={()=>void run("rules")}>{text("打开规则页","Open rules")}</VButton>
      <VButton variant="secondary" isDisabled={busy || waiting} onPress={()=>void run("data")}>{text("打开数据页","Open data")}</VButton>
      <VButton variant="secondary" isDisabled={busy || waiting} icon={<RefreshCw size={14}/>} onPress={()=>void run("inspect")}>{manual ? text("完成接管并检查窗口","Finish and inspect") : text("检查服务器窗口","Inspect server window")}</VButton>
      <VButton variant="secondary" isDisabled={busy || waiting || !state || !["login","competition"].includes(state.page)}
        onPress={()=>void run("takeover")}>{text("接管原窗口","Take over window")}</VButton>
    </div>
    {state && <div className={styles.row} role="status">
      <VMetricChip label={text("浏览器","Browser")} value={state.profile === "running" ? text("运行中","Running") : state.profile === "ready" ? text("已有资料","Profile ready") : text("不可用","Unavailable")}/>
      <span>{page}</span><VMetricChip label="API" value={api ?? "—"}/>
      {state.entered !== null && <VMetricChip label={text("API 报名状态","API entry")} value={state.entered ? text("已报名","Entered") : text("未报名","Not entered")}/>}
    </div>}
    {!manual && <TabPreview zh={zh}/>}
    <div className={styles.section}>
      <div className={styles.row}>
        <VInput autoComplete="off" aria-label={text("预期 Kaggle 用户名","Expected Kaggle username")} placeholder={text("预期 Kaggle 用户名","Expected Kaggle username")}
          disabled={busy || waiting} value={account} onChange={event=>{setAccount(event.target.value);setState(undefined);setResult(undefined);}}/>
        <VButton variant="secondary" isDisabled={busy || waiting || !account.trim()} onPress={()=>void run("probe")}>{manual ? text("重新核验 API 并恢复","Recheck API and resume") : text("核验本机 API","Check local API")}</VButton>
        {isSanta && <VButton isDisabled={busy || waiting || manual || state?.api!=="match" || !state.entered}
          onPress={()=>void run("download")}>{text("下载并回放","Download and replay")}</VButton>}
      </div>
      <p className={styles.muted}>{text("网页与 API 分别授权。窗口标题不能证明账号。未配置 API 时可在比赛数据页下载 ZIP 后直接回放。",
        "Website and API permissions are independent. Window titles do not verify identity. Without API access, download the ZIP from Data and replay it here.")}</p>
    </div>
    {isSanta && !manual && waitFor !== "zip" && (waiting || (state?.api === "match" && state.entered === false)) && <div className={styles.row}>
      <VButton variant="secondary" isDisabled={busy} onPress={waiting ? stopWaiting : awaitEntry}>
        {waiting ? text("停止等待","Stop waiting") : text("报名后自动下载并回放","Download and replay after entry")}
      </VButton>
      <span className={styles.muted}>{text("在此页面最多等待 10 分钟，每 15 秒核验一次账号和报名状态。关闭页面即停止等待。",
        "Checks account and entry every 15 seconds for up to 10 minutes. Leaving stops the wait.")}</span>
    </div>}
    {isSanta && <div className={styles.section}>
      <div className={styles.row}>
        <VButton variant="secondary" isDisabled={busy || waitFor==="api"} onPress={waitFor==="zip" ? stopWaiting : awaitZip}>
          {waitFor==="zip" ? text("停止等待下载","Stop watching") : text("等待网页下载并回放","Watch for browser download")}
        </VButton>
        <span className={styles.muted}>{text("开启后 10 分钟内只检查服务器 ~/Downloads/santa-2026.zip 的新版本。其他文件名请手动选择。",
          "For 10 minutes, checks only for a new ~/Downloads/santa-2026.zip on this server. Select other filenames manually.")}</span>
      </div>
      <div className={styles.row}>
      <VInput type="file" aria-label="Santa 2026 ZIP" accept=".zip,application/zip" disabled={busy || waiting} onChange={event=>{setFile(event.target.files?.[0]);setResult(undefined);}}/>
      <VButton variant="secondary" isDisabled={busy || waiting || !file} onPress={()=>void run("archive")}>{text("回放 ZIP 样例","Replay ZIP sample")}</VButton>
      </div>
    </div>}
    {busy && <p role="status">{text("正在处理，请勿重复操作。","Working…")}</p>}
    {error && <p role="alert">{error}</p>}
    {result && <div className={styles.section} role="status">
      <strong>{result.source==="kaggle-api" ? text("官方 API 下载","Official API download") : text("本地文件，来源未核实","Local file, origin unverified")}</strong>
      <div className={styles.row}>
        <VMetricChip label={text("已回放","Replayed")} value={String(result.rows)}/>
        <VMetricChip label={text("练习题格式通过","Practice parsed")} value={String(result.practice)}/>
        <VMetricChip label={text("本地样例总步数","Local sample steps")} value={String(result.score)}/>
      </div>
      <details><summary>{result.evaluator} · SHA-256</summary>{Object.entries(result.hashes).map(([name,hash])=>
        <p className={styles.hash} key={name}>{name} · {hash}</p>)}</details>
    </div>}
  </VPanel>;
}
