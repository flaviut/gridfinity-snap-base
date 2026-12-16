import { roundEven, type Point, type Printer } from './orca'

export const PITCH = 42
const RADIUS = 4
const SPRING = 0.55
const SPRING_WIDTH = 0.8
const FACE = 2.15
const PAD_WIDTH = 1
const POCKET_FILL = 0.80

export type Kind = 'rim' | 'rib' | 'rail' | 'spring' | 'filler' | 'pocket' | 'skirt'
export type Toolpath = { kind: Kind; widths: number[]; points: Point[] }
type Cell = [x: number, y: number, width: number, depth: number]
type Side = [inset: number, width: number]

const sum = (values: readonly number[]) => values.reduce((total, value) => total + value, 0)
const pairs = <T>(values: T[]): [T, T][] => values.slice(1).map((value, i) => [values[i], value])
const range = (count: number) => Array.from({ length: count }, (_, i) => i)

class Axis {
  readonly length: number
  readonly low: number
  readonly high: number
  readonly offset: number
  readonly half: number
  readonly edges: number[]
  readonly spans: Point[]

  constructor(input: readonly number[]) {
    const sizes = [...input]
    this.length = sum(sizes)
    if (!sizes.length || sizes.some(size => !(0 < size && size <= PITCH))) {
      throw new Error('Cell dimensions must be in (0, 42] mm.')
    }
    if (sizes.slice(1, -1).some(size => size !== PITCH)) throw new Error('Only outside cells can be partial.')

    // Margins shorter than a socket’s two corner radii become solid rim.
    const margin = 2 * RADIUS + 0.1
    this.low = sizes[0] <= margin ? sizes.shift()! : 0
    this.high = sizes.length && sizes.at(-1)! <= margin ? sizes.pop()! : 0
    if (!sizes.length) throw new Error('No room for a socket on this axis.')

    this.offset = (this.low - this.high) / 2
    this.half = sum(sizes) / 2
    let edge = -this.half
    this.edges = [edge, ...sizes.map(size => edge += size)]
    this.spans = pairs(this.edges)
  }
}

export class Plate {
  readonly x: Axis
  readonly y: Axis
  readonly size: Point
  readonly offset: Point
  readonly bounds: Point

  constructor(readonly widths: readonly number[], readonly depths: readonly number[]) {
    this.x = new Axis(widths)
    this.y = new Axis(depths)
    this.size = [this.x.length, this.y.length]
    this.offset = [this.x.offset, this.y.offset]
    this.bounds = [this.x.half - RADIUS, this.y.half - RADIUS]
  }

  *cells(): Generator<Cell> {
    for (const [j, [bottom, top]] of this.y.spans.entries()) {
      const spans = j % 2 ? this.x.spans.toReversed() : this.x.spans
      for (const [left, right] of spans) {
        yield [(left + right) / 2, (bottom + top) / 2, +(right - left).toFixed(6), +(top - bottom).toFixed(6)]
      }
    }
  }
}

function turn([x, y]: Point, quarter: number): Point {
  return ([[x, y], [-y, x], [-x, -y], [y, -x]] satisfies Point[])[quarter % 4]
}

function uniform(kind: Kind, width: number, points: Point[]): Toolpath {
  return { kind, widths: Array<number>(points.length - 1).fill(width), points }
}

function* seamWalls() {
  // Visit every wall before reshuffling, without repeating across batches.
  let previous: number | undefined
  while (true) {
    const walls = [0, 1, 2, 3]
    for (let i = walls.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1))
      ;[walls[i], walls[j]] = [walls[j], walls[i]]
    }
    if (walls[0] === previous) continue
    yield* walls
    previous = walls.at(-1)
  }
}

function spring(): Point[] {
  const blend = 0.5
  const slope = SPRING / (4 - 2 * blend)
  const ramp: Point[] = range(5).map(i => {
    const t = i / 4
    return [-6 + 2 * blend * t, slope * blend * t * t]
  })
  ramp.push(...ramp.toReversed().map(([x, y]): Point => [-8 - x, SPRING - y]))
  return [...ramp, ...ramp.toReversed().map(([x, y]): Point => [-x, y])]
}

const BUMP = spring()
const FLAT: number[][] = [[], [], [], []]

function slots([x, y, w, h]: Cell): number[][] {
  // Keep only the half-cell next to the full grid on a shortened axis.
  if (Math.min(w, h) < PITCH / 2) return FLAT

  const centers = (position: number, size: number) => size === PITCH ? [-10.5, 10.5]
    : [-(position < 0 || Object.is(position, -0) ? -1 : 1) * (size / 2 - 10.5)]
  const xs = centers(x, w)
  const ys = centers(y, h)
  return [h === PITCH || y > 0 ? xs : [], w === PITCH || x < 0 ? ys : [],
    h === PITCH || y < 0 ? xs.toReversed().map(v => -v) : [],
    w === PITCH || x > 0 ? ys.toReversed().map(v => -v) : []]
}

