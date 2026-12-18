import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { StatusResponse } from "@/lib/api";
import { usePollingInterval } from "@/hooks/usePollingInterval";

const POLL_MS = 15_000;

/**
 * Light-weight status poll for the app shell (sidebar). The Status page uses
 * its own faster interval; we keep this slower to avoid duplicate load.
 *
 * Polling is gated on Page Visibility: a hidden tab must not keep asking for
 * `/api/status` (it updates nothing visible), and returning to the tab
 * refreshes within one tick. Historical bug: this fired every 10s even in a
 * background tab, one of the top sources of the measured dashboard requests.
 */
export function useSidebarStatus() {
  const [status, setStatus] = useState<StatusResponse | null>(null);

  useEffect(() => {
    const load = () => {
      api
        .getStatus()
        .then(setStatus)
        .catch(() => {});
    };
    load();
  }, []);

  usePollingInterval(() => {
    api
      .getStatus()
      .then(setStatus)
      .catch(() => {});
  }, POLL_MS);

  return status;
}
