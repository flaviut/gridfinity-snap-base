export type Point = [number, number]
type Bed = [left: number, bottom: number, right: number, top: number]

function points(text: string): Point[] {
  return text.split(',').filter(Boolean).map(pair => {
    const parts = pair.split('x')
    const [x, y] = parts.map(Number)
    if (parts.length !== 2 || parts.some(value => !value.trim()) || !Number.isFinite(x) || !Number.isFinite(y)) {
      throw new Error('Invalid print bed coordinates.')
    }
    return [x, y]
  })
}

function bounds(points: Point[]): Bed {
  const xs = [...new Set(points.map(([x]) => x))].sort((a, b) => a - b)
  const ys = [...new Set(points.map(([, y]) => y))].sort((a, b) => a - b)
  if (xs.length !== 2 || ys.length !== 2 || new Set(points.map(point => point.join('x'))).size !== 4) {
    throw new Error('Expected a rectangular print bed and rectangular exclusions.')
  }
  return [xs[0], ys[0], xs[1], ys[1]]
}

function usable([left, bottom, right, top]: Bed): Point {
  // Leave 3 mm on each side for the skirt.
  return [right - left - 6, top - bottom - 6]
}

function readBed(area: string, excluded: string) {
  let bed = bounds(points(area))
  const keepouts = points(excluded)
  if (keepouts.length === 1 && keepouts[0].every(value => value === 0)) keepouts.pop()
  if (keepouts.length % 4 === 1 && keepouts.slice(0, -1).some(point => point.join() === keepouts.at(-1)?.join())) {
    keepouts.pop()
  }
  if (keepouts.length % 4) throw new Error('Expected rectangular bed exclusions.')
  const areaOf = (box: Bed) => {
    const [w, h] = usable(box)
    return Math.max(0, w) * Math.max(0, h)
  }
  for (let i = 0; i < keepouts.length; i += 4) {
    const [a, b, c, d] = bounds(keepouts.slice(i, i + 4))
    const [x, y, u, v] = bed
    if (c <= x || a >= u || d <= y || b >= v) continue

    const options: Bed[] = [[x, y, a, v], [c, y, u, v], [x, y, u, b], [x, d, u, v]]
    bed = options.reduce((best, box) => areaOf(box) > areaOf(best) ? box : best)
  }
  const [x, y, u, v] = bed
  return { usable: usable(bed), center: [(x + u) / 2, (y + v) / 2] as Point }
}

function section(text: string, begin: string, end: string) {
  const start = text.indexOf(begin)
  const stop = text.indexOf(end, start + begin.length)
  if (start < 0 || stop < 0) throw new Error(`Missing OrcaSlicer block: ${begin}`)
  return text.slice(start + begin.length, stop)
}

function commands(block: string) {
  return block.split('\n').map(line => line.split(';', 1)[0].trim())
    .filter(line => line && !line.startsWith('EXCLUDE_OBJECT_') && !line.startsWith('M73 '))
}

export function roundEven(value: number) {
  const floor = Math.floor(value)
  return value - floor === 0.5 ? floor + (floor % 2) : Math.round(value)
}

export class Printer {
  readonly start
  readonly end
  readonly name
  readonly bed
  readonly material
  readonly density
  readonly filamentArea
  readonly flow
  readonly firstFlow
  readonly outerFlow
  readonly innerFlow
  readonly maxFlow
  readonly wallSpeed
  readonly innerSpeed
  readonly firstSpeed
  readonly travel
  readonly firstTravel
  readonly zSpeed
  readonly hop
  readonly retract
  readonly retractSpeed
  readonly primeSpeed
  readonly firstAccel
  readonly wallAccel
  readonly innerAccel
  readonly travelAccel
  readonly minLayerTime
  readonly minSpeed
  readonly firstHeight
  readonly height
  readonly foot
  readonly footLayers
  readonly secondLayer
  readonly layerCommands
  private readonly cooling
  private readonly fanTime
  private readonly fanMin
  private readonly fanMax
  private readonly fanDelay

