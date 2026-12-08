/** The frame's time zone, as GET/PUT /api/system/timezone return it. */
export interface TimeZoneStatus {
  timezone: string
  timezones: string[]
}

/** The time zone of the device showing this page (an IANA name), or ''. */
export function deviceTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone ?? ''
  } catch {
    return ''
  }
}

/**
 * The device's zone when the frame can be set to it and is not already, so
 * the Settings page can offer a one-tap "use this phone's time zone".
 */
export function suggestedTimeZone(
  status: TimeZoneStatus | null,
  device: string = deviceTimeZone()
): string {
  if (!status || !device || device === status.timezone) return ''
  return status.timezones.includes(device) ? device : ''
}

/** "America/Argentina/Buenos_Aires" -> "America / Argentina / Buenos Aires". */
export function timeZoneLabel(zone: string): string {
  return zone.split('/').join(' / ').replace(/_/g, ' ')
}
