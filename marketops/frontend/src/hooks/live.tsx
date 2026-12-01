/** One WebSocket for the whole app. Pages subscribe to event types and refetch when something relevant happens. */
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import type { LiveEvent } from "../types";
import { currentUser } from "../services/api";

type Listener = (e: LiveEvent) => void;
interface Live { connected: boolean; recent: LiveEvent[]; subscribe: (fn: Listener) => () => void }

const LiveContext = createContext<Live>({ connected: false, recent: [], subscribe: () => () => {} });

export function LiveProvider({ children }: { children: ReactNode }) {
  const [connected, setConnected] = useState(false);
  const [recent, setRecent] = useState<LiveEvent[]>([]);
  const listeners = useRef(new Set<Listener>());

  useEffect(() => {
    let ws: WebSocket | null = null;
    let closed = false;
    let retry: ReturnType<typeof setTimeout>;
    let ping: ReturnType<typeof setInterval>;
    const connect = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/ws`);
      ws.onopen = () => { setConnected(true); ping = setInterval(() => ws?.readyState === 1 && ws.send("ping"), 20000); };
      ws.onclose = () => { setConnected(false); clearInterval(ping); if (!closed) retry = setTimeout(connect, 2000); };
      ws.onmessage = (m) => {
        const msg = JSON.parse(m.data);
        if (msg.type !== "event") return;
        const e = msg.event as LiveEvent;
        listeners.current.forEach((fn) => fn(e));
        if (e.event_type !== "MarketTick") setRecent((r) => [e, ...r].slice(0, 200));
      };
    };
    connect();
    return () => { closed = true; clearTimeout(retry); clearInterval(ping); ws?.close(); };
  }, []);

  const subscribe = useCallback((fn: Listener) => {
    listeners.current.add(fn);
    return () => { listeners.current.delete(fn); };
  }, []);

  return <LiveContext.Provider value={{ connected, recent, subscribe }}>{children}</LiveContext.Provider>;
}

export const useLive = () => useContext(LiveContext);

/**
 * Fetch `path`, then refetch every `intervalMs` and (throttled to once per second) whenever an event of one of
 * `onEvents` arrives. `onEvents = "*"` reacts to every event except market ticks.
 */
export function useResource<T>(path: string | null, { intervalMs = 5000, onEvents = [] as string[] | "*" } = {}) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const { subscribe } = useLive();
  const pending = useRef(false);
  const last = useRef(0);

  const load = useCallback(async () => {
    if (!path) return;
    try {
      const res = await fetch(path, { headers: { "X-User": currentUser() } });
      if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
      setData(await res.json());
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, [path]);

  useEffect(() => {
    load();
    const t = setInterval(load, intervalMs);
    return () => clearInterval(t);
  }, [load, intervalMs]);

  const key = Array.isArray(onEvents) ? onEvents.join(",") : onEvents;
  useEffect(() => {
    if (!key) return;
    const types = key === "*" ? null : new Set(key.split(","));
    return subscribe((e) => {
      if (types ? !types.has(e.event_type) : e.event_type === "MarketTick") return;
      if (pending.current) return;
      const wait = Math.max(0, 1000 - (Date.now() - last.current));
      pending.current = true;
      setTimeout(() => { pending.current = false; last.current = Date.now(); load(); }, wait);
    });
  }, [key, subscribe, load]);

  return { data, error, reload: load };
}
