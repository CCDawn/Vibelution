import { useEffect, useRef, useState } from "react";
import { ArrowLeft, Globe } from "lucide-react";
import { connectKaggleWindow } from "../../api/kaggleWindow";
import { VButton, VDialog, VStatusChip } from "../../components/vui";
import styles from "./KaggleWindow.styles";

type Phase = "loading" | "native" | "remote" | "busy" | "failed";
type Props = {
  url:string;
  zh:boolean;
  close:()=>void;
  watching:boolean;
  toggleWatch? :()=>void;
  replayed?:number;
};

function coordinates(type:number, values:number[], button?:number) {
  const buffer = new Uint8Array(1 + values.length * 2 + (button ? 1 : 0));
  buffer[0] = type;
  const ints = new DataView(buffer.buffer);
  values.forEach((value, index)=>ints.setUint16(1+index*2,Math.round(value)));
  if (button) buffer[buffer.length-1] = button;
  return buffer;
}

export function KaggleWindow(props: Props) {
  const [opener] = useState(() => document.activeElement);
  return (
    <VDialog open title="Kaggle" hideClose data-vui="kaggle-window" className={styles.viewer}
      onOpenChange={open => { if (!open) props.close(); }}
      onCloseAutoFocus={event => {
        if (opener instanceof HTMLElement && opener.isConnected) {
          event.preventDefault();
          opener.focus({ preventScroll: true });
        }
      }}>
      <KaggleViewport {...props} />
    </VDialog>
  );
}

