import { useEffect, useRef } from "react";

/**
 * A polling interval that does NOT fire while the browser tab is hidden.
 *
 * Background widget polls (status chips, vitals, git/status, workers, …)
 * are pure network load when nobody is looking at the tab: the browser
 * throttles timers anyway, so a hidden-tab poll neither updates visible UI
 * nor is free. Gating the interval on Page Visibility both suppresses the
 * requests in background and, on returning to the tab, refreshes once
 * immediately so the data is current within one tick.
 *
 * `callback` is read through a ref so callers can inline a fresh closure
 * without re-arming the timer every render.
 */
export function usePollingInterval(callback: () => void, delayMs: number | null) {
  const cbRef = useRef(callback);
  cbRef.current = callback;

  useEffect(() => {
    if (delayMs === null) return;
    const isDocumentVisible = () =>
      typeof document === "undefined" || document.visibilityState !== "hidden";

    const tick = () => cbRef.current();
    if (isDocumentVisible()) tick();

    const id = window.setInterval(() => {
      if (isDocumentVisible()) tick();
    }, delayMs);

    const onVisibilityChange = () => {
      // A hidden→visible transition is the one moment a fresh poll is both
      // cheap and wanted: nothing has been polling in the background, so
      // refresh immediately instead of waiting out the interval.
      if (document.visibilityState === "visible") tick();
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [delayMs]);
}
