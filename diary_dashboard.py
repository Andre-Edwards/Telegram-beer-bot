"""Render the personal diary as a Telegram photo card."""
import io
from PIL import Image, ImageDraw, ImageFont

TABS = ("overview", "history", "trends", "settings")


def diary_card(data, tab):
    image = Image.new("RGB", (900, 900), "#101416")
    draw = ImageDraw.Draw(image)
    amber, cream, muted = "#efa83d", "#fff0cf", "#c9bba4"

    def text(x, y, value, size=26, color=cream):
        draw.text((x, y), str(value), font=ImageFont.load_default(size=size), fill=color)

    draw.rounded_rectangle((24, 24, 876, 876), radius=32, fill="#191f22", outline="#59452d", width=2)
    draw.rounded_rectangle((60, 62, 118, 124), radius=9, fill=amber)
    draw.arc((104, 74, 145, 114), 270, 90, fill=amber, width=8)
    draw.rounded_rectangle((55, 54, 123, 78), radius=10, fill=cream)
    for x in (74, 88, 102):
        draw.line((x, 88, x, 112), fill="#59452d", width=3)
    text(162, 54, "COUNTBEER", 44, amber)
    text(164, 110, "Your personal beer diary", 24, muted)
    draw.line((60, 160, 840, 160), fill="#59452d", width=2)
    text(60, 186, tab.upper(), 30, amber)
    days = data["days"]
    if tab == "overview":
        for x, label, value in ((60, "LAST 24 HOURS", data["today"]),
                                (325, "7 CALENDAR DAYS", sum(n for _, n in days)),
                                (590, "ALL TIME", data["total"])):
            draw.rounded_rectangle((x, 248, x + 250, 390), radius=16, fill="#252b2e")
            text(x + 16, 269, label, 20, muted)
            text(x + 16, 308, value, 42, amber)
        text(60, 434, "Last seven days", 28)
        maximum = max(1, *(n for _, n in days))
        for i, (day, count) in enumerate(days):
            x = 78 + i * 110
            height = max(3, int(190 * count / maximum))
            draw.rounded_rectangle((x, 728 - height, x + 64, 728), radius=3, fill=amber)
            text(x, 728 - height - 32, count, 22)
            text(x - 4, 748, day.strftime("%a"), 22, muted)
    elif tab == "history":
        text(60, 240, "Daily history / last seven days", 26, muted)
        for i, (day, count) in enumerate(reversed(days)):
            y = 302 + i * 68
            text(60, y, day.strftime("%a, %d %b"), 28)
            text(700, y, count, 30, amber)
            draw.line((60, y + 49, 840, y + 49), fill="#303638")
    elif tab == "trends":
        active = sum(n > 0 for _, n in days)
        for y, label, value in ((280, "Days with records", active),
                                (410, "Days without records", len(days) - active)):
            text(60, y, label, 30)
            text(740, y - 10, value, 48, amber)
        text(60, 600, "A missing entry does not necessarily", 28, muted)
        text(60, 644, "mean no consumption.", 28, muted)
    else:
        for y, line in enumerate(("Records are personal to you in this chat.",
                                  "Daily history uses UTC calendar dates.",
                                  "Log: send '1 beer' or /beer 1.",
                                  "Undo asks before removing an entry.",
                                  "Refresh reloads your latest records.",
                                  "Photo help: send a photo captioned /scan.")):
            text(60, 280 + y * 76, line, 26, muted)
    text(60, 824, "THIS CHAT  /  UTC  /  Keep an accurate record", 21, muted)
    output = io.BytesIO()
    image.save(output, format="PNG")
    output.seek(0)
    output.name = "countbeer-diary.png"
    return output
