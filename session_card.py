"""Shared amber visual language for Telegram cards, rendered locally with Pillow."""
import io
from PIL import Image, ImageDraw, ImageFont

AMBER, CREAM, MUTED = '#efb34e', '#fff2d8', '#b9b3a5'


def text(draw, xy, value, size=26, color=CREAM, width=None):
    value = str(value).replace('\n', ' ')
    font = ImageFont.load_default(size=size)
    if width:
        while value and draw.textlength(value, font=font) > width:
            value = value[:-2] + '…' if len(value) > 2 else ''
    draw.text(xy, value, font=font, fill=color)


def frame(subtitle, height=1000):
    image = Image.new('RGB', (900, height), '#0e1214')
    d = ImageDraw.Draw(image)
    # Subtle warm header gradient, restrained borders, generous spacing.
    for y in range(220):
        t = 1 - y / 220
        d.line((0, y, 900, y), fill=(int(20+24*t), int(24+12*t), int(25+2*t)))
    d.rounded_rectangle((40, 44, 124, 128), radius=24, fill='#2e2b23', outline='#6c5330')
    d.rounded_rectangle((61, 68, 99, 109), radius=6, fill=AMBER)
    d.arc((91, 77, 114, 101), 270, 90, fill=AMBER, width=5)
    d.rounded_rectangle((58, 61, 102, 78), radius=6, fill=CREAM)
    for x in (71, 81, 91):
        d.line((x, 84, x, 101), fill='#6c5330', width=2)
    text(d, (150, 48), 'COUNTBEER', 40, AMBER)
    text(d, (152, 102), subtitle, 23, MUTED, 680)
    d.line((40, 162, 860, 162), fill='#423a2d')
    return image, d


def progress(d, x, y, width, count, target):
    d.rounded_rectangle((x, y, x+width, y+12), radius=6, fill='#303333')
    filled = max(0, min(width, int(width * count / max(1, target))))
    if filled:
        d.rounded_rectangle((x, y, x+filled, y+12), radius=min(6, filled//2), fill=AMBER)


def encode(image):
    output = io.BytesIO()
    image.save(output, format='PNG')
    output.seek(0)
    output.name = 'countbeer.png'
    return output


def session_card(s):
    modes = {'shared':'SHARED COUNTDOWN', 'race':'FIRST TO X', 'battle':'TEAM BATTLE'}
    image, d = frame('GROUP SESSIONS  /  ' + modes[s['mode']])
    label = ('LOBBY · OPEN TO EVERYONE' if s['mode']!='battle' else 'LOBBY · JOIN BELOW') if s['status'] == 'lobby' else (
        'FINAL · ADMIN CONFIRMED' if s['status'] == 'ended' and s['winner'] and s.get('result_confirmed') else
        'CORRECTED · NEEDS CONFIRMATION' if s['status'] == 'ended' and not s.get('result_confirmed') else
        'SESSION ENDED' if s['status'] == 'ended' else
        'RESULT AWAITING CONFIRMATION' if s['winner'] else 'LIVE SESSION')
    text(d, (44, 192), label, 22, AMBER)
    if s['mode'] == 'shared':
        text(d, (44, 245), max(0, s['target']-s['total']), 100, CREAM)
        text(d, (46, 365), 'remaining in the shared count', 27, MUTED)
        progress(d, 44, 420, 812, s['total'], s['target'])
        text(d, (44, 455), f"{s['total']:,} recorded / {s['target']:,} target", 26, AMBER)
    else:
        text(d, (44, 245), f"{s['target']:,}", 100, CREAM)
        text(d, (46, 365), 'recorded beers per ' + ('team' if s['mode']=='battle' else 'participant'), 27, MUTED)
        text(d, (44, 430), f"{s['members']} participants   /   {s['total']:,} recorded", 25, AMBER)
    text(d, (44, 516), 'TEAMS' if s['mode']=='battle' else 'PARTICIPANTS', 21, MUTED)
    rows = s['rows'][:4]
    if not rows:
        text(d, (44, 585), 'Everyone in the group is included.' if s['mode']!='battle' else 'Your session starts with a team.', 31)
        text(d, (44, 637), ('Admin: tap Start. Then log beers to appear.' if s['status']=='lobby' else 'Log beers to appear in the standings.') if s['mode']!='battle'
             else 'Tap Join below, then ask an admin to start.', 25, MUTED)
    for i, (name, count) in enumerate(rows):
        y = 560 + i*76
        d.rounded_rectangle((40,y,860,y+64), radius=14, fill='#1d2325')
        text(d, (58,y+16), f'{i+1:02}', 22, AMBER)
        text(d, (110,y+14), name, 27, CREAM, 560)
        text(d, (720,y+14), count, 27, AMBER, 125)
        if s['mode'] == 'battle':
            progress(d, 110, y+51, 570, count, s['target'])
    if len(s['rows']) > 4:
        text(d, (44, 874), f"+ {len(s['rows'])-4} more participants", 21, MUTED)
    if s['winner']:
        text(d, (44, 915), ('Confirmed: ' if s['status']=='ended' and s.get('result_confirmed') else 'Pending: ') + s['winner'], 25, AMBER, 812)
    else:
        text(d, (44, 915), 'Actual records. No timer. Corrections stay in sync.', 23, MUTED)
    return encode(image)
