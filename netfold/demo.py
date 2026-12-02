"""Clearly marked procedural photographs of an illustrated paper cube net."""
from datetime import datetime, timezone
from io import BytesIO
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .frame import from_upload
from .paper import CELLS, default_faces

TRAINING_SOURCE = 'Synthetic rigid paper shell, six printed 18 mm square faces'
TRAINING_LABEL = 'N-01 · Synthetic paper shell'


def encoded(image):
    buffer = BytesIO()
    image.save(buffer, format='PNG')
    return buffer.getvalue()


def original_photo():
    image = Image.new('RGB', (520, 500), (245, 242, 231))
    draw = ImageDraw.Draw(image)
    colours = [(235, 120, 95), (80, 150, 190), (220, 183, 70), (95, 170, 120), (170, 120, 185), (160, 180, 190)]
    for (name, x, y), colour in zip(CELLS, colours):
        left, top = 70+90*x, 65+90*y
        draw.rectangle((left, top, left+90, top+90), fill=colour, outline=(24, 30, 35), width=2)
        draw.line((left+15, top+62, left+45, top+20, left+75, top+62), fill=(25, 35, 45), width=4)
        draw.line((left+45, top+20, left+45, top+72), fill=(25, 35, 45), width=3)
        draw.text((left+12, top+72), name, fill=(20, 20, 20))
    draw.text((20, 12), 'SYNTHETIC PAPER NET   0.2 mm / original pixel', fill=(20, 30, 45))
    draw.text((20, 468), 'SYNTHETIC N-01   SIX 18 mm PANELS   PRINTED FRONT', fill=(20, 30, 45))
    for x in range(390, 491, 10):
        draw.line((x, 430, x, 443), fill='black', width=1)
    draw.line((390, 437, 490, 437), fill='black')
    draw.text((390, 448), '20 mm', fill='black')
    return image


def survey_frames():
    raw = original_photo()
    support = Image.new('L', raw.size, 255)
    shared = {'captured_at': datetime(2026, 12, 2, tzinfo=timezone.utc).isoformat(),
              'mm_per_pixel': .2, 'orientation': 'upright', 'light_mode': 'reflected',
              'specimen_kind': 'paper_net', 'specimen_part': 'front',
              'instrument': 'Procedural orthographic teaching camera',
              'notes': 'Synthetic paper shell. User-marked vertices are physical sheet coordinates.'}
    first = from_upload(encoded(raw), shared | {'name': 'N-01 · Original printed paper net'}, encoded(support),
                        source_name='SYNTHETIC-N01-net.png', support_name='SYNTHETIC-N01-support.png', synthetic=True)
    from .projection import render_shell
    _, arrays, _ = render_shell(first, {})
    rgb = np.stack([arrays['paper_red'], arrays['paper_green'], arrays['paper_blue']], axis=-1)
    witness = Image.fromarray(rgb.astype(np.uint8))
    second = from_upload(encoded(witness), shared | {'name': 'N-01 · Independent synthetic formed view',
                          'specimen_kind': 'folded_view', 'specimen_part': 'formed'}, encoded(support),
                         source_name='SYNTHETIC-N01-formed.png', support_name='SYNTHETIC-N01-formed-support.png', synthetic=True)
    missing = support.copy()
    ImageDraw.Draw(missing).rectangle((175, 188, 210, 210), fill=0)
    third = from_upload(encoded(raw), shared | {'name': 'N-01 · Net with independent missing camera strip'}, encoded(missing),
                        source_name='SYNTHETIC-N01-net-repeat.png', support_name='SYNTHETIC-N01-incomplete-support.png', synthetic=True)
    return [first, second, third]