export function* springMarks(cell: Cell): Generator<Point[]> {
  const [x, y, w, h] = cell
  for (const [side, centers] of slots(cell).entries()) {
    const inset = FACE - SPRING_WIDTH / 2 - (side % 2 ? w : h) / 2
    for (const center of centers) {
      yield BUMP.map(([u, v]): Point => {
        const [a, b] = turn([center + u, inset + v], side)
        return [x + a, y + b]
      })
    }
  }
}

function contour(w: number, h: number, sides: Side[], seam: number, bumps = FLAT,
                 kind: Kind = 'rim', loss = 0): Toolpath {
  const points: Point[] = []
  const beads: number[] = []
  let start = 0
  for (const [q, centers] of bumps.entries()) {
    const [a, b] = q % 2 ? [h / 2, w / 2] : [w / 2, h / 2]
    const [inset, width] = sides[q]
    const [nextInset, nextWidth] = sides[(q + 1) % 4]
    type Bead = [along: number, delta: number, width: number]
    const straight = centers.flatMap((c): Bead[] => kind === 'rail'
      ? [[c - 6, 0, width], [c - 5, -loss / 2, width - loss], [c + 5, -loss / 2, width - loss], [c + 6, 0, width]]
      : BUMP.map(([u, v]) => [c + u, v, width]))

    // Short sides can have a spring at the midpoint. Start on the rigid arc instead.
    const rigid = centers.every(c => Math.abs(c) > 6.5)
    if (rigid) straight.push([0, 0, width])
    for (const [s, delta, bead] of straight.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2])) {
      if (q === seam && s === 0 && rigid) start = points.length
      points.push(turn([s, -b + inset + delta], q))
      beads.push(bead)
    }

    if (q === seam && !rigid) start = points.length + 8
    for (let i = 0; i < 17; i++) {
      const angle = Math.PI * i / 32
      const u = a - RADIUS + (RADIUS - nextInset) * Math.sin(angle)
      const v = -b + RADIUS - (RADIUS - inset) * Math.cos(angle)
      points.push(turn([u, v], q))
      beads.push(width + (nextWidth - width) * i / 16)
    }
  }
  const loop = <T>(values: T[]) => [...values.slice(start), ...values.slice(0, start + 1)]
  return { kind, points: loop(points), widths: pairs(loop(beads)).map(([a, b]) => (a + b) / 2) }
}

function* rim(plate: Plate, pitch: number, loss: number, seam: number, foot: number) {
  const { x, y } = plate
  const sides: Side[] = []
  const strips: Toolpath[] = []
  for (const [q, extra] of [y.low, x.high, y.high, x.low].entries()) {
    const span = pitch + extra - foot
    const count = Math.ceil(span / (PAD_WIDTH - loss) - 1e-9)
    const step = span / count
    sides.push([pitch - step / 2, step + loss])
    const [a, b] = q % 2 ? [y.half, x.half] : [x.half, y.half]
    for (let i = 1; i < count; i++) {
      const v = -b + pitch - (i + 0.5) * step
      const u = (a - RADIUS) * (-1) ** i
      strips.push(uniform('rim', step + loss, [turn([-u, v], q), turn([u, v], q)]))
    }
  }
  yield contour(2 * x.half, 2 * y.half, sides, seam)
  yield* strips
}

function ribPair(edges: number[], pitch: number, width: number, ends: Point) {
  const wide = pitch + PAD_WIDTH - width
  const ramp = range(5).map(i => [2 + i / 2, (wide + (pitch - wide) * i / 4) / 2])
  const taper = range(4).map(i => PAD_WIDTH + (width - PAD_WIDTH) * (i + 0.5) / 4)
  const points: Point[] = [[edges[0] + ends[0] + wide / 2, wide / 2]]
  const widths: number[] = []
  for (const [left, right] of pairs(edges)) {
    points.push(...ramp.map(([x, y]): Point => [left + x, y]))
    points.push(...ramp.toReversed().map(([x, y]): Point => [right - x, y]))
    widths.push(PAD_WIDTH, ...taper, width, ...taper.toReversed())
  }
  points.push([edges.at(-1)! - ends[1] - wide / 2, wide / 2])
  widths.push(PAD_WIDTH)
  return [
    { widths, points },
    { widths: widths.toReversed(), points: points.toReversed().map(([x, y]): Point => [x, -y]) },
  ]
}

