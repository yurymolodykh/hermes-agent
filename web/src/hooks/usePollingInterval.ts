import { useEffect, useRef } from "react";

/**
 * A polling interval that does NOT fire while the browser tab is hidden OR the
 * window is out of focus.
 *
 * Background widget polls (status chips, vitals, git/status, workers, …)
 * are pure network load when nobody is looking at the tab: while the tab is
 * hidden, or the window is unfocused (another app/frame in front), a poll
 * neither updates visible UI nor is free — the browser throttles timers
 * anyway. Gating the interval on Page Visibility + window focus both
 * suppresses the requests in the background and, on returning to the tab,
 * refreshes once immediately so the data is current within one tick.
 *
 * `callback` is read through a ref so callers can inline a fresh closure
 * without re-arming the timer every render.
 */
export function usePollingInterval(callback: () => void, delayMs: number | null) {
  const cbRef = useRef(callback);
  cbRef.current = callback;

  useEffect(() => {
    if (delayMs === null) return;
    const isActivelyViewed = () =>
      typeof document === "undefined" ||
      (document.visibilityState === "visible" && document.hasFocus());

    const tick = () => cbRef.current();
    if (isActivelyViewed()) tick();

    const id = window.setInterval(() => {
      if (isActivelyViewed()) tick();
    }, delayMs);

    const onReturn = () => {
      // A hidden/unfocused→visible+focused transition is the one moment a
      // fresh poll is both cheap and wanted: nothing has been polling in the
      // background, so refresh immediately instead of waiting out the
      // interval.
      if (isActivelyViewed()) tick();
    };
    document.addEventListener("visibilitychange", onReturn);
    window.addEventListener("focus", onReturn);
    return () => {
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", onReturn);
      window.removeEventListener("focus", onReturn);
    };
  }, [delayMs]);
}
