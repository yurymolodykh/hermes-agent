import type { DesktopAgentRoster } from '@/global'
import type { ProfileInfo } from '@/types/hermes'

/** The roster has reported the launch target down: the window has fallen back
 *  to the source already in front. Connect-on-demand SSH counts as reachable. */
export function launchTargetUnreachable(roster: DesktopAgentRoster | null, connectionId: string): boolean {
  return roster?.sources.some(source => source.connectionId === connectionId && !source.reachable) === true
}

/**
 * The profiles a gateway serves, from its `/api/status`: `/api/profiles` lists
 * every INSTALLED profile, parked and standalone ones included, while a
 * gateway-hosted listener refuses those with `profile_mismatch`.
 * `gateway_shared_with` is the multiplexer's served set, its launch profile
 * included. [] (a single-profile gateway, serving only the profile it was
 * launched as) and null (no gateway running, an older backend, a failed or
 * signed-out read) are unknown, and every installed profile counts as served. Electron main's
 * remote primary restore (servedProfileSet) applies the same rule.
 */
export function servedProfileSet(status: unknown): null | Set<string> {
  const shared = (status as { gateway_shared_with?: unknown } | null)?.gateway_shared_with

  if (!Array.isArray(shared)) {
    return null
  }

  const names = shared.filter((name): name is string => typeof name === 'string' && Boolean(name.trim()))

  // [] is a single-profile gateway serving only the profile it was launched as,
  // which the list does not name: unknown here, not `default`.
  return names.length ? new Set(names) : null
}

// The profile this client lands on when it has no explicit startup route and no
// last-used profile of its own on that source: the caller's own orchestrator root
// (the first of /api/profiles' `personal_profiles`, which the gateway reports in
// registry order). Without it a person's Desktop boots on `default` — the launch
// home — and every new chat is written there, so the same conversations are missing
// from the profile their phone (or any other surface) opens. Undefined keeps the
// pre-self-hosted behaviour (`default`), which is what an owner-less, ACL-off host
// and an older backend report.
export function personalStartupProfile(
  profiles: Pick<ProfileInfo, 'name' | 'personal_profiles'>[],
  served: null | ReadonlySet<string> = null
): string | undefined {
  const named = profiles.map(profile => profile.personal_profiles?.[0]).find(name => Boolean(name))

  if (!named) {
    return undefined
  }

  const servable = named as string

  if (served !== null && !served.has(servable)) {
    return undefined
  }

  return profiles.some(profile => profile.name === servable) ? servable : undefined
}

/** A profile remembered globally is not necessarily on the selected gateway,
 *  nor served there. Null keeps `active`. */
export function startupProfileForConnection(
  active: string,
  remembered: string | undefined,
  profiles: Pick<ProfileInfo, 'name' | 'personal_profiles'>[],
  served: null | ReadonlySet<string> = null
): string | null {
  const names = profiles.map(profile => profile.name).filter(name => served === null || served.has(name))
  const servable = new Set(names)
  // The caller's own root, when the roster names one. `default` is the launch home, not a person's
  // workspace: a person whose active profile is `default` (the value every pre-fix boot recorded)
  // or who has no usable memory lands on their own root instead.
  const personal = personalStartupProfile(profiles, served)

  if (servable.has(active) && (!personal || active !== 'default')) {
    return null
  }

  if (remembered && servable.has(remembered) && (!personal || remembered !== 'default')) {
    return remembered
  }

  // A per-machine memory that is no longer served must not drop a person on
  // `default`: their own root is where their conversations live.
  if (personal) {
    return personal
  }

  if (servable.has('default')) {
    return 'default'
  }

  return names[0] ?? null
}
