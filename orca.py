"""Read machine and material settings from an OrcaSlicer reference export."""

import math
import re
from typing import NamedTuple


class Bed(NamedTuple):
    left: float
    bottom: float
    right: float
    top: float

    @property
    def center(self):
        return (self.left + self.right) / 2, (self.bottom + self.top) / 2

    @property
    def usable(self):
        # Reserve 3 mm per edge for the generator's single priming loop.
        return self.right - self.left - 6, self.top - self.bottom - 6


def _points(text):
    return [tuple(map(float, pair.split('x'))) for pair in text.split(',') if pair]


def _bed(settings):
    points = _points(settings['printable_area'])
    xs, ys = zip(*points)
    if len(set(points)) != 4 or len(set(xs)) != 2 or len(set(ys)) != 2:
        raise ValueError('Expected a rectangular print bed.')
    bed = Bed(min(xs), min(ys), max(xs), max(ys))

    # Keep a single rectangular region clear of edge keep-outs and purge strips.
    exclusions = _points(settings.get('bed_exclude_area', ''))
    if exclusions == [(0, 0)]:
        return bed
    if len(exclusions) % 4 == 1 and exclusions[-1] in exclusions[:-1]:
        exclusions.pop()
    if len(exclusions) % 4:
        raise ValueError('Expected rectangular bed exclusions.')
    for i in range(0, len(exclusions), 4):
        xs, ys = zip(*exclusions[i:i + 4])
        x, y, u, v = bed
        if max(xs) <= x or min(xs) >= u or max(ys) <= y or min(ys) >= v:
            continue
        options = [Bed(x, y, min(xs), v), Bed(max(xs), y, u, v),
                   Bed(x, y, u, min(ys)), Bed(x, max(ys), u, v)]
        bed = max(options, key=lambda r: math.prod(r.usable))
    return bed


def _commands(block):
    for line in block.splitlines():
        code = line.partition(';')[0].strip()
        if code and not code.startswith(('EXCLUDE_OBJECT_', 'M73 ')):
            yield code


def _section(text, begin, end):
    _, found, rest = text.partition(begin)
    body, closed, _ = rest.partition(end)
    if not found or not closed:
        raise ValueError(f'Missing OrcaSlicer block: {begin}')
    return body


class Printer:
    def __init__(self, reference, elephant_foot=None):
        text = reference.read_text(encoding='utf-8-sig')
        config = _section(text, '; CONFIG_BLOCK_START', '; CONFIG_BLOCK_END')
        data = dict(re.findall(r'^; (\w+) = (.*)$', config, re.MULTILINE))
        job = _section(text, '; EXECUTABLE_BLOCK_START', '; EXECUTABLE_BLOCK_END')
        pieces = job.split(';LAYER_CHANGE')
        if len(pieces) < 3 or ';TYPE:Custom' not in pieces[-1]:
            raise ValueError('Expected a sliced OrcaSlicer reference with start and end code.')
        self.start = '\n'.join(_commands(pieces[0]))
        tail, _, end = pieces[-1].rpartition(';TYPE:Custom')
        fans = [s for s in _commands(tail.split(';WIPE_END')[-1]) if s.startswith(('M106 ', 'M107'))]
        self.end = '\n'.join([*fans, *_commands(end)])
        if not self.end or 'M83' not in self.start.splitlines() or data['use_relative_e_distances'] != '1':
            raise ValueError('Use relative extrusion (M83) and a machine end sequence.')
        if data['gcode_flavor'] != 'klipper' or data['use_firmware_retraction'] != '0':
            raise ValueError('Use a Klipper reference with slicer-controlled retraction.')
        if set(re.findall(r'^T(\d+)\b', job, re.MULTILINE)) - {'0'}:
            raise ValueError('Slice with a single filament in slot 1.')

        def number(key):
            value = float(data[key].split(',')[0])
            if not math.isfinite(value):
                raise ValueError(f'Invalid {key}')
            return value

        def override(key):
            name = 'filament_' + key
            return number(name) if data.get(name, 'nil').split(',')[0] != 'nil' else number(key)

        def speed(key, base):
            value = data[key]
            return float(value[:-1]) * base / 100 if value.endswith('%') else number(key)

        self.name = data['printer_settings_id']
        self.bed = _bed(data)
        self.nozzle = number('nozzle_diameter')
        if self.nozzle != 0.6:
            raise ValueError('The current spring and rail geometry requires a 0.6 mm nozzle.')
        self.material = data['filament_type'].split(';')[0]
        self.filament_area = math.pi * (number('filament_diameter') / 2) ** 2
        self.flow = number('filament_flow_ratio') * number('print_flow_ratio')
        self.first_flow = number('first_layer_flow_ratio')
        self.outer_flow = number('outer_wall_flow_ratio')
        self.inner_flow = number('inner_wall_flow_ratio')
        self.max_flow = number('filament_max_volumetric_speed')
        self.wall_speed = number('outer_wall_speed')
        self.inner_speed = number('inner_wall_speed')
        self.first_speed = speed('initial_layer_speed', self.wall_speed)
        self.travel = number('travel_speed')
        self.first_travel = speed('initial_layer_travel_speed', self.travel)
        self.z_speed = number('travel_speed_z') or number('machine_max_speed_z')
        self.hop = override('z_hop')
        self.retract = override('retraction_length')
        self.retract_speed = override('retraction_speed')
        self.prime_speed = override('deretraction_speed') or self.retract_speed
        self.first_accel = number('initial_layer_acceleration')
        self.wall_accel = speed('outer_wall_acceleration', number('default_acceleration'))
        self.inner_accel = speed('inner_wall_acceleration', number('default_acceleration'))
        self.travel_accel = speed('travel_acceleration', number('default_acceleration'))
        self.cooling = number('slow_down_layer_time')
        self.min_layer_time = self.cooling if number('slow_down_for_layer_cooling') else 0
        self.min_speed = number('slow_down_min_speed')
        self.fan_time = number('fan_cooling_layer_time')
        self.fan_min = number('fan_min_speed')
        self.fan_max = number('fan_max_speed')
        self.fan_delay = number('close_fan_the_first_x_layers')
        self.first_height = number('initial_layer_print_height')
        self.height = number('layer_height')
        self.foot = number('elefant_foot_compensation') if elephant_foot is None else elephant_foot
        self.foot_layers = number('elefant_foot_compensation_layers')
        if not 0 <= self.foot <= 0.3 or not self.foot_layers.is_integer() or self.foot_layers < 1:
            raise ValueError('Use 0–0.3 mm elephant foot compensation over at least one layer.')
        self.second_layer = '\n'.join(c for c in _commands(pieces[2]) if c.startswith(('M104 ', 'M140 ')))
        self.layer_commands = tuple(c for c in _commands(pieces[1].split(';TYPE:')[0])
                                    if c in ('LOG_Z', 'G92 E0'))
        if not 0 < min(self.height, self.first_height) <= max(self.height, self.first_height) <= 0.4:
            raise ValueError('Use layer heights up to 0.4 mm.')
        if min(self.max_flow, self.flow, self.wall_speed, self.inner_speed, self.travel,
               self.first_speed, self.first_travel, self.z_speed, self.filament_area) <= 0:
            raise ValueError('Reference needs explicit positive speeds and a volumetric limit.')

    def fan(self, layer, seconds):
        if layer < self.fan_delay:
            return 0
        span = max(0.001, self.fan_time - self.cooling)
        fraction = max(0, min(1, (self.fan_time - seconds) / span))
        return round(255 * (self.fan_min + fraction * (self.fan_max - self.fan_min)) / 100)
