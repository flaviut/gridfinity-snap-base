"""Generate Gridfinity click plates using a sliced OrcaSlicer reference."""

import argparse
import math
import random
import re
from functools import cache
from itertools import accumulate, pairwise
from pathlib import Path

from orca import Printer

PITCH = 42
RADIUS = 4
SPRING = 0.55
PAD_WIDTH = 1.0
SHARED_FLOW = 1.03
POCKET_FILL = 0.80
SEAM_SEED = random.getrandbits(64)


class Axis:
    def __init__(self, sizes):
        sizes = list(sizes)
        self.length = sum(sizes)
        if not sizes or any(not 0 < size <= PITCH for size in sizes):
            raise ValueError('Cell dimensions must be in (0, 42] mm.')
        if any(size != PITCH for size in sizes[1:-1]):
            raise ValueError('Only outside cells can be partial.')

        # A socket needs two corner radii. Smaller margins join the rim instead.
        self.low = sizes.pop(0) if sizes[0] <= 2 * RADIUS + 0.1 else 0
        self.high = sizes.pop() if sizes and sizes[-1] <= 2 * RADIUS + 0.1 else 0
        if not sizes:
            raise ValueError('No room for a socket on this axis.')
        self.offset = (self.low - self.high) / 2
        self.half = sum(sizes) / 2
        self.edges = list(accumulate(sizes, initial=-self.half))
        self.spans = list(pairwise(self.edges))


class Plate:
    def __init__(self, widths, depths):
        self.widths, self.depths = widths, depths
        self.x = Axis(widths)
        self.y = Axis(depths)
        self.size = self.x.length, self.y.length
        self.offset = self.x.offset, self.y.offset
        self.bounds = self.x.half - RADIUS, self.y.half - RADIUS

    def cells(self):
        for j, (bottom, top) in enumerate(self.y.spans):
            spans = self.x.spans if j % 2 == 0 else reversed(self.x.spans)
            for left, right in spans:
                yield (left + right) / 2, (bottom + top) / 2, round(right - left, 6), round(top - bottom, 6)


def turn(point, quarter):
    x, y = point
    return ((x, y), (-y, x), (-x, -y), (y, -x))[quarter % 4]


def uniform(kind, width, points):
    return kind, [width] * (len(points) - 1), points


def seam_walls(rng):
    # Visit all four walls before reshuffling, without repeating across batches.
    previous = None
    while True:
        walls = rng.sample(range(4), 4)
        if walls[0] == previous:
            continue
        yield from walls
        previous = walls[-1]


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


BUMP = spring()


def slots(x, y, w, h):
    # Retain the half-cell nearest the full grid on each shortened axis.
    if min(w, h) < PITCH / 2:
        return ((),) * 4

    def centers(position, size):
        if size == PITCH:
            return (-10.5, 10.5)
        return (-math.copysign(size / 2 - 10.5, position),)

    xs, ys = centers(x, w), centers(y, h)
    return (xs if h == PITCH or y > 0 else (),
            ys if w == PITCH or x < 0 else (),
            tuple(-v for v in reversed(xs)) if h == PITCH or y < 0 else (),
            tuple(-v for v in reversed(ys)) if w == PITCH or x > 0 else ())


def contour(w, h, sides, seam, bumps=((),) * 4, role='rim', loss=0):
    # Walk the four walls in their own coordinates. Never stretch a spring or arc.
    points, widths = [], []
    for q, centers in enumerate(bumps):
        a, b = (w / 2, h / 2) if q % 2 == 0 else (h / 2, w / 2)
        inset, width = sides[q]
        next_inset, next_width = sides[(q + 1) % 4]
        straight = []
        if role == 'rail':
            for c in centers:
                straight.extend([(c - 6, 0, width), (c - 5, -loss / 2, width - loss),
                                 (c + 5, -loss / 2, width - loss), (c + 6, 0, width)])
        else:
            straight = [(c + u, v, width) for c in centers for u, v in BUMP]

        # On short sides the midpoint can be flexible. Use the rigid corner instead.
        rigid = all(abs(c) > 6.5 for c in centers)
        if rigid:
            straight.append((0, 0, width))
        for s, delta, bead in sorted(straight):
            if q == seam and s == 0 and rigid:
                start = len(points)
            points.append(turn((s, -b + inset + delta), q))
            widths.append(bead)

        if q == seam and not rigid:
            start = len(points) + 8
        for i in range(17):
            angle = math.pi * i / 32
            u = a - RADIUS + (RADIUS - next_inset) * math.sin(angle)
            v = -b + RADIUS - (RADIUS - inset) * math.cos(angle)
            points.append(turn((u, v), q))
            widths.append(width + (next_width - width) * i / 16)

    points = points[start:] + points[:start + 1]
    widths = widths[start:] + widths[:start + 1]
    return role, [(a + b) / 2 for a, b in pairwise(widths)], points


