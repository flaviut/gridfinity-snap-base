import type { Point, Printer } from './orca'
import { PITCH, Plate, springMarks } from './plates'

const GAP = 3
const sum = (sizes: number[]) => sizes.reduce((total, size) => total + size, 0)

type Fill = 'left' | 'right' | 'top' | 'bottom' | 'both'
export type Settings = {
  width: number
  depth: number
  widthFill: 'left' | 'right' | 'both'
  depthFill: 'top' | 'bottom' | 'both'
}
type Tile = { x: number; y: number; job: number; rotation: 0 | 180 }
type Position = [x: number, y: number, right: number, top: number]
type Placement = { job: number; angle: 0 | 90; x: number; y: number }

type Partition = { plan: number[][]; squares: number; unique: number }

function splitAxis(length: number, limit: number, alignment: Fill) {
  length = +length.toFixed(6)
  const count = Math.floor(length / PITCH)
  const extra = length % PITCH
  const low = alignment === 'both' ? extra / 2 : alignment === 'left' || alignment === 'bottom' ? extra : 0
  const high = extra - low

  // Split between whole cells and keep each filler on its edge plate.
  const best: Partition[] = [{ plan: [], squares: 0, unique: 0 }]
  for (let stop = 1; stop <= count; stop++) {
    let winner: Partition | undefined
    for (let start = stop - 1; start >= 0; start--) {
      const span = Array<number>(stop - start).fill(PITCH)
      if (!start && low) span.unshift(low)
      if (stop === count && high) span.push(high)
      const size = sum(span)
      if (size > limit) break

      const plan = [...best[start].plan, span]
      const squares = best[start].squares + size ** 2
      if (winner && (plan.length > winner.plan.length || (plan.length === winner.plan.length && squares > winner.squares))) continue

      // For a fixed part count, minimizing the squares balances their sizes.
      const unique = new Set(plan.map(span => span.join())).size
      if (winner && plan.length === winner.plan.length && squares === winner.squares && unique >= winner.unique) continue
      winner = { plan, squares, unique }
    }
    if (!winner) throw new Error('The bed cannot fit a full cell with its edge filler.')
    best.push(winner)
  }
  return best[count].plan
}

function plan(columns: number[][], rows: number[][]) {
  const jobs: Plate[] = []
  const keys = new Map<string, number>()
  const tiles: Tile[] = []
  let y = 0
  for (const depths of rows.toReversed()) {
    let x = 0
    for (const widths of columns) {
      const key = JSON.stringify([widths, depths])
      const opposite = JSON.stringify([widths.toReversed(), depths.toReversed()])
      let job = keys.get(key)
      let rotation: Tile['rotation'] = 0
      if (job === undefined) {
        job = keys.get(opposite)
        if (job !== undefined) rotation = 180
      }
      if (job === undefined) {
        job = jobs.length
        jobs.push(new Plate(widths, depths))
        keys.set(key, job)
      }
      tiles.push({ x, y, job, rotation })
      x += jobs[job].size[0]
    }
    y += sum(depths)
  }
  return { jobs, tiles }
}

function position([w, h]: Point, usable: Point, occupied: Position[]) {
  // Try the bottom-left corners formed by already placed parts.
  const xs = [...new Set([0, ...occupied.map(([, , right]) => right + GAP)])].sort((a, b) => a - b)
  const ys = [...new Set([0, ...occupied.map(([, , , top]) => top + GAP)])].sort((a, b) => a - b)
  const rotations = [[0, w, h], [90, h, w]] as const
  for (const y of ys) {
    for (const x of xs) {
      for (const [angle, width, depth] of rotations) {
        if (x + width > usable[0] || y + depth > usable[1]) continue
        if (occupied.some(([left, bottom, right, top]) => x < right + GAP && x + width + GAP > left &&
                                                         y < top + GAP && y + depth + GAP > bottom)) continue
        return { angle, x, y, right: x + width, top: y + depth }
      }
    }
  }
}

