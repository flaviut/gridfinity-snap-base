import { Zip, ZipDeflate, strToU8 } from 'fflate'
import { drawing, jobName, type Project } from './drawer'
import { bedGcode } from './gcode'

const sizeName = (size: number[]) => size.map(length => +length.toPrecision(6)).join('x')

export function archive(project: Project) {
  const { printer, beds, size } = project
  if (!printer) throw new Error('Choose an OrcaSlicer reference G-code file.')

  const chunks: Uint8Array[] = []
  let length = 0
  const zip = new Zip((error, chunk) => {
    if (error) throw error
    chunks.push(chunk)
    length += chunk.length
  })
  const svg = new ZipDeflate('assembly.svg')
  zip.add(svg)
  svg.push(strToU8(drawing(project)), true)
  for (const bed of beds) {
    const labels = bed.placements.map(({ job, angle, plate }) =>
      `${jobName(job)}-${sizeName(plate.size)}mm${angle ? '-rot90' : ''}`)
    const file = new ZipDeflate(`${labels.join('+')}-print-${bed.copies}x.gcode`)
    zip.add(file)
    // Compress incrementally instead of storing every bed’s uncompressed G-code.
    let block = ''
    for (const line of bedGcode(bed.placements, printer)) {
      block += line + '\n'
      if (block.length < 65536) continue
      file.push(strToU8(block))
      block = ''
    }
    file.push(strToU8(block), true)
  }
  zip.end()

  const bytes = new Uint8Array(length)
  let offset = 0
  for (const chunk of chunks) {
    bytes.set(chunk, offset)
    offset += chunk.length
  }
  const name = printer.name.trim().split(/\s+/)[0].replace(/[^\p{L}\p{N}_-]/gu, '') || 'Gridfinity'
  return { name: `${name}-drawer-${sizeName(size)}.zip`, bytes }
}
