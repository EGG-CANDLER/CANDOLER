import * as React from 'react'
import { Link } from 'react-router-dom'
import {
  AlertCircle,
  ArrowUpRight,
  Camera,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  FileText,
  HelpCircle,
  Lightbulb,
  RefreshCw,
  SlidersHorizontal,
  Sparkles,
  Upload,
  VideoOff,
} from 'lucide-react'
import gsap from 'gsap'
import { useGSAP } from '@gsap/react'

import { api } from '../lib/api'
import AnnotatedImage from '../components/AnnotatedImage'
import {
  LIGHT_INPUT_OPTIONS,
  SHELL_COLOR_OPTIONS,
  SHELL_THICKNESS_OPTIONS,
  extractFactors,
  formatFactorLabel,
  formatLightBadgeText,
} from '../lib/factors'
import { Alert, AlertDescription, AlertTitle } from '../components/ui/alert'
import { Badge } from '../components/ui/badge'
import { Button } from '../components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from '../components/ui/Card'
import { AreaChart, BarPillChart, DonutChart } from '../components/ui/charts'
import { CountUp } from '../components/ui/CountUp'
import heroEggBanner from '../images/replicate-prediction-26ddlflbm57oka6562tqpt23fu.png'
import poultryFarmThumb from '../images/chickens-the-new-egg-farmer-what-to-expect-fom-your-fresh-chicken-eggs.jpg'

const IDEAL = { width: { ideal: 1280 }, height: { ideal: 720 } }

