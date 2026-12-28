import { useEffect, useRef, useState } from "react";
import { framePollDelay } from "../cameraState";

/** A camera picture refreshed with short requests (one frame at a time) instead of an endless MJPEG connection.
 *  Browsers allow ~6 connections per server; endless streams used them all and starved every other request. */
export function LiveImage({ cameraId, alt, paused = false }: { cameraId: number; alt: string; paused?: boolean }) {
  const n = useRef(0);
  const timer = useRef<number | undefined>(undefined);
  const [src, setSrc] = useState(`/api/cameras/${cameraId}/frame?t=0`);
  const next = (ok: boolean) => {
    window.clearTimeout(timer.current);
    if (paused) return;  // frozen: keep the picture that is showing
    timer.current = window.setTimeout(() => { n.current += 1; setSrc(`/api/cameras/${cameraId}/frame?t=${n.current}`); }, framePollDelay(ok, document.hidden));
  };
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const was = useRef(paused);
  useEffect(() => {
    if (paused) window.clearTimeout(timer.current);
    else if (was.current) next(true);  // resumed: the chain of requests was cut while paused, so start it again
    was.current = paused;
  }, [paused]);  // eslint-disable-line react-hooks/exhaustive-deps
  return <img src={src} alt={alt} onLoad={() => next(true)} onError={() => next(false)} />;
}
