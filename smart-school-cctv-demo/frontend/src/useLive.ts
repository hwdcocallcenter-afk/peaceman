import { useEffect, useRef, useState } from "react";
import { LiveMsg } from "./api";

export interface Toast { key: number; msg: LiveMsg }
export interface LiveHooks { onMessage?: (msg: LiveMsg) => void; onOpen?: () => void }

/** Server-Sent Events from /api/stream/events. `tick` increments on every message so pages can refetch.
 *  `hooks.onOpen` runs on every (re)connection so the caller can catch up on anything missed while disconnected. */
export function useLive(enabled: boolean, hooks: LiveHooks = {}) {
  const [tick, setTick] = useState(0);
  const [connected, setConnected] = useState(false);
  const [feed, setFeed] = useState<LiveMsg[]>([]);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const seq = useRef(0);
  const hooksRef = useRef(hooks);
  hooksRef.current = hooks;

  useEffect(() => {
    if (!enabled) return;
    const es = new EventSource("/api/stream/events");
    es.onopen = () => { setConnected(true); hooksRef.current.onOpen?.(); };
    es.onerror = () => setConnected(false); // EventSource reconnects on its own
    es.onmessage = (m) => {
      const msg = JSON.parse(m.data) as LiveMsg;
      setTick((t) => t + 1);
      hooksRef.current.onMessage?.(msg);
      if (msg.type === "event" && msg.event) {
        setFeed((f) => [msg, ...f].slice(0, 12));
        if (msg.event.outcome === "technical") {  // camera problems get a short toast; alerts about people use the red alert notice
          const key = ++seq.current;
          setToasts((t) => [...t, { key, msg }].slice(-4));
          setTimeout(() => setToasts((t) => t.filter((x) => x.key !== key)), 8000);
        }
      }
    };
    return () => es.close();
  }, [enabled]);

  return { tick, connected, feed, toasts, dismiss: (key: number) => setToasts((t) => t.filter((x) => x.key !== key)) };
}
