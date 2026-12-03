export const SHELL_COLOR_OPTIONS = [
  { value: 'unknown', label: 'Not specified' },
  { value: 'white', label: 'White' },
  { value: 'brown', label: 'Brown' },
  { value: 'dark_brown', label: 'Dark Brown' },
]

export const SHELL_THICKNESS_OPTIONS = [
  { value: 'unknown', label: 'Not specified' },
  { value: 'thin', label: 'Thin' },
  { value: 'normal', label: 'Normal' },
  { value: 'thick', label: 'Thick' },
]

export const LIGHT_INPUT_OPTIONS = [
  { value: 'auto', label: 'Auto' },
  { value: 'low', label: 'Dim' },
  { value: 'normal', label: 'Standard' },
  { value: 'high', label: 'High-power' },
]

const LABEL_MAP = {
  white: 'White',
  brown: 'Brown',
  dark_brown: 'Dark Brown',
  thin: 'Thin',
  normal: 'Normal',
  thick: 'Thick',
  low: 'Low',
  optimal: 'Optimal',
  overexposed: 'Overexposed',
  auto: 'Auto',
  high: 'High-power',
  unknown: 'Not specified',
}

export function formatFactorLabel(value, fallback = 'Not specified') {
  if (!value || value === 'unknown') return fallback
  const key = String(value).trim().toLowerCase()
  return LABEL_MAP[key] || String(value)
}

export function extractFactors(record) {
  if (!record) {
    return {
      light_condition: null,
      light_intensity_score: null,
      shell_color: 'unknown',
      shell_thickness: 'unknown',
      image_metrics: {},
    }
  }
  const nested = record.factors && typeof record.factors === 'object' ? record.factors : {}
  const metrics =
    nested.image_metrics && typeof nested.image_metrics === 'object'
      ? nested.image_metrics
      : record.image_metrics && typeof record.image_metrics === 'object'
        ? record.image_metrics
        : {}

  return {
    light_condition: nested.light_condition ?? record.light_condition ?? null,
    light_intensity_score: nested.light_intensity_score ?? record.light_intensity_score ?? null,
    shell_color: nested.shell_color || record.shell_color || 'unknown',
    shell_thickness: nested.shell_thickness || record.shell_thickness || 'unknown',
    image_metrics: metrics,
  }
}

export function formatLightBadgeText(factors) {
  if (!factors?.light_condition) return null
  const label = formatFactorLabel(factors.light_condition, '')
  const lum = factors.image_metrics?.mean_luminance
  if (typeof lum === 'number') {
    return `Light: ${label} (L=${Math.round(lum)})`
  }
  return `Light: ${label}`
}
