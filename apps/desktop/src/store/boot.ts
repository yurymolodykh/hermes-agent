import { atom, computed } from 'nanostores'

import type { DesktopBootProgress, UpdateHoldWire } from '@/global'
import { translateNow } from '@/i18n'
import { WEBAPP_LAUNCH_REQUIRED } from '@/lib/browser-launch-session'

/**
 * A live look at the backend while the boot screen is up.
 *
 * The Electron boot channel reports the steps the MAIN process knows about; it says nothing when
 * the renderer's own requests meet a gateway that is still starting (`503 gateway_not_ready`).
 * Without this the `Preparing` screen had no signal to show, so a cold boot looked like an
 * infinite spinner. Filled from `/api/health` polling, never from a guess.
 */
export interface BackendProbe {
  /** `ok` — /api/health answered 200; `stale` — it answered "still starting" or failed; `unknown` — not asked yet. */
  status: 'ok' | 'stale' | 'unknown'
  /** Seconds since the first unsuccessful attempt, 0 when healthy or never tried. */
  seconds: number
  /** The gateway's own phase (`gateway_not_ready`'s `state`), or `''`. */
  state: string
  /** When the last probe finished (ms epoch), 0 when never. */
  at: number
  /** True when the backend is up but rate-limited this client (429) — "занят" vs "недоступен". */
  busy: boolean
  /** True once MAX_PROBE_ATTEMPTS consecutive probes failed — the owner is alerted and the client stops pacing itself. */
  exhausted: boolean
}

export interface DesktopBootState extends DesktopBootProgress {
  backendProbe?: BackendProbe
  visible: boolean
}

const INITIAL_BOOT_STATE: DesktopBootState = {
  error: null,
  fakeMode: false,
  message: translateNow('boot.steps.startingHermesDesktop'),
  phase: 'renderer.init',
  progress: 2,
  running: true,
  timestamp: Date.now(),
  visible: true
}

export const $desktopBoot = atom<DesktopBootState>(INITIAL_BOOT_STATE)

/** A Webapp tab whose sign-in ended: the sign-in view covers it until it signs in again. */
export const $webappSignedOut = computed($desktopBoot, boot => Boolean(boot.error?.includes(WEBAPP_LAUNCH_REQUIRED)))

function clampProgress(value: number) {
  if (!Number.isFinite(value)) {
    return 0
  }

  return Math.max(0, Math.min(100, Math.round(value)))
}

export function applyDesktopBootProgress(progress: DesktopBootProgress) {
  const current = $desktopBoot.get()
  const nextProgress = clampProgress(progress.progress)
  const mergedProgress = progress.running ? Math.max(current.progress, nextProgress) : nextProgress

  // Don't let a late progress event (error: null) clobber a previously-set
  // boot failure — failDesktopBoot is terminal for this boot cycle.
  const error = progress.error ?? (current.running ? null : current.error)

  $desktopBoot.set({
    ...current,
    ...progress,
    error,
    progress: mergedProgress,
    visible: progress.running || mergedProgress < 100 || Boolean(error)
  })
}

/**
 * Record one backend probe. `since` is the moment of the FIRST unsuccessful attempt, so the
 * seconds shown count the whole wait rather than the last poll.
 */
export function setBackendProbe(
  probe: Omit<BackendProbe, 'seconds'> & { seconds?: number },
  since?: number
) {
  const current = $desktopBoot.get()
  const seconds = since ? Math.max(0, Math.round((Date.now() - since) / 1000)) : (probe.seconds ?? 0)
  $desktopBoot.set({ ...current, backendProbe: { ...probe, seconds } })
}

/** A window that never touched the boot screen still gets a probe for the overlay. */
export function backendProbeOf(boot: DesktopBootState): BackendProbe {
  return boot.backendProbe ?? { at: 0, busy: false, exhausted: false, seconds: 0, state: '', status: 'unknown' }
}

/** The blocked-update screen's hold alone, outside the boot steps (R8 M6). */
export function applyDesktopUpdateHold(hold: UpdateHoldWire | null) {
  $desktopBoot.set({ ...$desktopBoot.get(), updateHold: hold })
}

export function setDesktopBootStep(step: {
  phase: string
  message: string
  progress: number
  running?: boolean
  fakeMode?: boolean
  error?: string | null
}) {
  const current = $desktopBoot.get()
  applyDesktopBootProgress({
    error: step.error ?? null,
    fakeMode: step.fakeMode ?? current.fakeMode,
    message: step.message,
    phase: step.phase,
    progress: step.progress,
    running: step.running ?? true,
    timestamp: Date.now()
  })
}

/**
 * Re-arm the boot overlay for an automatic bounded retry of a failed REMOTE
 * boot (#82679). Unlike setDesktopBootStep — whose null `error` intentionally
 * cannot clear a latched failure — this explicitly lifts the error so the
 * overlay shows the retry status instead of the terminal failure surface
 * while the retry is in flight. failDesktopBoot() re-latches when the
 * bounded retries are exhausted.
 */
export function resumeDesktopBootForRetry(message: string) {
  const current = $desktopBoot.get()
  $desktopBoot.set({
    ...current,
    error: null,
    message,
    phase: 'renderer.boot.retry',
    running: true,
    timestamp: Date.now(),
    visible: true
  })
}

export function completeDesktopBoot(message = translateNow('boot.ready')) {
  const current = $desktopBoot.get()
  $desktopBoot.set({
    ...current,
    error: null,
    message,
    phase: 'renderer.ready',
    progress: 100,
    running: false,
    timestamp: Date.now(),
    visible: false
  })
}

export function failDesktopBoot(message: string) {
  const current = $desktopBoot.get()
  $desktopBoot.set({
    ...current,
    error: message,
    message: translateNow('boot.desktopBootFailedWithMessage', message),
    phase: 'renderer.error',
    progress: clampProgress(current.progress),
    running: false,
    timestamp: Date.now(),
    visible: true
  })
}