export default function Dashboard() {
  const dashboardRef = React.useRef(null)
  const videoRef = React.useRef(null)
  const streamRef = React.useRef(null)
  const scanBeamRef = React.useRef(null)

  const [stream, setStream] = React.useState(null)
  const [cameras, setCameras] = React.useState([])
  const [deviceId, setDeviceId] = React.useState('')
  const [facingMode, setFacingMode] = React.useState('environment')
  const [cameraStatus, setCameraStatus] = React.useState('Camera off')
  const [cameraError, setCameraError] = React.useState('')

  const [modelStatus, setModelStatus] = React.useState(null)

  const [preview, setPreview] = React.useState('')
  const [result, setResult] = React.useState(null)
  const [analyzing, setAnalyzing] = React.useState(false)
  const [error, setError] = React.useState('')
  const [annotating, setAnnotating] = React.useState(false)
  const [detections, setDetections] = React.useState(null)
  const [annotationUnavailable, setAnnotationUnavailable] = React.useState(false)
  const annotateReqRef = React.useRef(0)

  const [conditionsOpen, setConditionsOpen] = React.useState(false)
  const [candlingConditions, setCandlingConditions] = React.useState(() => {
    const defaults = {
      shell_color: 'unknown',
      shell_thickness: 'unknown',
      light_condition: 'auto',
    }
    try {
      const saved = localStorage.getItem('candoler_candling_conditions')
      if (saved) {
        const parsed = JSON.parse(saved)
        if (parsed && typeof parsed === 'object') {
          return {
            shell_color: parsed.shell_color || 'unknown',
            shell_thickness: parsed.shell_thickness || 'unknown',
            light_condition: parsed.light_condition || 'auto',
          }
        }
      }
    } catch {}
    return defaults
  })

  function updateCondition(field, value) {
    setCandlingConditions((prev) => {
      const next = { ...prev, [field]: value }
      try {
        localStorage.setItem('candoler_candling_conditions', JSON.stringify(next))
      } catch {}
      return next
    })
  }

  // Staggered entrance animation for cards
  useGSAP(
    () => {
      if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
      gsap.from('.gsap-card', {
        opacity: 0,
        y: 14,
        duration: 0.4,
        stagger: 0.06,
        ease: 'power2.out',
      })
    },
    { scope: dashboardRef },
  )

  // Candling scanning beam animation when streaming or analyzing
  useGSAP(
    () => {
      if (!scanBeamRef.current) return
      if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return

      if (analyzing || stream) {
        gsap.fromTo(
          scanBeamRef.current,
          { top: '0%', opacity: 0.8 },
          {
            top: '100%',
            opacity: 0.2,
            duration: analyzing ? 1.2 : 2.5,
            repeat: -1,
            yoyo: true,
            ease: 'sine.inOut',
          },
        )
      } else {
        gsap.killTweensOf(scanBeamRef.current)
      }
    },
    { dependencies: [analyzing, stream] },
  )

  // Model readiness banner
  React.useEffect(() => {
    let isMounted = true
    api
      .status()
      .then((res) => {
        if (isMounted) setModelStatus(res)
      })
      .catch(() => {
        if (isMounted) setModelStatus({ model_ready: false })
      })

    return () => {
      isMounted = false
    }
  }, [])

  // Camera enumerate
  React.useEffect(() => {
    async function getCameras() {
      if (!navigator.mediaDevices?.enumerateDevices) return
      try {
        const devices = await navigator.mediaDevices.enumerateDevices()
        const videoInputs = devices.filter((d) => d.kind === 'videoinput')
        setCameras(videoInputs)
        if (videoInputs.length && !deviceId) {
          setDeviceId(videoInputs[0].deviceId)
        }
      } catch (err) {
        console.warn('Cannot enumerate devices:', err)
      }
    }
    getCameras()
  }, [deviceId])

  function stopCamera() {
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((track) => track.stop())
      streamRef.current = null
    }
    if (videoRef.current) {
      videoRef.current.srcObject = null
    }
    setStream(null)
    setCameraStatus('Camera off')
  }

  async function startCamera(constraints) {
    stopCamera()
    setCameraError('')
    setCameraStatus('Starting…')
    try {
      const media = await navigator.mediaDevices.getUserMedia(constraints)
      streamRef.current = media
      setStream(media)
      if (videoRef.current) {
        videoRef.current.srcObject = media
      }
      setCameraStatus('Live')
    } catch (err) {
      setCameraError(err.message || 'Cannot access camera.')
      setCameraStatus('Unavailable')
    }
  }

  function handleStart() {
    const constraints = {
      video: deviceId
        ? { deviceId: { exact: deviceId }, ...IDEAL }
        : { facingMode, ...IDEAL },
    }
    startCamera(constraints)
  }

  function handleSwitch() {
    const next = facingMode === 'environment' ? 'user' : 'environment'
    setFacingMode(next)
    startCamera({ video: { facingMode: next, ...IDEAL } })
  }

  function handleSelectCamera(e) {
    const id = e.target.value
    setDeviceId(id)
    if (stream) {
      startCamera({ video: { deviceId: { exact: id }, ...IDEAL } })
    }
  }

  const annotationEnabled = Boolean(modelStatus?.annotation_enabled)

  async function analyze(dataUrl) {
    if (!dataUrl) return
    setPreview(dataUrl)
    setResult(null)
    setError('')
    setDetections(null)
    setAnnotating(false)
    setAnnotationUnavailable(false)
    annotateReqRef.current += 1
    setAnalyzing(true)
    try {
      const res = await api.analyze(dataUrl, {
        shell_color: candlingConditions.shell_color,
        shell_thickness: candlingConditions.shell_thickness,
        light_condition: candlingConditions.light_condition,
      })
      setResult(res)

      if (annotationEnabled && res?.id) {
        const reqId = annotateReqRef.current
        setAnnotating(true)
        api
          .annotate(res.id)
          .then((ann) => {
            if (annotateReqRef.current !== reqId) return
            if (ann?.warning) {
              console.warn('Annotation status:', ann.warning)
            }
            const boxes = Array.isArray(ann?.detections) ? ann.detections : []
            setDetections(boxes)
            if (!boxes.length) {
              setAnnotationUnavailable(true)
            }
          })
          .catch((annErr) => {
            if (annotateReqRef.current !== reqId) return
            console.warn('Annotation request failed:', annErr?.message || annErr)
            setDetections([])
            setAnnotationUnavailable(true)
          })
          .finally(() => {
            if (annotateReqRef.current === reqId) {
              setAnnotating(false)
            }
          })
      }
    } catch (err) {
      const msg = (err && err.message) || 'Analysis failed.'
      setError(`Analysis failed: ${msg}. Try again.`)
    } finally {
      setAnalyzing(false)
    }
  }

  function handleCapture() {
    try {
      const video = videoRef.current
      if (!video || !video.videoWidth) {
        setError('Camera video is not ready yet.')
        return
      }
      const canvas = document.createElement('canvas')
      canvas.width = video.videoWidth
      canvas.height = video.videoHeight
      canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height)
      const dataUrl = canvas.toDataURL('image/jpeg', 0.92)
      analyze(dataUrl)
    } catch (err) {
      setError(`Capture failed: ${err?.message || 'Unknown error'}. Try again.`)
      setAnalyzing(false)
    }
  }

  function handleFile(event) {
    try {
      const file = event.target.files && event.target.files[0]
      event.target.value = ''
      if (!file) return
      const reader = new FileReader()
      reader.onload = () => {
        try {
          analyze(reader.result)
        } catch (err) {
          setError(`File processing failed: ${err?.message || 'Unknown error'}. Try again.`)
          setAnalyzing(false)
        }
      }
      reader.onerror = () => {
        setError('Could not read the selected file.')
        setAnalyzing(false)
      }
      reader.readAsDataURL(file)
    } catch (err) {
      setError(`File upload failed: ${err?.message || 'Unknown error'}. Try again.`)
      setAnalyzing(false)
    }
  }

  function handleRetry() {
    if (preview) {
      analyze(preview)
    }
  }

  const lowConfidence = Boolean(result && result.low_confidence)
  const warnings = (result && result.warnings) || []
  const recommendations = (result && result.recommendations) || []
  const advisoryItems = React.useMemo(() => {
    const items = []
    if (lowConfidence) {
      items.push(
        result?.status ||
          'Lighting is sub-optimal for high confidence. Improve candling light angle and recapture.',
      )
    }
    for (const entry of [...recommendations, ...warnings]) {
      if (entry && !items.includes(entry)) {
        items.push(entry)
      }
    }
    return items
  }, [lowConfidence, result, recommendations, warnings])
  const showWarning = Boolean(result) && (lowConfidence || advisoryItems.length > 0)
  const resultFactors = React.useMemo(() => extractFactors(result), [result])
  const lightBadgeText = formatLightBadgeText(resultFactors)

  // Derived display values
  const confidence =
    result && typeof result.confidence === 'number' ? result.confidence : null
  const confLabel = confidence === null ? '—' : `${confidence.toFixed(0)}%`
  const dayLabel = analyzing
    ? 'Analyzing…'
    : result
      ? lowConfidence
        ? 'LOW CONFIDENCE'
        : result.predicted_day || '—'
      : '—'
  const stageLabel = result
    ? result.stage || (lowConfidence ? 'Not assigned' : '—')
    : '—'
  const statusLabel = result?.status || (analyzing ? 'Running YOLO…' : '—')
  const dateLabel = result
    ? [result.date_display, result.time_display].filter(Boolean).join(' — ')
    : '—'

  // Ranked predictions (API returns top 3)
  const topPredictions = (result?.top_predictions || []).slice(0, 5)
  const rankedCount = topPredictions.length || 3
  const sparkValues = topPredictions.length
    ? topPredictions.map((item) => Number(item.confidence) || 0)
    : [0, 0, 0]
  const sparkLabels = topPredictions.length
    ? topPredictions.map((item) => item.day || '')
    : ['', '', '']
  const pillItems = topPredictions.length
    ? topPredictions.map((item, i) => ({
        label: String(item.day || '').replace(/[^0-9]/g, '') || String(i + 1),
        value: Number(item.confidence) || 0,
        caption: `${item.day}: ${Number(item.confidence).toFixed(2)}%`,
      }))
    : Array.from({ length: 3 }, (_, i) => ({
        label: String(i + 1),
        value: 0,
        caption: 'Awaiting analysis',
      }))

  const todayLabel = new Date().toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
  })
  const modelReady = Boolean(modelStatus?.model_ready)
  const cameraKind =
    cameras.length > 1 ? `${cameras.length} cams` : stream ? 'Live' : 'Off'

  return (
    <div ref={dashboardRef} className="flex flex-col gap-6">
      {/* Agribusiness Section Hero Banner Card */}
      <div className="gsap-card relative overflow-hidden rounded-xl border border-border bg-card p-4 sm:p-6 shadow-[0_4px_12px_rgba(0,0,0,0.03)] flex flex-col md:flex-row items-stretch md:items-center justify-between gap-5 sm:gap-6">
        <div className="relative z-10 max-w-xl">
          <div className="inline-flex items-center gap-2 px-2.5 py-1 rounded-md bg-[#E8F5E9] dark:bg-[#1B291F] text-[#1E4D2B] dark:text-[#52B788] text-xs font-medium mb-2.5 sm:mb-3">
            <CheckCircle2 className="size-3.5 shrink-0" />
            Poultry Incubation Quality Control
          </div>
          <h1 className="text-xl sm:text-2xl lg:text-3xl font-bold tracking-tight text-foreground">
            Egg Candling & Embryo Development
          </h1>
          <p className="mt-2 text-xs sm:text-sm text-muted-foreground leading-relaxed">
            Real-time optical density candling analysis. Capture or upload egg candling images to determine incubation age and embryonic viability.
          </p>
        </div>

        {/* Hero Visual Asset preview card */}
        <div className="relative z-10 w-full md:w-72 shrink-0 rounded-lg overflow-hidden border border-border shadow-xs bg-muted/40">
          <img
            src={heroEggBanner}
            alt="Candled Egg Sample"
            className="w-full h-24 sm:h-28 object-cover object-center"
          />
          <div className="p-2 sm:p-2.5 bg-card flex items-center justify-between">
            <span className="text-xs font-semibold text-foreground">Active Calibration</span>
            <span className="text-[11px] font-medium text-[#1E4D2B] dark:text-[#52B788]">
              YOLO v11 Candler
            </span>
          </div>
        </div>
      </div>

      {/* Main Bento Grid */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
        {/* ---------------- 1. Live Camera Scanner ---------------- */}
        <div className="gsap-card md:col-span-2 lg:col-span-2">
          <Card id="scanner" className="h-full flex flex-col justify-between">
            <CardHeader className="flex flex-row items-center justify-between pb-3">
              <div>
                <CardTitle className="text-base font-semibold flex items-center gap-2">
                  <Camera className="size-4 text-primary" /> Live Camera Candler
                </CardTitle>
                <CardDescription>Candle the egg, capture, and run YOLO inference</CardDescription>
              </div>
              <Badge
                variant={stream ? 'default' : 'secondary'}
                className="gap-1.5 text-xs py-1"
              >
                <span
                  className={`size-2 rounded-full ${
                    stream ? 'bg-[#52B788] animate-pulse' : 'bg-muted-foreground'
                  }`}
                />
                {cameraStatus}
              </Badge>
            </CardHeader>

            <CardContent className="space-y-4">
              {/* Video container with minimal sweep effect */}
              <div className="relative aspect-video w-full rounded-lg overflow-hidden bg-zinc-950 flex items-center justify-center border border-border group">
                <video
                  ref={videoRef}
                  autoPlay
                  playsInline
                  muted
                  className={`h-full w-full object-cover ${stream ? 'block' : 'hidden'}`}
                />

                {/* Animated candling light scanning sweep */}
                <div
                  ref={scanBeamRef}
                  className={`absolute left-0 right-0 h-1 bg-gradient-to-r from-transparent via-[#52B788] to-transparent pointer-events-none shadow-[0_0_10px_#52B788] ${
                    stream || analyzing ? 'block' : 'hidden'
                  }`}
                />

                {!stream && (
                  <div className="flex flex-col items-center justify-center p-6 text-center text-muted-foreground">
                    <VideoOff className="size-9 mb-2 opacity-40 text-muted-foreground" />
                    <p className="text-sm font-medium text-zinc-200">Camera is offline</p>
                    <p className="text-xs text-zinc-400 max-w-sm mt-1">
                      Start the live optical feed or upload an egg candling photo to begin.
                    </p>
                  </div>
                )}
              </div>

              {cameraError && (
                <Alert variant="destructive">
                  <AlertCircle className="size-4" />
                  <AlertDescription>{cameraError}</AlertDescription>
                </Alert>
              )}

              {/* Camera selector & action buttons */}
              <div className="flex flex-col sm:flex-row gap-3 items-stretch sm:items-center justify-between">
                <div className="flex items-center gap-2 w-full sm:w-auto sm:max-w-xs">
                  <select
                    value={deviceId}
                    onChange={handleSelectCamera}
                    className="w-full text-base sm:text-xs h-10 sm:h-9 rounded-lg border border-border bg-background px-3 py-1 text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    <option value="">
                      {cameras.length ? 'Default camera' : 'No camera detected'}
                    </option>
                    {cameras.map((cam, index) => (
                      <option key={cam.deviceId || index} value={cam.deviceId}>
                        {cam.label || `Camera ${index + 1}`}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  {!stream ? (
                    <Button
                      variant="default"
                      size="sm"
                      onClick={handleStart}
                      className="gap-1.5 flex-1 sm:flex-initial min-h-[44px] sm:min-h-0"
                    >
                      <Camera className="size-3.5" /> Start camera
                    </Button>
                  ) : (
                    <Button
                      variant="destructive"
                      size="sm"
                      onClick={stopCamera}
                      className="flex-1 sm:flex-initial min-h-[44px] sm:min-h-0"
                    >
                      Stop
                    </Button>
                  )}

                  <Button
                    variant="outline"
                    size="sm"
                    onClick={handleSwitch}
                    disabled={!stream}
                    title="Switch camera"
                    className="min-h-[44px] min-w-[44px] sm:min-h-0 sm:min-w-0 transition-transform duration-200 active:scale-95"
                  >
                    <RefreshCw className="size-3.5" />
                  </Button>

                  <Button
                    variant="default"
                    size="sm"
                    onClick={handleCapture}
                    disabled={!stream || analyzing}
                    className="gap-1.5 font-medium shadow-xs flex-1 sm:flex-initial min-h-[44px] sm:min-h-0"
                  >
                    <Sparkles className="size-3.5 text-primary-foreground" />
                    {analyzing ? 'Analyzing…' : 'Capture & analyze'}
                  </Button>

                  <label className="inline-flex cursor-pointer flex-1 sm:flex-initial">
                    <input type="file" accept="image/*" onChange={handleFile} className="sr-only" />
                    <span className="w-full inline-flex items-center justify-center gap-1.5 rounded-lg border border-border bg-background px-3 py-2 sm:py-1.5 min-h-[44px] sm:min-h-0 text-xs font-medium text-foreground shadow-xs hover:bg-accent hover:text-accent-foreground transition-all">
                      <Upload className="size-3.5" /> Upload
                    </span>
                  </label>
                </div>
              </div>

              {/* Collapsible Candling Conditions strip */}
              <div className="rounded-lg border border-border bg-muted/30">
                <button
                  type="button"
                  onClick={() => setConditionsOpen((open) => !open)}
                  aria-expanded={conditionsOpen}
                  className="w-full flex items-center justify-between gap-2 px-3 py-2 text-xs font-medium text-foreground hover:bg-accent/40 rounded-lg transition-colors"
                >
                  <span className="flex items-center gap-2 min-w-0">
                    <SlidersHorizontal className="size-3.5 text-primary shrink-0" />
                    <span className="font-semibold">Candling Conditions</span>
                    <span className="text-[11px] text-muted-foreground truncate hidden sm:inline">
                      Shell: {formatFactorLabel(candlingConditions.shell_color)} &middot; Thickness:{' '}
                      {formatFactorLabel(candlingConditions.shell_thickness)} &middot; Light:{' '}
                      {formatFactorLabel(candlingConditions.light_condition, 'Auto')}
                    </span>
                  </span>
                  {conditionsOpen ? (
                    <ChevronUp className="size-3.5 text-muted-foreground shrink-0" />
                  ) : (
                    <ChevronDown className="size-3.5 text-muted-foreground shrink-0" />
                  )}
                </button>

                {conditionsOpen && (
                  <div className="px-3 pb-3 pt-1.5 border-t border-border/60 grid grid-cols-1 sm:grid-cols-3 gap-2.5 text-xs">
                    <div className="space-y-1">
                      <label
                        htmlFor="candling-shell-color"
                        className="text-[11px] font-medium text-muted-foreground block"
                      >
                        Shell Color
                      </label>
                      <select
                        id="candling-shell-color"
                        value={candlingConditions.shell_color}
                        onChange={(e) => updateCondition('shell_color', e.target.value)}
                        className="w-full text-sm sm:text-xs h-9 sm:h-8 rounded-md border border-border bg-background px-2.5 text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      >
                        {SHELL_COLOR_OPTIONS.map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </div>

                    <div className="space-y-1">
                      <label
                        htmlFor="candling-shell-thickness"
                        className="text-[11px] font-medium text-muted-foreground block"
                      >
                        Shell Thickness
                      </label>
                      <select
                        id="candling-shell-thickness"
                        value={candlingConditions.shell_thickness}
                        onChange={(e) => updateCondition('shell_thickness', e.target.value)}
                        className="w-full text-sm sm:text-xs h-9 sm:h-8 rounded-md border border-border bg-background px-2.5 text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      >
                        {SHELL_THICKNESS_OPTIONS.map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </div>

                    <div className="space-y-1">
                      <label
                        htmlFor="candling-light-source"
                        className="text-[11px] font-medium text-muted-foreground block"
                      >
                        Light Source
                      </label>
                      <select
                        id="candling-light-source"
                        value={candlingConditions.light_condition}
                        onChange={(e) => updateCondition('light_condition', e.target.value)}
                        className="w-full text-sm sm:text-xs h-9 sm:h-8 rounded-md border border-border bg-background px-2.5 text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      >
                        {LIGHT_INPUT_OPTIONS.map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>
                )}
              </div>

              {/* Ranked sparkline */}
              <div className="pt-2">
                <div className="flex items-center justify-between text-xs text-muted-foreground mb-1">
                  <span>Ranked prediction distribution</span>
                  <span className="font-mono">Top {rankedCount} classes</span>
                </div>
                <AreaChart data={sparkValues} labels={sparkLabels} height={96} />
              </div>
            </CardContent>
          </Card>
        </div>

        {/* ---------------- 2. AI Analysis Result ---------------- */}
        <div className="gsap-card md:col-span-2 lg:col-span-1">
          <Card className="h-full flex flex-col justify-between">
            <CardHeader className="flex flex-row items-center justify-between pb-3">
              <div>
                <CardTitle className="text-base font-semibold">AI Analysis Result</CardTitle>
                <CardDescription className="truncate">
                  {result ? statusLabel : 'Awaiting egg image capture'}
                </CardDescription>
              </div>
              <Badge variant="outline">Detail</Badge>
            </CardHeader>

            <CardContent className="space-y-4 flex-1">
              {error && (
                <Alert variant="destructive">
                  <AlertCircle className="size-4" />
                  <AlertDescription className="flex items-center justify-between gap-2 flex-wrap">
                    <span>{error}</span>
                    {preview && (
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        onClick={handleRetry}
                        disabled={analyzing}
                        className="bg-background text-foreground border-border hover:bg-accent"
                      >
                        <RefreshCw className="size-3 mr-1" />
                        Retry
                      </Button>
                    )}
                  </AlertDescription>
                </Alert>
              )}

              {showWarning && (
                <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 dark:bg-amber-500/15 p-3 text-xs text-amber-900 dark:text-amber-200 flex items-start gap-2.5">
                  <Lightbulb className="size-4 shrink-0 text-amber-600 dark:text-amber-400 mt-0.5" />
                  <div className="space-y-1">
                    <p className="font-semibold text-amber-950 dark:text-amber-100">
                      Candling Recommendation
                    </p>
                    {advisoryItems.length <= 1 ? (
                      <p className="leading-relaxed opacity-90">{advisoryItems[0]}</p>
                    ) : (
                      <ul className="list-disc pl-4 space-y-0.5 leading-relaxed opacity-90">
                        {advisoryItems.map((msg, idx) => (
                          <li key={idx}>{msg}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                </div>
              )}

              {!result && !preview ? (
                <div className="flex flex-col items-center justify-center py-16 text-center text-muted-foreground border border-dashed border-border rounded-lg">
                  <HelpCircle className="size-8 mb-2 opacity-40 text-muted-foreground" />
                  <p className="text-sm font-medium text-foreground">No analysis yet</p>
                  <p className="text-xs text-muted-foreground max-w-xs mt-1">
                    Capture or upload an egg to receive real-time incubation classification.
                  </p>
                </div>
              ) : (
                <div className="space-y-4">
                  {/* Big predicted day headline */}
                  <div className="text-center py-2.5 bg-muted/40 rounded-lg border border-border">
                    <span className="text-[10px] text-muted-foreground uppercase tracking-widest font-semibold block">
                      Predicted Incubation
                    </span>
                    <div
                      className={`text-3xl font-bold tracking-tight mt-1 ${
                        lowConfidence ? 'text-destructive' : 'text-[#1E4D2B] dark:text-[#52B788]'
                      }`}
                    >
                      {dayLabel}
                    </div>
                  </div>

                  {/* Confidence track with CountUp */}
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between text-xs">
                      <span className="text-muted-foreground">AI Confidence</span>
                      <span className="font-mono font-semibold text-foreground">
                        {confidence === null ? (
                          '—'
                        ) : (
                          <CountUp value={confidence} decimals={2} suffix="%" />
                        )}
                      </span>
                    </div>
                    <div className="h-2 w-full rounded-full bg-muted overflow-hidden">
                      <div
                        className="h-full rounded-full transition-all duration-500 ease-out"
                        style={{
                          width: `${confidence ?? 0}%`,
                          backgroundColor: lowConfidence
                            ? 'var(--destructive)'
                            : '#1E4D2B',
                        }}
                      />
                    </div>
                  </div>

                  {/* Ranked pills */}
                  <BarPillChart items={pillItems} />

                  {/* Detected & entered candling factor badges */}
                  {result &&
                    (lightBadgeText ||
                      resultFactors.shell_color !== 'unknown' ||
                      resultFactors.shell_thickness !== 'unknown') && (
                      <div className="flex flex-wrap items-center gap-1.5">
                        {lightBadgeText && (
                          <Badge variant="outline" className="text-[11px] font-normal">
                            {lightBadgeText}
                          </Badge>
                        )}
                        {resultFactors.shell_color !== 'unknown' && (
                          <Badge variant="secondary" className="text-[11px] font-normal">
                            Shell: {formatFactorLabel(resultFactors.shell_color)}
                          </Badge>
                        )}
                        {resultFactors.shell_thickness !== 'unknown' && (
                          <Badge variant="secondary" className="text-[11px] font-normal">
                            Thickness: {formatFactorLabel(resultFactors.shell_thickness)}
                          </Badge>
                        )}
                      </div>
                    )}

                  {/* Metadata breakdown */}
                  <div className="rounded-lg border border-border divide-y divide-border text-xs">
                    <div className="flex items-center justify-between p-2.5">
                      <span className="text-muted-foreground">Development Stage</span>
                      <span className="font-medium text-foreground">{stageLabel}</span>
                    </div>
                    <div className="flex items-center justify-between p-2.5">
                      <span className="text-muted-foreground">Status</span>
                      <span className="font-medium text-foreground">{statusLabel}</span>
                    </div>
                    <div className="flex items-center justify-between p-2.5">
                      <span className="text-muted-foreground">Timestamp</span>
                      <span className="font-mono text-foreground">{dateLabel}</span>
                    </div>
                    {preview && !(annotationEnabled && result) && (
                      <div className="p-2.5 flex items-center justify-between">
                        <span className="text-muted-foreground">Captured Image</span>
                        <img
                          src={preview}
                          alt="Captured preview"
                          className="size-10 rounded-md object-cover border border-border"
                        />
                      </div>
                    )}
                  </div>

                  {annotationEnabled && result && (result.image_url || preview) && (
                    <div className="space-y-1.5">
                      <AnnotatedImage
                        src={result.image_url || preview}
                        alt="Analyzed candled egg"
                        detections={detections || []}
                        disclaimer="AI-assisted visual overlay"
                      />
                      {annotating && (
                        <p className="text-[11px] text-muted-foreground">Annotating…</p>
                      )}
                      {!annotating && annotationUnavailable && (
                        <p className="text-[11px] text-muted-foreground">Annotation unavailable</p>
                      )}
                    </div>
                  )}
                </div>
              )}
            </CardContent>
          </Card>
        </div>

        {/* ---------------- 3. Confidence Donut ---------------- */}
        <div className="gsap-card">
          <Card className="flex flex-col justify-between h-full">
            <CardHeader className="flex flex-row items-center justify-between pb-2">
              <div>
                <CardTitle className="text-base font-semibold">Scan Confidence</CardTitle>
                <CardDescription>YOLO inference certainty</CardDescription>
              </div>
              <Button as={Link} to="/logs" variant="outline" size="xs">
                History
              </Button>
            </CardHeader>
            <CardContent className="flex flex-col items-center justify-center py-4 space-y-4">
              <DonutChart
                value={confidence ?? 0}
                centerTop={analyzing ? '…' : confLabel}
                centerBottom="AI Score"
              />

              <div className="flex items-center justify-center gap-4 text-xs">
                <span className="flex items-center gap-1.5 font-medium text-foreground">
                  <span className="size-2 rounded-full bg-[#1E4D2B] dark:bg-[#52B788]" />
                  Confirmed {confidence === null ? '—' : `${confidence.toFixed(0)}%`}
                </span>
                <span className="flex items-center gap-1.5 text-muted-foreground">
                  <span className="size-2 rounded-full bg-muted" />
                  Gap {confidence === null ? '—' : `${(100 - confidence).toFixed(0)}%`}
                </span>
              </div>
            </CardContent>
          </Card>
        </div>

        {/* ---------------- 4. Model Status with Farm Context ---------------- */}
        <div className="gsap-card">
          <Card className="flex flex-col justify-between h-full">
            <CardHeader className="pb-2">
              <CardTitle className="text-base font-semibold">AI Model Status</CardTitle>
              <CardDescription>Local YOLO classifier runtime</CardDescription>
            </CardHeader>
            <CardContent className="flex items-center justify-between gap-4 py-2">
              <div className="space-y-2">
                <p className="text-xs text-muted-foreground leading-relaxed">
                  {modelStatus == null
                    ? 'Connecting to backend…'
                    : modelReady
                      ? 'YOLO classifier is online and ready for incubation batches.'
                      : 'Model is not trained yet — predictions disabled.'}
                </p>
                <Badge
                  variant={modelReady ? 'leaf' : 'secondary'}
                  className="gap-1 text-xs py-0.5"
                >
                  <span
                    className={`size-2 rounded-full ${
                      modelReady ? 'bg-[#52B788] animate-pulse' : 'bg-muted-foreground'
                    }`}
                  />
                  {modelStatus == null ? 'Checking…' : modelReady ? 'Operational' : 'Not ready'}
                </Badge>
              </div>

              <div className="relative size-16 shrink-0 rounded-lg overflow-hidden border border-border shadow-xs">
                <img
                  src={poultryFarmThumb}
                  alt="Poultry farm hens"
                  className="size-full object-cover"
                />
              </div>
            </CardContent>
          </Card>
        </div>

        {/* ---------------- 5. Scan Summary & CTA ---------------- */}
        <div className="gsap-card">
          <Card className="flex flex-col justify-between h-full">
            <CardHeader className="flex flex-row items-center justify-between pb-2">
              <div>
                <CardTitle className="text-base font-semibold">Session Summary</CardTitle>
                <CardDescription>{todayLabel}</CardDescription>
              </div>
              <Badge variant="outline" className="font-mono text-xs">
                {cameraKind}
              </Badge>
            </CardHeader>
            <CardContent className="space-y-4 py-2">
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-center">
                <div className="rounded-lg bg-muted/40 p-2 sm:p-2.5 border border-border">
                  <span className="text-[10px] uppercase font-semibold text-muted-foreground block">
                    Day
                  </span>
                  <span className="text-base sm:text-lg font-bold text-foreground">
                    {result?.predicted_day?.replace(/^Day\s*/i, '') || '—'}
                  </span>
                </div>
                <div className="rounded-lg bg-muted/40 p-2 sm:p-2.5 border border-border">
                  <span className="text-[10px] uppercase font-semibold text-muted-foreground block">
                    Stage
                  </span>
                  <span className="text-base sm:text-lg font-bold text-foreground truncate block">
                    {result?.stage ? result.stage.split(' ')[0] : '—'}
                  </span>
                </div>
                <div className="rounded-lg bg-muted/40 p-2 sm:p-2.5 border border-border">
                  <span className="text-[10px] uppercase font-semibold text-muted-foreground block">
                    Conf
                  </span>
                  <span className="text-base sm:text-lg font-bold text-foreground">
                    {confidence === null ? (
                      '—'
                    ) : (
                      <CountUp value={confidence} decimals={0} suffix="%" />
                    )}
                  </span>
                </div>
              </div>

              <p className="text-xs text-muted-foreground leading-relaxed">
                {showWarning
                  ? advisoryItems[0] ||
                    'Tip: Adjust light focus and recapture for higher optical confidence.'
                  : result
                    ? 'Prediction recorded in local detection database.'
                    : 'Capture or candle an egg to record this session.'}
              </p>
            </CardContent>
            <CardFooter className="pt-0 flex gap-2">
              <Button as={Link} to="/logs" variant="outline" size="sm" className="w-full gap-1.5">
                <FileText className="size-3.5" /> Logs
              </Button>
              <Button
                variant="default"
                size="sm"
                className="w-full gap-1.5"
                onClick={() => {
                  document.getElementById('scanner')?.scrollIntoView({ behavior: 'smooth' })
                }}
              >
                Start New <ArrowUpRight className="size-3.5" />
              </Button>
            </CardFooter>
          </Card>
        </div>
      </div>
    </div>
  )
}
