// Display language. Somali is the default (as configured by the server); English is the fallback for accessibility.
import { useSyncExternalStore } from "react";

export type Lang = "so" | "en";
const KEY = "cctv-lang";
let lang: Lang = "so";
const subs = new Set<() => void>();

export function initLang(serverDefault: string): void {
  let saved: string | null = null;
  try { saved = window.localStorage.getItem(KEY); } catch { /* storage may be blocked */ }
  lang = saved === "en" || saved === "so" ? saved : serverDefault === "en" ? "en" : "so";
  subs.forEach((f) => f());
}
export const getLang = (): Lang => lang;
export function setLang(l: Lang): void {
  lang = l;
  try { window.localStorage.setItem(KEY, l); } catch { /* ignore */ }
  subs.forEach((f) => f());
}
export function useLang(): Lang {
  return useSyncExternalStore((cb) => { subs.add(cb); return () => subs.delete(cb); }, () => lang);
}
