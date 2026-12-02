"""程序化生成游戏封面 / 截图 / 头像 SVG（替代原站受版权保护的美术素材）。"""
import random
from xml.sax.saxutils import escape

SIZES = {
    "header": (460, 215),
    "capsule": (231, 87),
    "main": (616, 353),
    "vertical": (300, 450),
    "shot": (1280, 720),
    "tile": (330, 186),
}


def _scene(rng, w, h, hue, tags, uid):
    """根据标签挑一种场景风格，返回 SVG 片段。"""
    h2 = (hue + rng.choice([30, 140, 200])) % 360
    parts = [
        '<defs><linearGradient id="bg{u}" x1="0" y1="0" x2="0.3" y2="1">'
        '<stop offset="0" stop-color="hsl({a},60%,{l1}%)"/><stop offset="1" stop-color="hsl({b},55%,{l2}%)"/>'
        '</linearGradient><radialGradient id="glow{u}"><stop offset="0" stop-color="hsl({b},90%,75%)" stop-opacity=".9"/>'
        '<stop offset="1" stop-color="hsl({b},90%,60%)" stop-opacity="0"/></radialGradient></defs>'
        '<rect width="{w}" height="{h}" fill="url(#bg{u})"/>'.format(
            u=uid, a=hue, b=h2, w=w, h=h,
            l1=8 if "恐怖" in tags else 22, l2=4 if "恐怖" in tags else 48)
    ]
    space = any(t in tags for t in ("太空", "科幻", "赛博朋克"))
    if space or "恐怖" in tags:
        for _ in range(int(w * h / 6000)):
            parts.append('<circle cx="{:.0f}" cy="{:.0f}" r="{:.1f}" fill="#fff" opacity="{:.2f}"/>'.format(
                rng.random() * w, rng.random() * h * 0.7, rng.random() * 1.6 + 0.3, rng.random() * 0.8 + 0.2))
    cx, cy, r = rng.uniform(0.15, 0.85) * w, rng.uniform(0.15, 0.45) * h, rng.uniform(0.08, 0.2) * h
    parts.append('<circle cx="{:.0f}" cy="{:.0f}" r="{:.0f}" fill="url(#glow{})"/>'.format(cx, cy, r * 3, uid))
    parts.append('<circle cx="{:.0f}" cy="{:.0f}" r="{:.0f}" fill="hsl({},80%,{}%)"/>'.format(
        cx, cy, r, h2, 88 if "恐怖" in tags else 70))

    if any(t in tags for t in ("竞速", "体育", "足球")):
        # 赛道透视
        parts.append('<polygon points="{},{} {},{} {},{} {},{}" fill="hsl({},10%,18%)"/>'.format(
            w * 0.42, h * 0.55, w * 0.58, h * 0.55, w * 1.1, h, -w * 0.1, h, hue))
        for i in range(6):
            y = h * (0.58 + i * 0.08)
            parts.append('<rect x="{:.0f}" y="{:.0f}" width="{:.0f}" height="{:.0f}" fill="#f5e663"/>'.format(
                w * 0.5 - (i + 1) * 2, y, (i + 1) * 4, h * 0.03))
    elif space:
        # 城市天际线 / 星舰
        x = 0
        while x < w:
            bw = rng.uniform(0.03, 0.08) * w
            bh = rng.uniform(0.15, 0.5) * h
            parts.append('<rect x="{:.0f}" y="{:.0f}" width="{:.0f}" height="{:.0f}" fill="hsl({},40%,8%)"/>'.format(
                x, h - bh, bw + 1, bh, hue))
            for _ in range(int(bh / 18)):
                if rng.random() < 0.5:
                    parts.append('<rect x="{:.0f}" y="{:.0f}" width="3" height="3" fill="hsl({},100%,70%)"/>'.format(
                        x + rng.random() * (bw - 4), h - bh + rng.random() * bh, h2))
            x += bw
    else:
        # 多层山脉
        for layer in range(3):
            base = h * (0.55 + layer * 0.15)
            pts = ["0,{}".format(h)]
            steps = 8
            for i in range(steps + 1):
                pts.append("{:.0f},{:.0f}".format(w * i / steps, base - rng.uniform(0, 0.25) * h))
            pts.append("{},{}".format(w, h))
            parts.append('<polygon points="{}" fill="hsl({},{}%,{}%)"/>'.format(
                " ".join(pts), hue, 35 - layer * 8, 30 - layer * 9))
    if "像素" in tags or "可爱" in tags:
        for _ in range(14):
            s = rng.choice([6, 10, 14]) * w / 460
            parts.append('<rect x="{:.0f}" y="{:.0f}" width="{:.0f}" height="{:.0f}" fill="hsl({},70%,70%)" opacity=".8"/>'.format(
                rng.random() * w, rng.random() * h, s, s, rng.randint(0, 360)))
    return "".join(parts)