function* frame(plate: Plate, pitch: number, width: number, index: number): Generator<Toolpath> {
  // Alternate the ribs that run through the junction without printing it twice.
  const { x, y } = index % 2 ? { x: plate.y, y: plate.x } : plate
  const place = (u: number, v: number): Point => index % 2 ? [v, u] : [u, v]
  for (const row of y.edges.slice(1, -1)) {
    for (const rib of ribPair(x.edges, pitch, width, [pitch, pitch])) {
      yield { kind: 'rib', widths: rib.widths, points: rib.points.map(([u, v]) => place(u, row + v)) }
    }
  }

  const wide = pitch + PAD_WIDTH - width
  for (const col of x.edges.slice(1, -1)) {
    for (const [j, span] of y.spans.entries()) {
      const ends: Point = [j === 0 ? pitch : wide, j === y.spans.length - 1 ? pitch : wide]
      for (const rib of ribPair(span, pitch, width, ends)) {
        yield { kind: 'rib', widths: rib.widths, points: rib.points.map(([u, v]) => place(col - v, u)) }
      }
    }
  }
}

function pocketArea(pitch: number, loss: number) {
  // Integrate the gap beside the tapered rib and around the perpendicular rib cap.
  const radius = RADIUS - pitch + loss / 2
  const pad = PAD_WIDTH - loss / 2
  let area = 0
  for (let i = 0; i < 200; i++) {
    const t = (i + 0.5) / 200
    const x = RADIUS * t
    const arc = RADIUS - Math.sqrt(Math.max(0, radius ** 2 - (RADIUS - x) ** 2))
    const rib = pad - (PAD_WIDTH - pitch - loss) * Math.max(0, (x - 2) / 2)
    area += 2 * RADIUS * Math.max(0, Math.min(x, arc) - rib)
    const dx = t * pad - (PAD_WIDTH - loss) / 2
    const cap = Math.sqrt(Math.max(0, (PAD_WIDTH / 2) ** 2 - dx ** 2))
    area += pad * Math.max(0, PAD_WIDTH / 2 - loss - cap)
  }
  return area / 200
}

function* pockets(plate: Plate, pitch: number, loss: number): Generator<Toolpath> {
  const diameter = 2 * Math.sqrt(pocketArea(pitch, loss) * POCKET_FILL / Math.PI)
  for (const y of plate.y.edges.slice(1, -1)) {
    for (const x of plate.x.edges.slice(1, -1)) {
      for (let q = 0; q < 4; q++) {
        const [u, v] = turn([1.36, 1.36], q)
        yield { kind: 'pocket', widths: [diameter], points: [[x + u, y + v]] }
      }
    }
  }
}

function translate(path: Toolpath, x: number, y: number): Toolpath {
  return { ...path, points: path.points.map(([u, v]) => [x + u, y + v]) }
}

function* sockets(plate: Plate, pitch: number, loss: number, face: number, springWidth: number, walls: number[]) {
  const loops: Toolpath[] = []
  for (const [i, cell] of Array.from(plate.cells()).entries()) {
    const [x, y, w, h] = cell
    const wall = walls[i]
    const bumps = springWidth ? slots(cell) : FLAT
    const inset = 1.5 * pitch + (springWidth ? loss / 2 : 0)
    const width = pitch + loss + (springWidth ? loss : 0)
    const rail = contour(w, h, Array<Side>(4).fill([inset, width]), (wall + 2) % 4, bumps, 'rail', loss)
    yield translate(rail, x, y)
    if (!springWidth) continue

    const side: Side = [face - springWidth / 2, springWidth]
    const kind = bumps.some(side => side.length) ? 'spring' : 'filler'
    loops.push(translate(contour(w, h, Array<Side>(4).fill(side), wall, bumps, kind), x, y))
  }
  yield* pockets(plate, pitch, loss)
  yield* loops
}

type LayerSettings = Pick<Printer, 'height' | 'firstHeight' | 'foot' | 'footLayers'>

export function* layers(plate: Plate, printer: LayerSettings) {
  const outer = seamWalls()
  const seams = Array.from(plate.cells(), seamWalls)
  const count = 1 + roundEven((3.85 - printer.firstHeight) / printer.height)
  for (let index = 0; index < count; index++) {
    const z = +(printer.firstHeight + index * printer.height).toFixed(5)
    const height = index ? printer.height : printer.firstHeight
    const chamfer = Math.max(0, z - height / 2 - 2.5)
    const face = FACE - chamfer
    const springWidth = chamfer < 0.5 ? Math.max(0.6, SPRING_WIDTH - chamfer / 2) : 0
    // Shrink the exposed edges without moving the rib and rail contacts.
    const foot = springWidth ? printer.foot * Math.max(0, 1 - index / printer.footLayers) : 0
    const loss = height * (1 - Math.PI / 4)
    const pitch = face <= 1 ? face - loss : (face - springWidth - loss / 2) / 2
    const paths = [...rim(plate, pitch, loss, outer.next().value!, foot), ...frame(plate, pitch, pitch + loss, index)]
    if (face > 1) {
      const walls = seams.map(socket => socket.next().value!)
      paths.push(...sockets(plate, pitch, loss, face - foot, springWidth - foot, walls))
    }
    yield { z, height, paths }
  }
}

export function skirt([width, depth]: Point) {
  return contour(width, depth, Array<Side>(4).fill([-2.4, 0.75]), 0, FLAT, 'skirt')
}