def rim(plate, pitch, loss, seam, foot):
    x, y = plate.x, plate.y
    sides, strips = [], []
    for q, extra in enumerate((y.low, x.high, y.high, x.low)):
        # Share sub-cell margins between the perimeter and parallel solid passes.
        span = pitch + extra - foot
        count = math.ceil(span / (PAD_WIDTH - loss) - 1e-9)
        step = span / count
        sides.append((pitch - step / 2, step + loss))
        a, b = (x.half, y.half) if q % 2 == 0 else (y.half, x.half)
        for i in range(1, count):
            v = -b + pitch - (i + 0.5) * step
            u = (a - RADIUS) * (-1) ** i
            strips.append(uniform('rim', step + loss, [turn((-u, v), q), turn((u, v), q)]))
    yield contour(2 * x.half, 2 * y.half, sides, seam)
    yield from strips


def rib_pair(edges, pitch, width, ends):
    # Widen the pair in motion, keeping the two beads in contact through the taper.
    wide = pitch + PAD_WIDTH - width
    ramp = [(2 + i / 2, (wide + (pitch - wide) * i / 4) / 2) for i in range(5)]
    taper = [PAD_WIDTH + (width - PAD_WIDTH) * (i + 0.5) / 4 for i in range(4)]
    points = [(edges[0] + ends[0] + wide / 2, wide / 2)]
    widths = []
    for left, right in pairwise(edges):
        points.extend((left + x, y) for x, y in ramp)
        points.extend((right - x, y) for x, y in reversed(ramp))
        widths.extend([PAD_WIDTH, *taper, width, *taper[::-1]])
    points.append((edges[-1] - ends[1] - wide / 2, wide / 2))
    widths.append(PAD_WIDTH)
    yield widths, points
    yield widths[::-1], [(x, -y) for x, y in reversed(points)]


def frame(plate, pitch, width, index):
    # Alternate which pair runs through each junction without double-printing it.
    x, y = (plate.x, plate.y) if index % 2 == 0 else (plate.y, plate.x)

    def place(u, v):
        return (u, v) if index % 2 == 0 else (v, u)

    for row in y.edges[1:-1]:
        for widths, path in rib_pair(x.edges, pitch, width, (pitch, pitch)):
            yield 'rib', widths, [place(u, row + v) for u, v in path]

    wide = pitch + PAD_WIDTH - width
    for col in x.edges[1:-1]:
        for j, span in enumerate(y.spans):
            ends = (pitch if j == 0 else wide, pitch if j == len(y.spans) - 1 else wide)
            for widths, path in rib_pair(span, pitch, width, ends):
                yield 'rib', widths, [place(col - v, u) for u, v in path]


@cache
def pocket_area(pitch, loss):
    # Integrate the gap between a tapered rib and the round socket, plus the
    # space left by the round end of the perpendicular rib. Units are mm².
    radius = RADIUS - pitch + loss / 2
    pad = PAD_WIDTH - loss / 2
    area = 0
    for i in range(200):
        t = (i + 0.5) / 200
        x = RADIUS * t
        arc = RADIUS - math.sqrt(max(0, radius**2 - (RADIUS - x)**2))
        rib = pad - (PAD_WIDTH - pitch - loss) * max(0, (x - 2) / 2)
        area += 2 * RADIUS * max(0, min(x, arc) - rib)
        dx = t * pad - (PAD_WIDTH - loss) / 2
        cap = math.sqrt(max(0, (PAD_WIDTH / 2)**2 - dx**2))
        area += pad * max(0, PAD_WIDTH / 2 - loss - cap)
    return area / 200


def pockets(plate, pitch, loss):
    diameter = 2 * math.sqrt(pocket_area(pitch, loss) * POCKET_FILL / math.pi)
    for y in plate.y.edges[1:-1]:
        for x in plate.x.edges[1:-1]:
            for q in range(4):
                u, v = turn((1.36, 1.36), q)
                yield 'pocket', [diameter], [(x + u, y + v)]


def sockets(plate, pitch, loss, face, spring_width, walls):
    rails, loops = [], []
    for (x, y, w, h), wall in zip(plate.cells(), walls, strict=True):
        bumps = slots(x, y, w, h) if spring_width else ((),) * 4
        inset = 1.5 * pitch + (loss / 2 if spring_width else 0)
        width = pitch + loss + (loss if spring_width else 0)
        rail = contour(w, h, [(inset, width)] * 4, (wall + 2) % 4, bumps, 'rail', loss)
        rails.append(translate(rail, x, y))
        if spring_width:
            side = (face - spring_width / 2, spring_width)
            role = 'spring' if any(bumps) else 'filler'
            loops.append(translate(contour(w, h, [side] * 4, wall, bumps, role), x, y))
    yield from rails
    yield from pockets(plate, pitch, loss)
    yield from loops