function pack(jobs: Plate[], tiles: Tile[], usable: Point) {
  const area = (job: number) => jobs[job].size[0] * jobs[job].size[1]
  let pending = tiles.map(tile => tile.job).sort((a, b) => area(b) - area(a))
  const beds = new Map<string, { placements: Placement[]; copies: number }>()
  while (pending.length) {
    const placements: Placement[] = []
    const occupied: Position[] = []
    const remaining: number[] = []
    for (const job of pending) {
      const fit = position(jobs[job].size, usable, occupied)
      if (!fit) {
        remaining.push(job)
        continue
      }
      const { angle, x, y, right, top } = fit
      occupied.push([x, y, right, top])
      placements.push({ job, angle, x, y })
    }
    if (!placements.length) throw new Error('Plate exceeds the usable print bed.')
    const key = JSON.stringify(placements)
    const existing = beds.get(key)
    if (existing) existing.copies++
    else beds.set(key, { placements, copies: 1 })
    pending = remaining
  }
  return [...beds.values()].map(({ copies, placements }) => ({
    copies,
    placements: placements.map(position => {
      const original = jobs[position.job]
      const plate = position.angle ? new Plate(original.depths.toReversed(), original.widths) : original
      return { ...position, plate }
    }),
  }))
}

export function buildProject(settings: Settings, printer?: Printer) {
  const { width, depth, widthFill, depthFill } = settings
  if (![width, depth].every(length => length >= PITCH && length <= 2000)) {
    throw new Error('Use drawer dimensions from 42 to 2,000 mm.')
  }
  const [bedX, bedY] = printer?.bed.usable ?? [Infinity, Infinity]
  const columns = splitAxis(width, bedX, widthFill)
  const rows = splitAxis(depth, bedY, depthFill)
  const { jobs, tiles } = plan(columns, rows)
  const beds = printer ? pack(jobs, tiles, printer.bed.usable) : []
  return { size: [width, depth] as Point, jobs, tiles, beds, printer }
}

export type Project = ReturnType<typeof buildProject>

export const jobName = (job: number) => String(job + 1).padStart(2, '0')

export function drawing(project: Project) {
  const { size: [width, depth], jobs, tiles, printer } = project
  const colors = ['#b2cad2', '#e0bb9f', '#b7cbb3', '#d1bdd6']
  const fontSize = Math.max(8, Math.max(width, depth) / 38)
  const lines = [`<svg xmlns="http://www.w3.org/2000/svg" viewBox="-1 -1 ${width + 2} ${depth + 2}" width="${width + 2}" height="${depth + 2}">`,
    `<rect width="${width}" height="${depth}" fill="#f8f5ed" stroke="#51473b"/>`]
  for (const { x, y, job, rotation } of tiles) {
    const plate = jobs[job]
    const [w, h] = plate.size
    const [dx, dy] = plate.offset
    const color = colors[job % colors.length]
    lines.push(`<g transform="translate(${x + w / 2} ${y + h / 2})">`,
      `<rect x="${-w / 2}" y="${-h / 2}" width="${w}" height="${h}" fill="${color}" stroke="#343941" stroke-width=".8"/>`,
      `<g transform="rotate(${rotation}) scale(1 -1) translate(${dx} ${dy})">`)
    const springs: string[] = []
    let label: Point = [0, 0]
    let closest = Infinity
    for (const cell of plate.cells()) {
      const [u, v, a, b] = cell
      lines.push(`<rect x="${u - a / 2 + 2}" y="${v - b / 2 + 2}" width="${a - 4}" height="${b - 4}" rx="2.5" fill="${a === PITCH && b === PITCH ? '#f8f5ed' : '#e9e2d6'}"/>`)
      for (const points of springMarks(cell)) {
        springs.push(`M${points.map(([x, y]) => `${x.toFixed(2)} ${y.toFixed(2)}`).join(' ')}`)
      }
      const distance = Math.hypot(u + dx, v + dy)
      if (a === PITCH && b === PITCH && distance < closest) {
        closest = distance
        label = [u + dx, v + dy]
      }
    }
    if (springs.length) {
      lines.push(`<path d="${springs.join(' ')}" fill="none" stroke="${color}" stroke-width="2.5" stroke-linecap="round"/>`)
    }
    lines.push('</g>')
    if (printer) {
      const [u, v] = rotation ? [-label[0], label[1]] : [label[0], -label[1]]
      const text = jobName(job) + (rotation ? ' · 180°' : '')
      lines.push(`<text x="${u}" y="${v}" dy=".35em" text-anchor="middle" fill="#1b2830" font-family="sans-serif" font-size="${fontSize}" font-weight="bold">${text}</text>`)
    }
    lines.push('</g>')
  }
  lines.push('</svg>')
  return lines.join('\n')
}