  constructor(text: string) {
    text = text.replace(/\r\n?/g, '\n')
    const config = section(text, '; CONFIG_BLOCK_START', '; CONFIG_BLOCK_END')
    const data = new Map(Array.from(config.matchAll(/^; (\w+) = (.*)$/gm), ([, key, value]) => [key, value]))
    const setting = (key: string) => {
      const value = data.get(key)
      if (value === undefined) throw new Error(`Missing OrcaSlicer setting: ${key}`)
      return value
    }
    const number = (key: string) => {
      const raw = setting(key).split(',')[0].trim()
      const value = Number(raw)
      if (!raw || !Number.isFinite(value)) throw new Error(`Invalid OrcaSlicer setting: ${key}`)
      return value
    }
    const override = (key: string) => {
      const name = `filament_${key}`
      return (data.get(name) ?? 'nil').split(',')[0] === 'nil' ? number(key) : number(name)
    }
    const speed = (key: string, base: number) => {
      const raw = setting(key)
      if (!raw.endsWith('%')) return number(key)
      const value = Number(raw.slice(0, -1).trim())
      if (raw.length === 1 || !Number.isFinite(value)) throw new Error(`Invalid OrcaSlicer setting: ${key}`)
      return value * base / 100
    }

    const job = section(text, '; EXECUTABLE_BLOCK_START', '; EXECUTABLE_BLOCK_END')
    const pieces = job.split(';LAYER_CHANGE')
    const last = pieces.at(-1)!
    const end = last.lastIndexOf(';TYPE:Custom')
    if (pieces.length < 3 || end < 0) throw new Error('Expected a sliced OrcaSlicer reference with start and end code.')
    const start = commands(pieces[0])
    const tail = last.slice(0, end).split(';WIPE_END').at(-1)!
    const fans = commands(tail).filter(line => line.startsWith('M106 ') || line.startsWith('M107'))
    this.start = start.join('\n')
    this.end = [...fans, ...commands(last.slice(end))].join('\n')
    if (!this.end || !start.includes('M83') || setting('use_relative_e_distances') !== '1') {
      throw new Error('Use relative extrusion (M83) and a machine end sequence.')
    }
    if (setting('gcode_flavor') !== 'klipper' || setting('use_firmware_retraction') !== '0') {
      throw new Error('Use a Klipper reference with slicer-controlled retraction.')
    }
    if (Array.from(job.matchAll(/^T(\d+)\b/gm)).some(([, slot]) => slot !== '0')) {
      throw new Error('Slice with a single filament in slot 1.')
    }
    if (number('nozzle_diameter') !== 0.6) throw new Error('Use a reference sliced for a 0.6 mm nozzle.')

    this.name = setting('printer_settings_id')
    this.bed = readBed(setting('printable_area'), data.get('bed_exclude_area') ?? '')
    this.material = setting('filament_type').split(';')[0]
    this.density = number('filament_density')
    this.filamentArea = Math.PI * (number('filament_diameter') / 2) ** 2
    this.flow = number('filament_flow_ratio') * number('print_flow_ratio')
    this.firstFlow = number('first_layer_flow_ratio')
    this.outerFlow = number('outer_wall_flow_ratio')
    this.innerFlow = number('inner_wall_flow_ratio')
    this.maxFlow = number('filament_max_volumetric_speed')
    this.wallSpeed = number('outer_wall_speed')
    this.innerSpeed = number('inner_wall_speed')
    this.firstSpeed = speed('initial_layer_speed', this.wallSpeed)
    this.travel = number('travel_speed')
    this.firstTravel = speed('initial_layer_travel_speed', this.travel)
    this.zSpeed = number('travel_speed_z') || number('machine_max_speed_z')
    this.hop = override('z_hop')
    this.retract = override('retraction_length')
    this.retractSpeed = override('retraction_speed')
    this.primeSpeed = override('deretraction_speed') || this.retractSpeed
    this.firstAccel = number('initial_layer_acceleration')
    const accel = number('default_acceleration')
    this.wallAccel = speed('outer_wall_acceleration', accel)
    this.innerAccel = speed('inner_wall_acceleration', accel)
    this.travelAccel = speed('travel_acceleration', accel)
    this.cooling = number('slow_down_layer_time')
    this.minLayerTime = number('slow_down_for_layer_cooling') ? this.cooling : 0
    this.minSpeed = number('slow_down_min_speed')
    this.fanTime = number('fan_cooling_layer_time')
    this.fanMin = number('fan_min_speed')
    this.fanMax = number('fan_max_speed')
    this.fanDelay = number('close_fan_the_first_x_layers')
    this.firstHeight = number('initial_layer_print_height')
    this.height = number('layer_height')
    this.foot = number('elefant_foot_compensation')
    this.footLayers = number('elefant_foot_compensation_layers')
    if (!(0 <= this.foot && this.foot <= 0.3) || !Number.isInteger(this.footLayers) || this.footLayers < 1) {
      throw new Error('Use 0–0.3 mm elephant foot compensation over at least one layer.')
    }
    this.secondLayer = commands(pieces[2]).filter(line => line.startsWith('M104 ') || line.startsWith('M140 ')).join('\n')
    this.layerCommands = commands(pieces[1].split(';TYPE:', 1)[0]).filter(line => line === 'LOG_Z' || line === 'G92 E0')
    if (Math.min(this.height, this.firstHeight) <= 0 || Math.max(this.height, this.firstHeight) > 0.4) {
      throw new Error('Use layer heights up to 0.4 mm.')
    }
    if (Math.min(this.maxFlow, this.flow, this.wallSpeed, this.innerSpeed, this.travel,
                 this.firstSpeed, this.firstTravel, this.zSpeed, this.filamentArea) <= 0) {
      throw new Error('Reference needs explicit positive speeds and a volumetric limit.')
    }
  }

  fan(layer: number, seconds: number) {
    if (layer < this.fanDelay) return 0
    const span = Math.max(0.001, this.fanTime - this.cooling)
    const fraction = Math.max(0, Math.min(1, (this.fanTime - seconds) / span))
    return roundEven(255 * (this.fanMin + fraction * (this.fanMax - this.fanMin)) / 100)
  }
}