def translate(path, x, y):
    kind, widths, points = path
    return kind, widths, [(x + u, y + v) for u, v in points]


def layers(plate, printer):
    rng = random.Random(SEAM_SEED)
    outer = seam_walls(rng)
    seams = [seam_walls(rng) for _ in plate.cells()]
    # Round the top surface to the nearest whole layer as in the reference slice.
    count = 1 + round((3.85 - printer.first_height) / printer.height)
    for index in range(count):
        z = round(printer.first_height + index * printer.height, 5)
        height = printer.height if index else printer.first_height
        chamfer = max(0, z - height / 2 - 2.5)
        face = 2.15 - chamfer
        spring_width = max(0.6, 0.8 - chamfer / 2) if chamfer < 0.5 else 0
        # Recede both exposed edges while keeping the rib and rail contacts fixed.
        foot = printer.foot * max(0, 1 - index / printer.foot_layers)
        if not spring_width:
            foot = 0
        loss = height * (1 - math.pi / 4)
        pitch = face - loss if face <= 1 else (face - spring_width - loss / 2) / 2
        width = pitch + loss

        paths = list(rim(plate, pitch, loss, next(outer), foot))
        paths.extend(frame(plate, pitch, width, index))
        if face > 1:
            walls = [next(socket) for socket in seams]
            paths.extend(sockets(plate, pitch, loss, face - foot, spring_width - foot, walls))
        yield z, height, paths


def skirt(size):
    return contour(*size, [(-2.4, 0.75)] * 4, 0, role='skirt')


def path_flow(kind, printer, index):
    if kind in ('spring', 'filler', 'rim'):
        flow = printer.outer_flow
    elif kind in ('rail', 'rib'):
        flow = printer.inner_flow
    else:
        flow = 1
    return printer.flow * flow * (printer.first_flow if not index else 1)


def layer_feeds(paths, index, height, printer):
    # Keep each extrusion continuous at one speed, including its widest pad.
    feeds = []
    seconds = 0
    for kind, widths, points in paths:
        if kind == 'pocket':
            feeds.append(min(120, int(60 * printer.max_flow / printer.filament_area)))
            continue
        area = (max(widths) - height * (1 - math.pi / 4)) * height
        inner = kind in ('rib', 'rail')
        flow = path_flow(kind, printer, index) * (SHARED_FLOW if inner else 1)
        limit = printer.max_flow / (area * flow)
        speed = printer.inner_speed if inner else printer.wall_speed
        if not index:
            speed = printer.first_speed
        feed = int(60 * min(speed, limit * 0.995))
        feeds.append(feed)
        seconds += sum(math.dist(a, b) for a, b in pairwise(points)) * 60 / feed

    # Only slow the model, never the stationary deposits.
    if index and seconds < printer.min_layer_time:
        scale = seconds / printer.min_layer_time
        for i, (kind, _, _) in enumerate(paths):
            if kind != 'pocket':
                feeds[i] = min(feeds[i], max(int(60 * printer.min_speed), int(feeds[i] * scale)))
    return feeds, seconds


def extrusion(path, height, index, bounds, origin, printer):
    kind, widths, points = path
    ratio = path_flow(kind, printer, index) / printer.filament_area
    if kind == 'pocket':
        volume = math.pi * (widths[0] / 2) ** 2 * height
        yield f'G1 E{volume * ratio:.6f}'
        return

    loss = height * (1 - math.pi / 4)
    previous = None
    for (a, b), width in zip(pairwise(points), widths, strict=True):
        if width != previous:
            yield f';WIDTH:{width:.4f}'
            previous = width
        shared = kind == 'rib' or (kind == 'rail' and all(
            abs(u + v) / 2 < limit for u, v, limit in zip(a, b, bounds)
        ))
        area = height * (width - loss)
        e = math.dist(a, b) * area * ratio * (SHARED_FLOW if shared else 1)
        yield f'G1 X{origin[0]+b[0]:.3f} Y{origin[1]+b[1]:.3f} E{e:.6f}'


def gcode(plate, printer):
    yield from bed_gcode([(plate, 0, 0)], printer)


