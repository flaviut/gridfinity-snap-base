"""Generate Gridfinity click plates for the 0.6 mm Klipper PETG profile."""

import math
import sys
from itertools import pairwise
from pathlib import Path

PITCH = 42
BED = 350
CORNER = 17  # Corner centers are 4 mm from the grid lines.
SPRING = 0.55
FILAMENT_AREA = math.pi * (1.75 / 2) ** 2

# Z, distance from grid line to socket face, spring width.
LAYERS = [
    (0.2, 2.15, 0.8),
    (0.6, 2.15, 0.8),
    (1.0, 2.15, 0.8),
    (1.4, 2.15, 0.8),
    (1.8, 2.15, 0.8),
    (2.2, 2.15, 0.8),
    (2.5, 2.15, 0.8),
    (2.8, 2.0, 0.7),
    (3.05, 1.725, 0.6),
    (3.30, 1.475, 0),
    (3.575, 1.0, 0),
    (3.85, 0.90, 0),
]


def spring():
    # Blend the plugin's 4 mm ramp into the flats with tangent parabolas.
    blend = 0.5
    slope = SPRING / (4 - 2 * blend)
    ramp = []
    for i in range(5):
        t = i / 4
        ramp.append((-6 + 2 * blend * t, slope * blend * t * t))
    ramp += [(-8 - x, SPRING - y) for x, y in reversed(ramp)]
    return ramp + [(-x, y) for x, y in reversed(ramp)]


def turn(point, quarter):
    x, y = point
    return ((x, y), (-y, x), (-x, -y), (y, -x))[quarter % 4]


def corner(edge):
    radius = edge - CORNER
    for i in range(17):
        angle = math.pi * i / 32
        yield CORNER + radius * math.sin(angle), -CORNER - radius * math.cos(angle)


def loop(edge, bumps=()):
    # Start halfway along a rigid anchor, not at a spring root.
    side = [(0, -edge)]
    side += [(10.5 + x, -edge + y) for x, y in bumps]
    side.extend(corner(edge))
    side += [turn((x - 10.5, -edge + y), 1) for x, y in bumps]
    return [turn(p, q) for q in range(4) for p in side] + [side[0]]


def backing(edge, width, loss):
    # Widen only toward the roots to bond the spring without filling its gap.
    offset = loss / 2
    ramps = [(-6, 0), (-5, -offset), (5, -offset), (6, 0)]
    points = loop(edge - offset, ramps)
    anchor = width + loss
    transition = width + offset
    span = [anchor, transition, width, transition]
    corner_steps = (len(points) - 1) // 4 - 2 * len(span)
    quarter = span + [anchor] * corner_steps + span[::-1]
    return 'rail', quarter * 4, points


def uniform(kind, width, points):
    return kind, [width] * (len(points) - 1), points


def cell(face, spring_width, height):
    # Two closed rails per socket give a shared 2.70 mm wall, including overlap.
    loss = height * (1 - math.pi / 4)
    if face <= 1:
        yield uniform('rail', face, loop(21 - (face - loss) / 2))
        return

    pitch = (face - spring_width - loss / 2) / 2
    width = pitch + loss
    yield uniform('rail', width, loop(21 - pitch / 2))
    edge = 21 - 1.5 * pitch
    if not spring_width:
        yield uniform('rail', width, loop(edge))
        return

    yield backing(edge, width, loss)
    yield uniform('spring', spring_width, loop(21 - face + spring_width / 2, spring()))


def layout(cols, rows, paths, quarter):
    # Move the seam between rigid midpoints on successive layers.
    paths = [(kind, widths, [turn(p, quarter) for p in points])
             for kind, widths, points in paths]
    for j in range(rows):
        for i in range(cols):
            col = cols - 1 - i if j % 2 else i
            x = BED / 2 + PITCH * (col - (cols - 1) / 2)
            y = BED / 2 + PITCH * (j - (rows - 1) / 2)
            for kind, widths, points in paths:
                yield kind, widths, [(x + u, y + v) for u, v in points]


def layers(cols, rows):
    previous = 0
    for index, (z, face, spring_width) in enumerate(LAYERS):
        height = round(z - previous, 3)
        paths = cell(face, spring_width, height)
        yield z, height, list(layout(cols, rows, paths, index))
        previous = z


def skirt(cols, rows):
    # Prime outside the plate before starting the first structural loop.
    def stretch(value, count):
        offset = math.copysign((count - 1) * PITCH / 2, value) if value else 0
        return BED / 2 + value + offset

    return [(stretch(x, cols), stretch(y, rows)) for x, y in loop(23.4)]


def extrusion(points, widths, height):
    previous = None
    for (a, b), width in zip(pairwise(points), widths, strict=True):
        if width != previous:
            yield f';WIDTH:{width:.4f}'
            previous = width
        area = height * (width - height * (1 - math.pi / 4))
        e = math.dist(a, b) * area / FILAMENT_AREA
        yield f'G1 X{b[0]:.3f} Y{b[1]:.3f} E{e:.6f}'


def gcode(cols, rows):
    yield '; Gridfinity click plate | 0.6 mm nozzle | 1.75 mm PETG'
    yield 'PRINT_START EXTRUDER=255 BED=80'
    yield 'G21\nG90\nM83\nM106 S0\nG92 E0'
    yield 'G1 E-0.6 F1500'
    for z, height, paths in layers(cols, rows):
        yield f';LAYER_CHANGE\n;Z:{z}\n;HEIGHT:{height}'
        if z == 0.2:
            paths.insert(0, uniform('skirt', 0.75, skirt(cols, rows)))
        if z == 1.4:
            yield 'M106 S51'
        for kind, widths, points in paths:
            x, y = points[0]
            yield f';{kind}'
            yield f'G1 Z{z + 0.2:.3f} F900'
            yield f'G1 X{x:.3f} Y{y:.3f} F12000'
            yield f'G1 Z{z:.3f} F900\nG1 E0.6 F1500'
            yield 'G1 F1200' if z == 0.2 else 'G1 F1800'
            yield from extrusion(points, widths, height)
            yield 'G1 E-0.6 F1500'
    yield 'M106 S0\nPRINT_END'


def preview(cols, rows):
    colors = {'spring': '#ed6c38', 'rail': '#287f91'}
    w, h = cols * PITCH + 4, rows * PITCH + 4
    yield f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w*10}" height="{h*10}">'
    yield f'<rect width="{w}" height="{h}" fill="#faf9f5"/>'
    yield f'<g transform="translate({(w-BED)/2} {(h+BED)/2}) scale(1 -1)" fill="none" stroke-linecap="round" stroke-linejoin="round">'
    _, _, paths = next(layers(cols, rows))
    for kind, widths, points in paths:
        start = 0
        for end in range(1, len(points)):
            if end < len(widths) and widths[end] == widths[start]:
                continue
            coords = ' '.join(f'{x:.3f},{y:.3f}' for x, y in points[start:end+1])
            yield f'<polyline points="{coords}" stroke="{colors[kind]}" stroke-width="{widths[start]:.4f}"/>'
            start = end
    yield '</g></svg>'


if __name__ == '__main__':
    cols, rows = map(int, sys.argv[1:] or (2, 2))
    if not (1 <= cols <= 8 and 1 <= rows <= 8):
        sys.exit('Expected 1–8 columns and rows for the 350 mm bed.')

    output = Path(f'plate-{cols}x{rows}')
    for suffix, generate in [('.svg', preview), ('.gcode', gcode)]:
        output.with_suffix(suffix).write_text('\n'.join(generate(cols, rows)) + '\n')
