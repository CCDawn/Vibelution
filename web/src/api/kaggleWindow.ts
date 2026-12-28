import { getControlToken } from "./client";

// Credentials stay out of HTTP paths, error reports and storage.
export async function connectKaggleWindow(url:string, view:string, signal:AbortSignal) {
  const {token} = await getControlToken("",signal);
  if (signal.aborted) throw new DOMException("Closed","AbortError");
  const address = new URL("/api/kaggle/server-browser/view",location.origin);
  address.protocol = address.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocket(address);
  socket.binaryType = "arraybuffer";
  socket.onopen = () => {
    if (!signal.aborted) socket.send(JSON.stringify({url,view,auth:token}));
  };
  signal.addEventListener("abort",()=>socket.close(),{once:true});
  return socket;
}