def bed_gcode(placements, printer):
    width = max(x + plate.size[0] for plate, x, y in placements)
    depth = max(y + plate.size[1] for plate, x, y in placements)
    if any(size > limit for size, limit in zip((width, depth), printer.bed.usable)):
        raise ValueError('Plate and skirt exceed the usable print bed.')
    cx, cy = printer.bed.center
    origins = []
    for plate, x, y in placements:
        w, h = plate.size
        dx, dy = plate.offset
        origins.append((cx + x + (w - width) / 2 + dx, cy + y + (h - depth) / 2 + dy))
    roles = {'skirt': 'Skirt', 'spring': 'Outer wall', 'rim': 'Outer wall', 'filler': 'Outer wall'}
    yield f'; Gridfinity click plate | {printer.name} | {printer.material}'
    yield f'; Elephant foot: {printer.foot:g} mm over {printer.foot_layers:g} layers'
    yield printer.start
    yield 'G21\nG90\nM83\nG92 E0'
    retract = f'G1 E-{printer.retract:g} F{60 * printer.retract_speed:g}'
    if printer.retract:
        yield retract
    stacks = [layers(plate, printer) for plate, _, _ in placements]
    for index, layer in enumerate(zip(*stacks, strict=True)):
        z, height, _ = layer[0]
        yield f';LAYER_CHANGE\n;Z:{z}\n;HEIGHT:{height}'
        yield from printer.layer_commands
        # One skirt and one cooling budget for the entire bed.
        paths, locations = [], []
        if not index:
            paths.append(skirt((width, depth)))
            locations.append((printer.bed.center, None))
        for (_, _, part), origin, (plate, _, _) in zip(layer, origins, placements, strict=True):
            paths.extend(part)
            locations.extend([(origin, plate.bounds)] * len(part))
        if index == 1 and printer.second_layer:
            yield printer.second_layer
        feeds, seconds = layer_feeds(paths, index, height, printer)
        yield f'M106 S{printer.fan(index, seconds)}'
        travel = printer.travel if index else printer.first_travel
        for path, feed, (origin, bounds) in zip(paths, feeds, locations, strict=True):
            kind, _, points = path
            x, y = points[0]
            yield f";TYPE:{roles.get(kind, 'Inner wall')}\n;{kind}"
            if printer.travel_accel:
                yield f'M204 S{printer.travel_accel:g}'
            yield f'G1 Z{z + printer.hop:.3f} F{60 * printer.z_speed:g}'
            yield f'G1 X{origin[0]+x:.3f} Y{origin[1]+y:.3f} F{60 * travel:g}'
            if printer.hop:
                yield f'G1 Z{z:.3f} F{60 * printer.z_speed:g}'
            accel = printer.inner_accel if kind in ('rail', 'rib') else printer.wall_accel
            if not index:
                accel = printer.first_accel
            if accel:
                yield f'M204 S{accel:g}'
            if printer.retract:
                yield f'G1 E{printer.retract:g} F{60 * printer.prime_speed:g}'
            yield f'G1 F{feed}'
            yield from extrusion(path, height, index, bounds, origin, printer)
            if printer.retract:
                yield retract
    yield printer.end


def drawing(plate, printer):
    colors = {'spring': '#ed6c38', 'rail': '#287f91', 'rim': '#287f91',
              'rib': '#15465a', 'filler': '#287f91'}
    _, _, paths = next(layers(plate, printer))
    dx, dy = plate.offset
    yield f'<g transform="translate({dx} {dy})" fill="none" stroke-linecap="round" stroke-linejoin="round">'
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
    yield '</g>'


def preview(plate, printer):
    w, h = (s + 4 for s in plate.size)
    yield f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w*10}" height="{h*10}">'
    yield f'<rect width="{w}" height="{h}" fill="#faf9f5"/>'
    yield f'<g transform="translate({w/2} {h/2}) scale(1 -1)">'
    yield from drawing(plate, printer)
    yield '</g></svg>'


def reference(path, elephant_foot=None):
    if not path:
        matches = list(Path().glob('slicer-reference*.gcode'))
        if len(matches) != 1:
            raise ValueError('Specify one OrcaSlicer export with --reference FILE.gcode.')
        path = matches[0]
    return Printer(path, elephant_foot)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cols', type=int, nargs='?', default=2)
    parser.add_argument('rows', type=int, nargs='?', default=2)
    parser.add_argument('--reference', type=Path)
    parser.add_argument('--elephant-foot', type=float, help='Override reference compensation in mm')
    args = parser.parse_args()
    try:
        printer = reference(args.reference, args.elephant_foot)
        size = f'{args.cols}x{args.rows}'
        plate = Plate([PITCH] * args.cols, [PITCH] * args.rows)
        name = re.sub(r'[^\w-]', '', printer.name.split()[0])
        Path(f'{name}-{size}.gcode').write_text('\n'.join(gcode(plate, printer)) + '\n')
        Path(f'plate-{size}.svg').write_text('\n'.join(preview(plate, printer)) + '\n')
    except (KeyError, ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
