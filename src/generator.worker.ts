import { archive } from './archive'
import { buildProject, drawing, type Project, type Settings } from './drawer'
import { estimate } from './gcode'
import { Printer } from './orca'
import { PITCH } from './plates'

export type Request =
  | { type: 'build'; version: number; settings: Settings; file?: File }
  | { type: 'export'; version: number }

export type Response =
  | { type: 'preview'; version: number; svg: string; summary: string; printable: boolean }
  | { type: 'file'; version: number; name: string; bytes: Uint8Array<ArrayBuffer> }
  | { type: 'error'; version: number; message: string }

const scope = self as DedicatedWorkerGlobalScope
let latest: number
let project: Project | undefined

scope.onmessage = async ({ data }: MessageEvent<Request>) => {
  const { version } = data
  try {
    if (data.type === 'export') {
      if (!project || latest !== version) throw new Error('The drawer preview is out of date.')
      const { name, bytes } = archive(project)
      scope.postMessage({ type: 'file', version, name, bytes } satisfies Response, [bytes.buffer])
      return
    }

    latest = version
    project = undefined
    const text = await data.file?.text()
    if (latest !== version) return

    const printer = text === undefined ? undefined : new Printer(text)
    project = buildProject(data.settings, printer)
    const [cols, rows] = project.size.map(length => Math.floor(+length.toFixed(6) / PITCH))
    const plates = project.tiles.length
    const beds = project.beds.reduce((total, bed) => total + bed.copies, 0)
    const parts = beds ? ` · ${plates} ${plates === 1 ? 'plate' : 'plates'} · ${beds} print ${beds === 1 ? 'bed' : 'beds'}` : ''
    const { grams, seconds } = estimate(project)
    const minutes = Math.max(1, Math.round(seconds / 60))
    const duration = minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`
    const mass = grams < 10 ? grams.toFixed(1) : Math.round(grams)
    const summary = `${cols} × ${rows} cells${parts} · ~${mass} g ${printer ? `${printer.material} · ~${duration}` : 'PETG'}`
    scope.postMessage({ type: 'preview', version, svg: drawing(project), summary, printable: !!printer } satisfies Response)
  } catch (error) {
    scope.postMessage({ type: 'error', version, message: error instanceof Error ? error.message : String(error) } satisfies Response)
  }
}
