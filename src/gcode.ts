import { layers, skirt, type Kind, type Plate, type Toolpath } from './plates'
import type { Point, Printer } from './orca'

const SHARED_FLOW = 1.03
const LOSS = 1 - Math.PI / 4
const roles: Partial<Record<Kind, string>> = { skirt: 'Skirt', spring: 'Outer wall', rim: 'Outer wall', filler: 'Outer wall' }

export type PlacedPlate = { plate: Plate; x: number; y: number }

const isInner = (kind: Kind) => kind === 'rib' || kind === 'rail'
const distance = (a: Point, b: Point) => Math.hypot(a[0] - b[0], a[1] - b[1])
const num = (value: number) => String(+value.toPrecision(6))

function pathFlow(kind: Kind, printer: Printer, layer: number) {
  const flow = isInner(kind) ? printer.innerFlow : kind === 'skirt' || kind === 'pocket' ? 1 : printer.outerFlow
  return printer.flow * flow * (layer ? 1 : printer.firstFlow)
}

function layerFeeds(paths: Toolpath[], index: number, height: number, printer: Printer) {
  let seconds = 0
  const feeds = paths.map(({ kind, widths, points }) => {
    if (kind === 'pocket') return Math.min(120, Math.floor(60 * printer.maxFlow / printer.filamentArea))

    const area = (Math.max(...widths) - height * LOSS) * height
    const flow = pathFlow(kind, printer, index) * (isInner(kind) ? SHARED_FLOW : 1)
    const limit = printer.maxFlow / (area * flow)
    const speed = index ? isInner(kind) ? printer.innerSpeed : printer.wallSpeed : printer.firstSpeed
    const feed = Math.floor(60 * Math.min(speed, limit * 0.995))
    if (feed <= 0 || !(flow > 0)) throw new Error('Reference produces a non-positive flow or speed.')
    for (let i = 1; i < points.length; i++) seconds += distance(points[i - 1], points[i]) * 60 / feed
    return feed
  })
  if (index && seconds < printer.minLayerTime) {
    const scale = seconds / printer.minLayerTime
    for (const [i, path] of paths.entries()) {
      if (path.kind === 'pocket') continue
      feeds[i] = Math.min(feeds[i], Math.max(Math.floor(60 * printer.minSpeed), Math.floor(feeds[i] * scale)))
    }
  }
  return { feeds, seconds }
}

function* extrusion({ kind, widths, points }: Toolpath, height: number, index: number,
                    { bounds, origin }: Location, printer: Printer) {
  const ratio = pathFlow(kind, printer, index) / printer.filamentArea
  if (kind === 'pocket') {
    const volume = Math.PI * (widths[0] / 2) ** 2 * height
    yield `G1 E${(volume * ratio).toFixed(6)}`
    return
  }

  let previous: number | undefined
  for (const [i, width] of widths.entries()) {
    const a = points[i]
    const b = points[i + 1]
    if (width !== previous) {
      yield `;WIDTH:${width.toFixed(4)}`
      previous = width
    }
    const shared = kind === 'rib' || (kind === 'rail' && bounds?.every((limit, i) => Math.abs(a[i] + b[i]) / 2 < limit))
    const area = height * (width - height * LOSS)
    const e = distance(a, b) * area * ratio * (shared ? SHARED_FLOW : 1)
    yield `G1 X${(origin[0] + b[0]).toFixed(3)} Y${(origin[1] + b[1]).toFixed(3)} E${e.toFixed(6)}`
  }
}

type Location = { origin: Point; bounds?: Point }

export function* bedGcode(placements: PlacedPlate[], printer: Printer) {
  const width = Math.max(...placements.map(({ plate, x }) => x + plate.size[0]))
  const depth = Math.max(...placements.map(({ plate, y }) => y + plate.size[1]))
  const [bedX, bedY] = printer.bed.usable
  if (width > bedX || depth > bedY) throw new Error('Plate and skirt exceed the usable print bed.')

  const [cx, cy] = printer.bed.center
  const locations: Location[] = placements.map(({ plate, x, y }) => {
    const [w, h] = plate.size
    const [dx, dy] = plate.offset
    return { origin: [cx + x + (w - width) / 2 + dx, cy + y + (h - depth) / 2 + dy], bounds: plate.bounds }
  })
  const stacks = placements.map(({ plate }) => layers(plate, printer))
  const retract = `G1 E-${num(printer.retract)} F${num(60 * printer.retractSpeed)}`
  const prime = `G1 E${num(printer.retract)} F${num(60 * printer.primeSpeed)}`
  yield `; Gridfinity click plate | ${printer.name} | ${printer.material}`
  yield `; Elephant foot: ${num(printer.foot)} mm over ${printer.footLayers} layers`
  yield printer.start
  yield 'G21\nG90\nM83\nG92 E0'
  if (printer.retract) yield retract

  for (let index = 0; ; index++) {
    const layer = stacks.map(stack => stack.next().value)
    const first = layer[0]
    if (!first) break

    const { z, height } = first
    yield `;LAYER_CHANGE\n;Z:${z}\n;HEIGHT:${height}`
    yield* printer.layerCommands
    if (index === 1 && printer.secondLayer) yield printer.secondLayer

    // Cool all parts as a single layer and prime once around the whole bed.
    const paths: Toolpath[] = []
    const positions: Location[] = []
    if (!index) {
      paths.push(skirt([width, depth]))
      positions.push({ origin: printer.bed.center })
    }
    for (const [i, part] of layer.entries()) {
      for (const path of part!.paths) {
        paths.push(path)
        positions.push(locations[i])
      }
    }
    const { feeds, seconds } = layerFeeds(paths, index, height, printer)
    yield `M106 S${printer.fan(index, seconds)}`
    const travel = index ? printer.travel : printer.firstTravel
    for (const [i, path] of paths.entries()) {
      const { kind, points: [[x, y]] } = path
      const [ox, oy] = positions[i].origin
      yield `;TYPE:${roles[kind] ?? 'Inner wall'}\n;${kind}`
      if (printer.travelAccel) yield `M204 S${num(printer.travelAccel)}`
      yield `G1 Z${(z + printer.hop).toFixed(3)} F${num(60 * printer.zSpeed)}`
      yield `G1 X${(ox + x).toFixed(3)} Y${(oy + y).toFixed(3)} F${num(60 * travel)}`
      if (printer.hop) yield `G1 Z${z.toFixed(3)} F${num(60 * printer.zSpeed)}`
      const accel = index ? isInner(kind) ? printer.innerAccel : printer.wallAccel : printer.firstAccel
      if (accel) yield `M204 S${num(accel)}`
      if (printer.retract) yield prime
      yield `G1 F${feeds[i]}`
      yield* extrusion(path, height, index, positions[i], printer)
      if (printer.retract) yield retract
    }
  }
  yield printer.end
}
