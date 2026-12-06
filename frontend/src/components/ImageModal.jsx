import * as React from 'react'
import { Sparkles } from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from './ui/dialog'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import AnnotatedImage from './AnnotatedImage'
import { api } from '../lib/api'
import { extractFactors, formatFactorLabel } from '../lib/factors'

export default function ImageModal({ item, onClose, annotationEnabled = false, onItemUpdated }) {
  const [detections, setDetections] = React.useState([])
  const [annotating, setAnnotating] = React.useState(false)
  const [annotationUnavailable, setAnnotationUnavailable] = React.useState(false)

  React.useEffect(() => {
    const initial = Array.isArray(item?.detections) ? item.detections : []
    setDetections(initial)
    setAnnotating(false)
    setAnnotationUnavailable(false)
  }, [item?.id, item?.detections])

  if (!item) return null

  const factors = extractFactors(item)
  const metrics = factors.image_metrics || {}
  const hasMetrics =
    typeof metrics.mean_luminance === 'number' ||
    typeof metrics.contrast_std === 'number' ||
    typeof metrics.clipped_pct === 'number'
  const preprocessingApplied = Array.isArray(metrics.preprocessing_applied)
    ? metrics.preprocessing_applied
    : []

  async function handleAnnotateScan() {
    if (!item?.id || annotating) return
    setAnnotating(true)
    setAnnotationUnavailable(false)
    try {
      const res = await api.annotate(item.id)
      if (res?.warning) {
        console.warn('Annotation status:', res.warning)
      }
      const boxes = Array.isArray(res?.detections) ? res.detections : []
      setDetections(boxes)
      if (boxes.length > 0) {
        onItemUpdated?.({ ...item, detections: boxes })
      } else {
        setAnnotationUnavailable(true)
      }
    } catch (err) {
      console.warn('Annotation request failed:', err?.message || err)
      setAnnotationUnavailable(true)
    } finally {
      setAnnotating(false)
    }
  }

  return (
    <Dialog open={Boolean(item)} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="w-[calc(100%-1.5rem)] max-w-xl p-4 sm:p-6 max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <div className="flex items-center gap-2 pr-8 sm:pr-0">
            <DialogTitle className="truncate">Scan #{item.id}</DialogTitle>
            <Badge variant="secondary" className="font-mono text-xs shrink-0">
              {item.predicted_day || 'Uncertain'}
            </Badge>
          </div>
          <DialogDescription className="text-xs sm:text-sm text-left">
            {item.date} at {item.time} &middot; Stage: {item.stage || item.development_stage || 'Not specified'}
          </DialogDescription>
        </DialogHeader>

        {annotationEnabled ? (
          <div className="space-y-2">
            <AnnotatedImage
              src={item.image_url}
              alt={`Egg ${item.id}`}
              detections={detections}
              disclaimer="AI-assisted visual overlay"
            />
            {detections.length === 0 && (
              <div className="flex flex-wrap items-center justify-between gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  onClick={handleAnnotateScan}
                  disabled={annotating}
                  className="gap-1.5"
                >
                  <Sparkles className="size-3" />
                  {annotating ? 'Annotating…' : 'Annotate this scan'}
                </Button>
                {annotationUnavailable && (
                  <span className="text-[11px] text-muted-foreground">Annotation unavailable</span>
                )}
              </div>
            )}
          </div>
        ) : (
          <div className="relative aspect-video w-full overflow-hidden rounded-lg border border-border bg-black/90 flex items-center justify-center">
            <img
              src={item.image_url}
              alt={`Egg ${item.id}`}
              className="h-full w-full object-contain"
            />
          </div>
        )}

        {/* Candling Factors & Image Metrics */}
        <div className="rounded-lg border border-border bg-muted/20 p-3 space-y-2.5 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-foreground">Candling Factors</span>
            <div className="flex flex-wrap gap-1.5">
              <Badge variant="outline" className="text-[11px] font-normal">
                Light:{' '}
                {factors.light_condition
                  ? formatFactorLabel(factors.light_condition)
                  : 'Not specified'}
                {typeof factors.light_intensity_score === 'number'
                  ? ` (${Math.round(factors.light_intensity_score)}%)`
                  : ''}
              </Badge>
              <Badge variant="secondary" className="text-[11px] font-normal">
                Shell: {formatFactorLabel(factors.shell_color)}
              </Badge>
              <Badge variant="secondary" className="text-[11px] font-normal">
                Thickness: {formatFactorLabel(factors.shell_thickness)}
              </Badge>
            </div>
          </div>

          {hasMetrics && (
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 pt-2 border-t border-border/60 text-[11px]">
              <div>
                <span className="text-muted-foreground block">Luminance (L)</span>
                <span className="font-mono font-medium text-foreground">
                  {typeof metrics.mean_luminance === 'number'
                    ? metrics.mean_luminance.toFixed(1)
                    : '—'}
                </span>
              </div>
              <div>
                <span className="text-muted-foreground block">Contrast (σ)</span>
                <span className="font-mono font-medium text-foreground">
                  {typeof metrics.contrast_std === 'number'
                    ? metrics.contrast_std.toFixed(1)
                    : '—'}
                </span>
              </div>
              <div>
                <span className="text-muted-foreground block">Clipped</span>
                <span className="font-mono font-medium text-foreground">
                  {typeof metrics.clipped_pct === 'number'
                    ? `${metrics.clipped_pct.toFixed(1)}%`
                    : '—'}
                </span>
              </div>
              <div>
                <span className="text-muted-foreground block">Preprocessing</span>
                <span className="font-mono font-medium text-foreground">
                  {preprocessingApplied.length ? preprocessingApplied.join(', ') : 'None (raw)'}
                </span>
              </div>
            </div>
          )}

          {item.warning && (
            <p className="text-[11px] text-amber-700 dark:text-amber-300 pt-2 border-t border-border/60 leading-relaxed">
              {item.warning}
            </p>
          )}
        </div>

        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-1.5 text-xs text-muted-foreground pt-2 border-t border-border/50">
          <span>
            Confidence:{' '}
            <strong className="text-foreground font-mono">
              {typeof item.confidence === 'number'
                ? `${item.confidence.toFixed(2)}%`
                : '—'}
            </strong>
          </span>
          <span className="font-mono">
            Status: {item.is_archived ? 'Archived' : 'Active'}
          </span>
        </div>
      </DialogContent>
    </Dialog>
  )
}
