"""Split a drawer measured in millimetres into printable Gridfinity plates."""

import argparse
import math
import re
from collections import Counter
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from plates import PITCH, Plate, bed_gcode, drawing, reference

GAP = 3  # mm between parts inside the shared skirt


def split_axis(length, limit, alignment):
    if not math.isfinite(length) or length < PITCH:
        raise ValueError('Each drawer axis must fit at least one 42 mm cell after clearance.')
    count, extra = divmod(round(length, 6), PITCH)
    low = extra / 2 if alignment == 'both' else extra if alignment in ('left', 'bottom') else 0
    high = extra - low
    cells = (PITCH,) * int(count)

    # Partition only whole cells. A filler always travels with its adjacent cell.
    best = {0: (0, 0, ())}
    for stop in range(1, len(cells) + 1):
        candidates = []
        for start in range(stop - 1, -1, -1):
            span = cells[start:stop]
            if not start and low:
                span = (low,) + span
            if stop == len(cells) and high:
                span += (high,)
            size = sum(span)
            if size > limit:
                break
            pieces, squares, plan = best[start]
            candidates.append((pieces + 1, squares + size**2, plan + (span,)))
        if not candidates:
            raise ValueError('The bed cannot fit a full cell with its edge filler.')
        # For fixed length and part count, minimizing squares minimizes variance.
        best[stop] = min(candidates, key=lambda c: (c[0], c[1], len(set(c[2]))))
    return best[len(cells)][2]


def plan(columns, rows):
    jobs, tiles = {}, []
    top = 0
    for depths in reversed(rows):
        left = 0
        for widths in columns:
            key = widths, depths
            opposite = widths[::-1], depths[::-1]
            rotation = 0
            if key not in jobs and opposite in jobs:
                key = opposite
                rotation = 180
            if key not in jobs:
                jobs[key] = len(jobs) + 1
            tiles.append((left, top, jobs[key], rotation))
            left += sum(widths)
        top += sum(depths)
    return {i: Plate(*key) for key, i in jobs.items()}, tiles


def positions(size, usable, occupied):
    # Try the bottom-left corners formed by already placed parts.
    xs = {0, *(right + GAP for _, _, right, _ in occupied)}
    ys = {0, *(top + GAP for _, _, _, top in occupied)}
    w, h = size
    for angle, a, b in ((0, w, h), (90, h, w)):
        for y in ys:
            for x in xs:
                if x + a > usable[0] or y + b > usable[1]:
                    continue
                if any(x < right + GAP and x + a + GAP > left and
                       y < top + GAP and y + b + GAP > bottom
                       for left, bottom, right, top in occupied):
                    continue
                yield y, x, angle, x + a, y + b


def pack(jobs, tiles, usable):
    pending = sorted((i for _, _, i, _ in tiles), key=lambda i: math.prod(jobs[i].size), reverse=True)
    while pending:
        bed, occupied, remaining = [], [], []
        for i in pending:
            fit = min(positions(jobs[i].size, usable, occupied), default=None)
            if not fit:
                remaining.append(i)
                continue
            y, x, angle, right, top = fit
            occupied.append((x, y, right, top))
            bed.append((i, angle, x, y))
        if not bed:
            raise ValueError('Plate exceeds the usable print bed.')
        yield tuple(bed)
        pending = remaining


def assembly(size, jobs, tiles, printer):
    width, depth = size
    yield f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-2 -2 {width+4} {depth+4}" width="{width*3}" height="{depth*3}">'
    yield '<rect x="-2" y="-2" width="100%" height="100%" fill="#faf9f5"/>'
    for i, plate in jobs.items():
        yield f'<defs><g id="job{i}">'
        yield from drawing(plate, printer)
        yield '</g></defs>'
    for left, top, i, rotation in tiles:
        w, h = jobs[i].size
        yield f'<g transform="translate({left+w/2} {top+h/2})">'
        yield f'<use href="#job{i}" transform="rotate({rotation}) scale(1 -1)"/>'
        yield f'<rect x="{-w/2}" y="{-h/2}" width="{w}" height="{h}" fill="none" stroke="#272938" stroke-width="0.5" stroke-dasharray="3 2"/>'
        # Label an open socket so the number doesn't cover a spring or plate seam.
        dx, dy = jobs[i].offset
        centers = [(x + dx, y + dy) for x, y, a, b in jobs[i].cells() if a == b == PITCH]
        x, y = min(centers, key=lambda p: math.hypot(*p))
        if rotation:
            x, y = -x, -y
        label = f'{i:02}' + (' · 180°' if rotation else '')
        yield f'<text x="{x}" y="{3-y}" text-anchor="middle" font-family="sans-serif" font-size="7" font-weight="bold" fill="#152939">{label}</text></g>'
    yield '</svg>'


def export(args, printer):
    if not math.isfinite(args.clearance) or args.clearance < 0:
        raise ValueError('Clearance must be non-negative.')
    width, depth = args.width - 2 * args.clearance, args.depth - 2 * args.clearance
    bed_x, bed_y = printer.bed.usable
    columns = split_axis(width, bed_x, args.width_fill)
    rows = split_axis(depth, bed_y, args.depth_fill)
    jobs, tiles = plan(columns, rows)
    beds = Counter(pack(jobs, tiles, printer.bed.usable))
    name = re.sub(r'[^\w-]', '', printer.name.split()[0])
    stem = f'{name}-drawer-{width:g}x{depth:g}'
    svg = '\n'.join(assembly((width, depth), jobs, tiles, printer)) + '\n'
    Path(stem + '.svg').write_text(svg)
    with ZipFile(stem + '.zip', 'w', ZIP_DEFLATED) as archive:
        archive.writestr('assembly.svg', svg)
        for bed, copies in beds.items():
            placements, labels = [], []
            for i, angle, x, y in bed:
                plate = jobs[i]
                if angle:
                    plate = Plate(plate.depths[::-1], plate.widths)
                placements.append((plate, x, y))
                w, h = plate.size
                labels.append(f'{i:02}-{w:g}x{h:g}mm' + ('-rot90' if angle else ''))
            filename = f'{"+".join(labels)}-print-{copies}x.gcode'
            archive.writestr(filename, '\n'.join(bed_gcode(placements, printer)) + '\n')
    print(f'{stem}.zip: {len(tiles)} plates, {beds.total()} beds, {len(beds)} print files')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('width', type=float)
    parser.add_argument('depth', type=float)
    parser.add_argument('--reference', type=Path)
    parser.add_argument('--elephant-foot', type=float, help='Override reference compensation in mm')
    parser.add_argument('--width-fill', choices=('left', 'right', 'both'), default='both')
    parser.add_argument('--depth-fill', choices=('bottom', 'top', 'both'), default='top')
    parser.add_argument('--clearance', type=float, default=0, help='Clearance per drawer edge in mm')
    args = parser.parse_args()
    try:
        export(args, reference(args.reference, args.elephant_foot))
    except (ValueError, KeyError, OSError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