def game_art(game, kind, n=0):
    """输出游戏宣传图：优先开发者上传素材，否则用占位图。
    """
    w, h = SIZES[kind]
    tags = game["tags"].split(",")
    rng = random.Random(game["id"] * 101 + n * 7 + len(kind))
    uid = "{}{}{}".format(kind, game["id"], n)
    body = _scene(rng, w, h, game["hue"], tags, uid)
    title = ""
    if kind != "shot":
        name = escape(game["name"])
        fs = {"header": 40, "capsule": 20, "main": 52, "vertical": 38, "tile": 30}[kind]
        if kind == "vertical":
            y = h * 0.82
        elif kind == "capsule":
            y = h * 0.62
        else:
            y = h * 0.58
        title = (
            '<rect width="{w}" height="{h}" fill="url(#shade{u})"/>'
            '<defs><linearGradient id="shade{u}" x1="0" y1="0" x2="0" y2="1"><stop offset=".4" stop-color="#000" stop-opacity="0"/>'
            '<stop offset="1" stop-color="#000" stop-opacity=".55"/></linearGradient></defs>'
            '<text x="{x}" y="{y:.0f}" text-anchor="middle" font-family="Microsoft YaHei,PingFang SC,Arial" '
            'font-weight="900" font-size="{fs}" fill="#fff" stroke="hsl({hue},70%,15%)" stroke-width="{sw}" '
            'paint-order="stroke" letter-spacing="2">{name}</text>'
        ).format(w=w, h=h, u=uid, x=w / 2, y=y, fs=fs, hue=game["hue"], sw=fs / 7, name=name)
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
            'preserveAspectRatio="xMidYMid slice">{body}{title}</svg>').format(w=w, h=h, body=body, title=title)


def avatar(user):
    """输出用户头像：优先上传头像，其次已装备的头像资源，最后字母头像。
    """
    hue = user["hue"]
    letter = escape((user["nickname"] or "?")[0])
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 184 184" width="184" height="184">'
        '<defs><linearGradient id="a" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="hsl({h},70%,55%)"/>'
        '<stop offset="1" stop-color="hsl({h2},70%,28%)"/></linearGradient></defs>'
        '<rect width="184" height="184" fill="url(#a)"/>'
        '<text x="92" y="122" text-anchor="middle" font-family="Microsoft YaHei,Arial" font-size="96" '
        'font-weight="700" fill="#fff">{l}</text></svg>'
    ).format(h=hue, h2=(hue + 40) % 360, l=letter)


def point_item(item):
    """点数商店物品图。按种类画不同轮廓，颜色来自物品自身的色相。"""
    hue = int(item["hue"])
    kind = item["kind"]
    h2 = (hue + 40) % 360
    body = [
        '<defs><linearGradient id="p" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="hsl({h},55%,22%)"/><stop offset="1" stop-color="hsl({h2},60%,10%)"/>'
        '</linearGradient></defs><rect width="320" height="320" fill="url(#p)"/>'.format(h=hue, h2=h2)
    ]
    if kind == "background":
        body.append('<rect y="180" width="320" height="140" fill="hsl({h},40%,28%)"/>'.format(h=hue))
        body.append('<circle cx="230" cy="90" r="36" fill="hsl({h},80%,70%)"/>'.format(h=h2))
    elif kind == "frame":
        body.append('<rect x="70" y="70" width="180" height="180" fill="none" stroke="hsl({h},85%,62%)" stroke-width="14"/>'.format(h=hue))
        body.append('<circle cx="160" cy="160" r="48" fill="hsl({h},30%,18%)"/>'.format(h=hue))
    elif kind == "emoticon":
        body.append('<circle cx="160" cy="160" r="90" fill="hsl({h},75%,58%)"/>'.format(h=hue))
        body.append('<circle cx="128" cy="145" r="10" fill="#1b2838"/><circle cx="192" cy="145" r="10" fill="#1b2838"/>')
        body.append('<path d="M120 175 Q160 215 200 175" fill="none" stroke="#1b2838" stroke-width="8"/>')
    elif kind == "miniprofile":
        body.append('<rect x="36" y="70" width="248" height="180" rx="8" fill="#1b2838" stroke="hsl({h},70%,55%)" stroke-width="3"/>'.format(h=hue))
        body.append('<rect x="56" y="92" width="64" height="64" fill="hsl({h},60%,40%)"/>'.format(h=hue))
        body.append('<rect x="136" y="104" width="120" height="12" fill="#c7d5e0"/><rect x="136" y="128" width="80" height="8" fill="#8f98a0"/>')
    else:
        body.append('<polygon points="160,60 190,130 268,138 208,188 226,264 160,222 94,264 112,188 52,138 130,130" fill="hsl({h},80%,58%)"/>'.format(h=hue))
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 320" width="320" height="320">{body}</svg>'
            ).format(body="".join(body))


def category_tile(name, hue):
    """Category tile。
    """
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 225 120" width="225" height="120">'
        '<defs><radialGradient id="c" cx=".3" cy=".3" r="1"><stop offset="0" stop-color="hsl({h},75%,45%)"/>'
        '<stop offset="1" stop-color="hsl({h},60%,12%)"/></radialGradient></defs>'
        '<rect width="225" height="120" fill="url(#c)"/></svg>'
    ).format(h=hue)
