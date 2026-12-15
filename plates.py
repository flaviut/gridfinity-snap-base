"""Generate Gridfinity click plates for the 0.6 mm Klipper PETG profile."""

import math
import random
import sys
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple

PITCH = 42
CORNER = 17  # Corner centers are 4 mm from the grid lines.
SPRING = 0.55
PAD_WIDTH = 1.0
SHARED_FLOW = 1.03
POCKET_FILL = 0.80
SEAM_SEED = random.getrandbits(64)  # Share seam positions across this run's exports.
FILAMENT_AREA = math.pi * (1.75 / 2) ** 2


class Printer(NamedTuple):
    bed: int
    start: str
    retract: float
    flow: float
    max_flow: float
    wall_speed: float
    inner_speed: float
    min_layer_time: float

    def fits(self, cols, rows):
        return max(cols, rows) * PITCH + 6 <= self.bed  # Include the skirt.


ENDER = Printer(350, 'PRINT_START EXTRUDER=255 BED=80', 0.6, 1, 10, 30, 30, 8)
OPENQ1 = Printer(245, 'PRINT_START BED=80 HOTEND=245 CHAMBER=0', 0.1, 0.96, 20, 200, 300, 10)

# Z, socket face inset, spring width, enclosed junction area per quadrant (mm²).
# Areas exclude the swept bead footprints. The last two layers have no backing.
LAYERS = [
    (0.2, 2.15, 0.8, 1.0633),
    (0.6, 2.15, 0.8, 1.0184),
    (1.0, 2.15, 0.8, 1.0184),
    (1.4, 2.15, 0.8, 1.0184),
    (1.8, 2.15, 0.8, 1.0184),
    (2.2, 2.15, 0.8, 1.0184),
    (2.5, 2.15, 0.8, 1.0392),
    (2.8, 2.0, 0.7, 0.9769),
    (3.05, 1.725, 0.6, 0.7922),
    (3.30, 1.475, 0, 1.2136),
    (3.575, 1.0, 0, 0),
    (3.85, 0.90, 0, 0),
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


def outline(cols, rows, edge):
    def stretch(value, count):
        offset = math.copysign((count - 1) * PITCH / 2, value) if value else 0
        return value + offset

    return [(stretch(x, cols), stretch(y, rows)) for x, y in loop(edge)]


def rib_pair(count, pitch, width, ends):
    # Widen the pair in motion, keeping the two beads in contact through the taper.
    wide = pitch + PAD_WIDTH - width
    half = count * PITCH / 2
    ramp = [(2 + i / 2, (wide + (pitch - wide) * i / 4) / 2) for i in range(5)]
    taper = [PAD_WIDTH + (width - PAD_WIDTH) * (i + 0.5) / 4 for i in range(4)]

    points = [(-half + ends[0] + wide / 2, wide / 2)]
    widths = []
    for i in range(count):
        left = i * PITCH - half
        points.extend((left + x, y) for x, y in ramp)
        points.extend((left + PITCH - x, y) for x, y in reversed(ramp))
        widths.extend([PAD_WIDTH, *taper, width, *taper[::-1]])

    points.append((half - ends[1] - wide / 2, wide / 2))
    widths.append(PAD_WIDTH)

    yield widths, points
    yield widths[::-1], [(x, -y) for x, y in reversed(points)]


def frame(cols, rows, pitch, width, quarter, rim_wall):
    # Alternate which pair runs through each junction. The other pair ends
    # against it so the nozzle never prints the crossing twice.
    if quarter % 2:
        cols, rows = rows, cols

    def place(points):
        return [turn(p, quarter) for p in points]

    rim = place(outline(cols, rows, 21 - pitch / 2))
    start = (rim_wall - quarter) % 4 * ((len(rim) - 1) // 4)
    yield uniform('rim', width, rim[start:] + rim[1:start + 1])
    for j in range(1, rows):
        y = (j - rows / 2) * PITCH
        for widths, path in rib_pair(cols, pitch, width, (pitch, pitch)):
            yield 'rib', widths, place([(u, y + v) for u, v in path])

    wide = pitch + PAD_WIDTH - width
    for i in range(1, cols):
        x = (i - cols / 2) * PITCH
        for j in range(rows):
            y = (j - (rows - 1) / 2) * PITCH
            ends = (pitch if j == 0 else wide, pitch if j == rows - 1 else wide)
            for widths, path in rib_pair(1, pitch, width, ends):
                yield 'rib', widths, place([(x - v, y + u) for u, v in path])


def seam_walls(rng):
    # Visit all four walls before reshuffling, without repeating across batches.
    previous = None
    while True:
        walls = rng.sample(range(4), 4)
        if walls[0] == previous:
            continue
        yield from walls
        previous = walls[-1]


def layout(cols, rows, path, walls):
    kind, widths, points = path
    # Keep backing and spring seams on opposite rigid midpoints.
    offset = 2 if kind == 'rail' else 0
    rotations = [[turn(p, q + offset) for p in points] for q in range(4)]
    for j in range(rows):
        for i in range(cols):
            col = cols - 1 - i if j % 2 else i
            x = PITCH * (col - (cols - 1) / 2)
            y = PITCH * (j - (rows - 1) / 2)
            rotated = rotations[walls[j * cols + col]]
            yield kind, widths, [(x + u, y + v) for u, v in rotated]


def pockets(cols, rows, area):
    # One stationary deposit in each enclosed quadrant of a four-way junction.
    diameter = 2 * math.sqrt(area * POCKET_FILL / math.pi)
    for j in range(1, rows):
        y = (j - rows / 2) * PITCH
        for i in range(1, cols):
            x = (i - cols / 2) * PITCH
            for q in range(4):
                u, v = turn((1.36, 1.36), q)
                yield 'pocket', [diameter], [(x + u, y + v)]


def layers(cols, rows):
    rng = random.Random(SEAM_SEED)
    rim = seam_walls(rng)
    sockets = [seam_walls(rng) for _ in range(cols * rows)]
    previous = 0
    for index, (z, face, spring_width, area) in enumerate(LAYERS):
        height = round(z - previous, 3)
        loss = height * (1 - math.pi / 4)
        pitch = face - loss if face <= 1 else (face - spring_width - loss / 2) / 2
        width = pitch + loss

        paths = list(frame(cols, rows, pitch, width, index, next(rim)))
        walls = [next(socket) for socket in sockets]
        if face > 1:
            edge = 21 - 1.5 * pitch
            rail = backing(edge, width, loss) if spring_width else uniform('rail', width, loop(edge))
            paths.extend(layout(cols, rows, rail, walls))
            paths.extend(pockets(cols, rows, area))

        if spring_width:
            points = loop(21 - face + spring_width / 2, spring())
            paths.extend(layout(cols, rows, uniform('spring', spring_width, points), walls))
        yield z, height, paths
        previous = z


def feed(path, height, printer):
    kind, widths, _ = path
    if kind == 'pocket':
        return 120

    # Limit the whole path by its widest bead so the nozzle never surges at a spring.
    area = (max(widths) - height * (1 - math.pi / 4)) * height
    multiplier = SHARED_FLOW if kind in ('rib', 'rail') else 1
    limit = printer.max_flow / (area * printer.flow * multiplier)
    speed = printer.inner_speed if kind in ('rib', 'rail') else printer.wall_speed
    return int(60 * min(speed, limit * 0.995))


def layer_feeds(paths, z, height, printer):
    feeds = [feed(path, height, printer) for path in paths]
    if z == height:
        return [min(1200, f) for f in feeds]

    # Travel and acceleration add time, so extrusion time is a lower bound.
    seconds = sum(60 * math.dist(a, b) / f for (_, _, points), f in zip(paths, feeds)
                  for a, b in pairwise(points))
    scale = min(1, seconds / printer.min_layer_time)
    return [int(f * scale) for f in feeds]


def extrusion(path, height, bounds, printer):
    kind, widths, points = path
    if kind == 'pocket':
        volume = math.pi * (widths[0] / 2) ** 2 * height
        yield f'G1 E{volume * printer.flow / FILAMENT_AREA:.6f} F120'
        return

    loss = height * (1 - math.pi / 4)
    center = printer.bed / 2

    previous = None
    for (a, b), width in zip(pairwise(points), widths, strict=True):
        if width != previous:
            yield f';WIDTH:{width:.4f}'
            previous = width

        # Keep extra material off exterior walls and the flexible loops.
        shared = kind == 'rib' or (kind == 'rail' and all(
            abs(u + v) / 2 < limit for u, v, limit in zip(a, b, bounds)
        ))
        flow = printer.flow * (SHARED_FLOW if shared else 1)
        area = height * (width - loss)
        e = math.dist(a, b) * area * flow / FILAMENT_AREA
        yield f'G1 X{center+b[0]:.3f} Y{center+b[1]:.3f} E{e:.6f}'


def gcode(cols, rows, printer=ENDER):
    if not printer.fits(cols, rows):
        raise ValueError('Plate and skirt exceed the printer bed.')

    center = printer.bed / 2
    roles = {'skirt': 'Skirt', 'spring': 'Outer wall'}
    yield '; Gridfinity click plate | 0.6 mm nozzle | 1.75 mm PETG'
    yield printer.start
    yield 'G21\nG90\nM83\nM106 S0\nG92 E0'
    yield f'G1 E-{printer.retract} F1500'
    bounds = [(n - 1) * PITCH / 2 + CORNER for n in (cols, rows)]
    for z, height, paths in layers(cols, rows):
        yield f';LAYER_CHANGE\n;Z:{z}\n;HEIGHT:{height}'
        if z == 0.2:
            paths.insert(0, uniform('skirt', 0.75, outline(cols, rows, 23.4)))
        if z == 1.4:
            yield 'M106 S51'
        feeds = layer_feeds(paths, z, height, printer)
        for path, speed in zip(paths, feeds, strict=True):
            kind, _, points = path
            x, y = points[0]
            yield f";TYPE:{roles.get(kind, 'Inner wall')}\n;{kind}"
            yield f'G1 Z{z + 0.2:.3f} F900'
            yield f'G1 X{center+x:.3f} Y{center+y:.3f} F12000'
            yield f'G1 Z{z:.3f} F900\nG1 E{printer.retract} F1500'
            if kind != 'pocket':
                yield f'G1 F{speed}'
            yield from extrusion(path, height, bounds, printer)
            yield f'G1 E-{printer.retract} F1500'
    yield 'M106 S0\nPRINT_END'


def preview(cols, rows):
    colors = {'spring': '#ed6c38', 'rail': '#287f91', 'rim': '#287f91', 'rib': '#15465a'}
    w, h = cols * PITCH + 4, rows * PITCH + 4
    yield f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w*10}" height="{h*10}">'
    yield f'<rect width="{w}" height="{h}" fill="#faf9f5"/>'
    yield f'<g transform="translate({w/2} {h/2}) scale(1 -1)" fill="none" stroke-linecap="round" stroke-linejoin="round">'
    _, _, paths = next(layers(cols, rows))
    for kind, widths, points in paths:
        if kind == 'pocket':
            x, y = points[0]
            yield f'<circle cx="{x}" cy="{y}" r="{widths[0]/2:.4f}" fill="#dba143"/>'
            continue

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

    size = f'{cols}x{rows}'
    Path(f'plate-{size}.svg').write_text('\n'.join(preview(cols, rows)) + '\n')
    for name, printer in [('plate', ENDER), ('OpenQ1', OPENQ1)]:
        if printer.fits(cols, rows):
            Path(f'{name}-{size}.gcode').write_text('\n'.join(gcode(cols, rows, printer)) + '\n')
