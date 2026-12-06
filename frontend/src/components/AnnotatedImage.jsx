import * as React from 'react'
import { Switch } from './ui/switch'
import { cn } from '../lib/utils'

export const ANNOTATION_CLASSES = {
  embryo: {
    label: 'Embryo',
    color: '#F59E0B', // Amber
    textColor: '#111827',
  },
  air_cell: {
    label: 'Air Cell',
    color: '#38BDF8', // Sky
    textColor: '#0F172A',
  },
  blood_vessels: {
    label: 'Blood Vessels',
    color: '#FB7185', // Rose
    textColor: '#111827',
  },
  egg_outline: {
    label: 'Egg Outline',
    color: '#34D399', // Emerald
    textColor: '#064E3B',
  },
}

const DEFAULT_STYLE = {
  label: 'Region',
  color: '#A78BFA',
  textColor: '#111827',
}

function computeRenderedImageRect(containerWidth, containerHeight, naturalWidth, naturalHeight, objectFit) {
  if (!containerWidth || !containerHeight || !naturalWidth || !naturalHeight) {
    return null
  }
  if (objectFit === 'fill') {
    return { left: 0, top: 0, width: containerWidth, height: containerHeight }
  }
  const scale =
    objectFit === 'cover'
      ? Math.max(containerWidth / naturalWidth, containerHeight / naturalHeight)
      : Math.min(containerWidth / naturalWidth, containerHeight / naturalHeight)

  const width = naturalWidth * scale
  const height = naturalHeight * scale
  return {
    left: (containerWidth - width) / 2,
    top: (containerHeight - height) / 2,
    width,
    height,
  }
}

export default function AnnotatedImage({
  src,
  alt = 'Candled egg',
  detections = [],
  objectFit = 'contain',
  className,
  frameClassName,
  showControls = true,
  disclaimer = 'AI-assisted visual overlay',
}) {
  const containerRef = React.useRef(null)
  const imgRef = React.useRef(null)

  const validDetections = React.useMemo(
    () =>
      Array.isArray(detections)
        ? detections.filter(
            (d) =>
              d &&
              d.box &&
              typeof d.box.x === 'number' &&
              typeof d.box.y === 'number' &&
              typeof d.box.w === 'number' &&
              typeof d.box.h === 'number' &&
              d.box.w > 0 &&
              d.box.h > 0,
          )
        : [],
    [detections],
  )

  const hasDetections = validDetections.length > 0
  const [showAnnotations, setShowAnnotations] = React.useState(true)
  const [renderRect, setRenderRect] = React.useState(null)

  React.useEffect(() => {
    if (hasDetections) {
      setShowAnnotations(true)
    }
  }, [hasDetections])

  const updateRect = React.useCallback(() => {
    const container = containerRef.current
    const img = imgRef.current
    if (!container || !img) return
    const rect = computeRenderedImageRect(
      container.clientWidth,
      container.clientHeight,
      img.naturalWidth,
      img.naturalHeight,
      objectFit,
    )
    setRenderRect(rect)
  }, [objectFit])

  React.useEffect(() => {
    updateRect()
    const container = containerRef.current
    if (!container || typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', updateRect)
      return () => window.removeEventListener('resize', updateRect)
    }
    const observer = new ResizeObserver(() => {
      updateRect()
    })
    observer.observe(container)
    return () => observer.disconnect()
  }, [updateRect, src])

  const toggleId = React.useId()

  return (
    <div className={cn('space-y-2', className)}>
      <div
        ref={containerRef}
        className={cn(
          'relative aspect-video w-full overflow-hidden rounded-lg border border-border bg-black/90 flex items-center justify-center',
          frameClassName,
        )}
      >
        <img
          ref={imgRef}
          src={src}
          alt={alt}
          onLoad={updateRect}
          className={cn(
            'h-full w-full select-none',
            objectFit === 'cover' ? 'object-cover' : objectFit === 'fill' ? 'object-fill' : 'object-contain',
          )}
        />

        {hasDetections && showAnnotations && renderRect && renderRect.width > 0 && renderRect.height > 0 && (
          <svg
            aria-label="AI annotation bounding boxes"
            className="pointer-events-none absolute"
            style={{
              left: `${renderRect.left}px`,
              top: `${renderRect.top}px`,
              width: `${renderRect.width}px`,
              height: `${renderRect.height}px`,
            }}
            viewBox={`0 0 ${renderRect.width} ${renderRect.height}`}
          >
            {validDetections.map((det, idx) => {
              const meta = ANNOTATION_CLASSES[det.label] || DEFAULT_STYLE
              const bx = Math.max(0, Math.min(renderRect.width, det.box.x * renderRect.width))
              const by = Math.max(0, Math.min(renderRect.height, det.box.y * renderRect.height))
              const bw = Math.max(1, Math.min(renderRect.width - bx, det.box.w * renderRect.width))
              const bh = Math.max(1, Math.min(renderRect.height - by, det.box.h * renderRect.height))

              const confPct =
                typeof det.confidence === 'number' ? ` ${Math.round(det.confidence * 100)}%` : ''
              const tagText = `${meta.label}${confPct}`
              const tagHeight = 18
              const tagWidth = Math.min(
                Math.max(44, renderRect.width - 4),
                Math.round(tagText.length * 6.4 + 12),
              )

              // Place label tag above box when space permits; otherwise clamp inside image bounds.
              const rawTagY = by - tagHeight - 2 >= 2 ? by - tagHeight - 2 : by + 2
              const tagY = Math.max(2, Math.min(rawTagY, Math.max(2, renderRect.height - tagHeight - 2)))
              const tagX = Math.max(2, Math.min(bx, Math.max(2, renderRect.width - tagWidth - 2)))

              return (
                <g key={`${det.label}-${idx}`}>
                  <rect
                    x={bx}
                    y={by}
                    width={bw}
                    height={bh}
                    rx={3}
                    fill="none"
                    stroke={meta.color}
                    strokeWidth={2}
                  />
                  <rect
                    x={tagX}
                    y={tagY}
                    width={tagWidth}
                    height={tagHeight}
                    rx={3}
                    fill={meta.color}
                    fillOpacity={0.94}
                  />
                  <text
                    x={tagX + 5}
                    y={tagY + 12.5}
                    fill={meta.textColor}
                    fontSize={10.5}
                    fontWeight={700}
                    fontFamily="ui-sans-serif, system-ui, sans-serif"
                  >
                    {tagText}
                  </text>
                </g>
              )
            })}
          </svg>
        )}
      </div>

      {showControls && hasDetections && (
        <div className="rounded-lg border border-border bg-muted/20 px-3 py-2 space-y-1.5 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <label htmlFor={toggleId} className="inline-flex items-center gap-2 cursor-pointer select-none">
              <Switch
                id={toggleId}
                size="sm"
                checked={showAnnotations}
                onCheckedChange={setShowAnnotations}
              />
              <span className="font-medium text-foreground">Show annotations</span>
            </label>
            {disclaimer && (
              <span className="text-[11px] text-muted-foreground">{disclaimer}</span>
            )}
          </div>

          {showAnnotations && (
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pt-1 border-t border-border/60 text-[11px] text-muted-foreground">
              {Object.entries(ANNOTATION_CLASSES).map(([key, meta]) => (
                <span key={key} className="inline-flex items-center gap-1.5">
                  <span
                    className="size-2 rounded-full shrink-0"
                    style={{ backgroundColor: meta.color }}
                  />
                  <span>{meta.label}</span>
                </span>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
