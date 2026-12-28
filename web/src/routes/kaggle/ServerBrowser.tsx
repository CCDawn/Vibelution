import { useCallback, useEffect, useState } from "react";
import { Globe } from "lucide-react";
import { watchSantaZip, type SantaReplay } from "../../api/kaggle";
import { VButton } from "../../components/vui";
import { KaggleWindow } from "./KaggleWindow";

const santa = "https://www.kaggle.com/competitions/santa-2026";

export function ServerBrowser({ zh, competitionUrl }: { zh: boolean; competitionUrl: string }) {
  const url = competitionUrl.trim() || santa;
  return <BrowserAction key={url} url={url} zh={zh} />;
}

function BrowserAction({ zh, url }: { zh: boolean; url: string }) {
  const [open, setOpen] = useState(false);
  const close = useCallback(() => setOpen(false), []);
  const [watching, setWatching] = useState(false);
  const [failed, setFailed] = useState(false);
  const [result, setResult] = useState<SantaReplay>();
  const isSanta = /^https:\/\/(?:www\.)?kaggle\.com\/(?:competitions|c)\/santa-2026(?:[/?#]|$)/.test(url);
  const text = (cn: string, en: string) => zh ? cn : en;

  // Only the explicit action inside Santa grants a wait for a new download.
  useEffect(() => {
    if (!watching) return;
    let active = true;
    let timer: number | undefined;
    const end = Date.now() + 10 * 60_000;
    async function poll(previous: string | null) {
      if (!active) return;
      try {
        if (Date.now() >= end) throw new Error();
        const response = await watchSantaZip(previous);
        if (!active) return;
        if (response.replay) {
          setResult(response.replay);
          setWatching(false);
        } else {
          timer = window.setTimeout(() => void poll(response.version), 5000);
        }
      } catch {
        if (!active) return;
        setFailed(true);
        setWatching(false);
      }
    }
    void poll(null);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [watching]);

  function toggleWatch() {
    setFailed(false);
    setResult(undefined);
    setWatching(value => !value);
  }

  return <>
    {!open && watching && <>
      <span role="status">{text("等待下载 Santa 2026 数据", "Waiting for Santa 2026 data")}</span>
      <VButton variant="secondary" onPress={toggleWatch}>{text("取消", "Cancel")}</VButton>
    </>}
    {!open && failed && <span role="alert">{text("未能回放，请重新打开 Kaggle 后重试。", "Replay failed. Reopen Kaggle to retry.")}</span>}
    {!open && result && <span role="status">
      {text("本地样例，来源未核实", "Local sample, origin unverified")} · {result.rows} {text("题", "puzzles")} · {result.score} {text("步", "steps")}
    </span>}
    <VButton variant="secondary" icon={<Globe size={15} />} onPress={() => setOpen(true)}>
      {text("打开 Kaggle", "Open Kaggle")}
    </VButton>
    {open && <KaggleWindow url={url} zh={zh} close={close} watching={watching}
      toggleWatch={isSanta ? toggleWatch : undefined} replayed={result?.rows} />}
  </>;
}