// Observe the panel only after the dialog portal has mounted its contents.
function KaggleViewport({url,zh,close,watching,toggleWatch,replayed}:Props) {
  const [phase,setPhase] = useState<Phase>("loading");
  const panel = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const socket = useRef<WebSocket | null>(null);
  const t = (cn:string,en:string) => zh ? cn : en;
  useEffect(()=>{
    const controller = new AbortController();
    const {signal} = controller;
    const old = document.title;
    const view = Array.from(crypto.getRandomValues(new Uint8Array(12)), byte=>byte.toString(16).padStart(2,"0")).join("");
    const title = "Vibelution-Kaggle-" + view;
    document.title = title;
    let native = false;
    let frameTimer = 0;
    let heartbeat = 0;
    let finished = false;
    function send(packet:Uint8Array) {
      const current = socket.current;
      if (current?.readyState===WebSocket.OPEN) current.send(packet);
    }
    function fit() {
      const rect = panel.current?.getBoundingClientRect();
      if (!native || !rect || !rect.width || !rect.height) return;
      send(coordinates(71,[innerWidth,innerHeight,rect.left,rect.top,rect.width,rect.height]));
    }
    function finish(reason:Phase) {
      if (finished) return;
      finished=true;
      controller.abort();
      window.clearTimeout(frameTimer);
      window.clearInterval(heartbeat);
      observer.disconnect();
      socket.current=null;
      if (document.title === title) document.title = old;
      if (canvas.current) canvas.current.width=0;
      setPhase(reason);
    }
    const observer=new ResizeObserver(fit);
    if(panel.current) observer.observe(panel.current);
    function hidden() { if(document.hidden) close(); }
    document.addEventListener("visibilitychange",hidden);
    window.addEventListener("pagehide",close);
    async function start(){
      try {
        const stream=await connectKaggleWindow(url,view,signal);
        if(signal.aborted) return;
        socket.current=stream;
        stream.onclose=event=>finish(event.code===1013?"busy":"failed");
        stream.onerror=()=>finish("failed");
        stream.onmessage=async event=>{
          if(signal.aborted) return;
          const bytes = new Uint8Array(event.data);
          if(bytes.length===1) {
            if(bytes[0]===76) {
              native=true;
              fit();
              heartbeat=window.setInterval(()=>send(Uint8Array.of(72)),1000);
            } else if(bytes[0]===78) setPhase("native");
            else if(bytes[0]===82) send(Uint8Array.of(70));
            return;
          }
          try {
            const frame=await createImageBitmap(new Blob([event.data],{type:"image/jpeg"}));
            const el=canvas.current;
            if(!el || signal.aborted) { frame.close(); return; }
            if(el.width!==frame.width) el.width=frame.width;
            if(el.height!==frame.height) el.height=frame.height;
            el.getContext("2d")?.drawImage(frame,0,0);
            frame.close();
            setPhase("remote");
            frameTimer=window.setTimeout(()=>send(Uint8Array.of(70)),120);
          } catch { finish("failed"); }
        };
      } catch { if(!signal.aborted) finish("failed"); }
    }
    void start();
    return ()=>{
      finished=true;
      controller.abort();
      window.clearTimeout(frameTimer);
      window.clearInterval(heartbeat);
      observer.disconnect();
      document.removeEventListener("visibilitychange",hidden);
      window.removeEventListener("pagehide",close);
      if(document.title===title) document.title=old;
      socket.current=null;
    };
  },[url,close]);

  function point(x:number,y:number,button:number) {
    const el=canvas.current,stream=socket.current;
    if(phase!=="remote" || !el || stream?.readyState!==WebSocket.OPEN) return;
    const bounds=el.getBoundingClientRect();
    const scale=Math.min(bounds.width/el.width,bounds.height/el.height);
    const px=Math.floor((x-bounds.left-(bounds.width-scale*el.width)/2)/scale);
    const py=Math.floor((y-bounds.top-(bounds.height-scale*el.height)/2)/scale);
    if(px<0 || px>=el.width || py<0 || py>=el.height) return;
    stream.send(coordinates(80,[px,py],button));
  }
  return <>
    <div className={styles.toolbar}>
      <VButton variant="secondary" icon={<ArrowLeft size={15}/>} onPress={close}>{t("返回工作台","Back")}</VButton>
      <Globe aria-hidden="true" size={15}/><strong>Kaggle</strong>
      <span className={styles.caption}>{t("服务器浏览器","Server browser")}</span>
      {replayed ? <VStatusChip tone="success">{t("回放完成","Replayed")} · {replayed}</VStatusChip> :
        toggleWatch && <VButton variant="secondary" onPress={toggleWatch}>
          {watching ? t("停止等待下载","Stop watching"):t("下载后自动回放","Replay after download")}
        </VButton>}
    </div>
    <div className={styles.viewport} ref={panel}>
      {phase==="loading" && <span role="status">{t("正在打开 Kaggle…","Opening Kaggle…")}</span>}
      {(phase==="failed" || phase==="busy") && <span role="alert">
        {phase==="busy" ? t("另一个页面正在使用 Kaggle。请先关闭那个页面。","Kaggle is open in another view.") :
          t("浏览器连接已断开。请返回工作台重新打开。","Browser disconnected. Return to the workbench and reopen.")}
      </span>}
      <canvas ref={canvas} aria-label={t("Kaggle 网页","Kaggle web page")} tabIndex={phase==="remote"?0:-1}
        className={phase==="remote"?styles.screen:styles.hidden}
        onClick={event=>{ event.currentTarget.focus(); point(event.clientX,event.clientY,1); }}
        onWheel={event=>{if(event.deltaY) point(event.clientX,event.clientY,event.deltaY>0?5:4);}}
        onKeyDown={event=>{
          if(phase!=="remote" || event.altKey || event.ctrlKey || event.metaKey || event.nativeEvent.isComposing) return;
          const code = /^[ -~]$/.test(event.key) ? event.key.charCodeAt(0) :
            ({Backspace:8,Tab:9,Enter:13,Delete:127} as Record<string,number>)[event.key];
          if(!code) return;
          event.preventDefault();
          event.stopPropagation();
          if(socket.current?.readyState===WebSocket.OPEN) socket.current.send(Uint8Array.of(75,code));
        }}/>
    </div>
  </>;
}
