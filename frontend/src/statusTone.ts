export function statusTone(value?: string | null): 'muted' | 'negative' | 'positive' | 'warning' {
  if (!value) return 'muted';
  const status = value.toUpperCase();
  if (/UNVERIFIED|NOT[_ ]|NO[_ ]VERIFIED|REJECT|BLOCK|ERROR|FAIL|UNAVAILABLE|STALE|CANCELLED|CLOSED|DISCONNECTED|HALT|RISK[_ -]?OFF|PAUSED/.test(status)) return 'negative';
  if (/SELECT|FILLED|BALANCED|RUNNING|OPEN|TRIGGERED|VERIFIED|PASS|CONNECTED/.test(status)) return 'positive';
  return 'warning';
}
