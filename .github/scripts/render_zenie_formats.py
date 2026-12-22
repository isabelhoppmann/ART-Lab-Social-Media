#!/usr/bin/env python3
"""Render Zenie's newer post types on the GitHub Actions runner.

Added 2026-11-05 when Catie asked to try new tactics (followers had dropped every
week since July and reach was ~6% of followers). The drafting agent writes only
TEXT for these posts into social/review-state.json; this script turns them into
finished, upload-ready files, the same way regenerate_memes.py and
regenerate_quotes.py already do for memes and quote cards.

Post types handled here (everything else is left alone):

  Text Card   1080x1350 JPG. `card_style` picks the look:
                notes_app    a phone-notes page (title + body lines)
                text_thread  a text-message thread (`messages`: [{from: me|them, text}])
                fill_blank   "finish the sentence" stem with a drawn blank
                big_type     one bold statement on a solid brand colour
  Carousel    1080x1350 JPGs, one per entry in `slides` ([{title, body}]).
              Slide 1 is the cover, the last slide is the journaling prompt.
  Reel        1080x1920 MP4 on moving stock footage (Pexels portrait video),
              no audio (Isabel adds a trending sound in the Instagram app).
                reel_style pov    `overlay_text` as native-looking caption text,
                                  placed in whichever band (upper or lower) stays
                                  clear of faces in the clip (2026-11-24)
                reel_style quote  `quote` + `attribution` centred on a soft scrim
  Story       1080x1920 JPG frames from `frames` ([{text, sticker}]). Stickers
              (poll, question box, slider) are added by hand in the app, so the
              frame leaves clean space for them.

Every post may carry `series` (e.g. "Sunday Scaries"), printed as a small
kicker so the series is recognisable in the feed.

A post renders when it has no media yet, or when feedback set `needs_render`.
A post that can't be rendered is marked skipped with a reason; it never blocks
the rest of the week. Env: PEXELS_KEY (only needed for Reels).
"""
import math, io, json, os, random, re, subprocess, sys, textwrap, traceback, urllib.parse, urllib.request, zlib
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(HERE))
REPO = "isabelhoppmann/ART-Lab-Social-Media"
STATE_PATH = "social/review-state.json"
USED_BROLL_PATH = "social/used_broll.json"
PEXELS_KEY = os.environ.get("PEXELS_KEY", "")
UA = {"User-Agent": "ZenieAgent/1.0"}
FONT_DIR = os.path.join(REPO_ROOT, "assets", "fonts")

W, H_FEED, H_TALL = 1080, 1350, 1920

# Zenie palette
VIOLET = (107, 63, 160)
LAVENDER = (201, 177, 232)
BLUSH = (240, 160, 192)
INK = (52, 30, 90)            # dark purple text, same as the quote cards
SOFT_INK = (110, 90, 140)
CREAM = (250, 247, 241)
LILAC_BG = (239, 230, 250)
BLUSH_BG = (251, 232, 239)

HANDLED = {"text card", "carousel", "reel", "story"}


# ── fonts + text helpers ──────────────────────────────────────────────────────
def font(name, size):
    return ImageFont.truetype(os.path.join(FONT_DIR, name), size)


SERIF_BOLD, SERIF, SERIF_ITALIC = "Playfair-Bold.ttf", "Playfair-Regular.ttf", "Playfair-Italic.ttf"
SANS, SANS_SEMI, SANS_BOLD = "Inter-Regular.ttf", "Inter-SemiBold.ttf", "Inter-Bold.ttf"

# Burned-in text can't show colour emoji (they render as tofu boxes); captions keep theirs.
_EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF"
                       "\U00002B00-\U00002BFF\U0000FE00-\U0000FE0F\U0000200D]+")


def clean(text):
    return re.sub(r"[ \t]+", " ", _EMOJI_RE.sub("", text or "")).strip()


def wrap(draw, text, fnt, max_w):
    """Pixel-accurate word wrap that keeps explicit newlines."""
    out = []
    for para in clean(text).split("\n"):
        words, line = para.split(), ""
        if not words:
            out.append("")
            continue
        for w in words:
            trial = f"{line} {w}".strip()
            if draw.textlength(trial, font=fnt) <= max_w or not line:
                line = trial
            else:
                out.append(line)
                line = w
        out.append(line)
    # never leave one word alone on the last line if it can be helped
    if len(out) >= 2 and len(out[-1].split()) == 1 and len(out[-2].split()) > 2:
        prev = out[-2].split()
        moved = prev.pop()
        cand = f"{moved} {out[-1]}"
        if draw.textlength(cand, font=fnt) <= max_w:
            out[-2], out[-1] = " ".join(prev), cand
    return out


def fit(draw, text, face, max_w, max_h, start, smallest, leading=1.25):
    """Largest size (start→smallest) at which `text` fits the box."""
    size = start
    while size >= smallest:
        f = font(face, size)
        lines = wrap(draw, text, f, max_w)
        if len(lines) * size * leading <= max_h:
            return f, lines, int(size * leading)
        size -= 4
    f = font(face, smallest)
    return f, wrap(draw, text, f, max_w), int(smallest * leading)


def draw_lines(draw, lines, fnt, x, y, lh, fill, align="left", box_w=None):
    for ln in lines:
        lx = x
        if align == "center":
            lx = x + (box_w - draw.textlength(ln, font=fnt)) / 2
        draw.text((lx, y), ln, font=fnt, fill=fill)
        y += lh
    return y


def kicker(draw, text, x, y, fill, size=30, align="left", box_w=None):
    if not text:
        return y
    t = " ".join(clean(text).upper())  # letter-spaced small caps look
    f = font(SANS_SEMI, size)
    if align == "center":
        x = x + (box_w - draw.textlength(t, font=f)) / 2
    draw.text((x, y), t, font=f, fill=fill)
    return y + int(size * 1.9)


def wordmark(draw, x, y, fill, size=38, align="left", box_w=None):
    f = font(SERIF, size)
    if align == "center":
        x = x + (box_w - draw.textlength("zenie", font=f)) / 2
    draw.text((x, y), "zenie", font=f, fill=fill)


def watercolor(img, corners=("tl", "br"), alpha=70, seed=0):
    """Soft blurred blobs at the corners — the same motif as the quote cards,
    so new formats read as the same brand."""
    rnd = random.Random(seed)
    w, h = img.size
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    pal = [(180, 155, 220), (210, 175, 210), (160, 195, 180), (220, 175, 195), (195, 170, 225)]
    pts = {"tl": (40, 40), "tr": (w - 40, 40), "bl": (40, h - 40), "br": (w - 40, h - 40)}
    for c in corners:
        cx, cy = pts[c]
        for _ in range(12):
            ox, oy, r = cx + rnd.randint(-90, 90), cy + rnd.randint(-90, 90), rnd.randint(40, 110)
            d.ellipse([(ox - r, oy - r), (ox + r, oy + r)], fill=(*rnd.choice(pal), alpha))
    layer = layer.filter(ImageFilter.GaussianBlur(28))
    return Image.alpha_composite(img.convert("RGBA"), layer)


def save_jpg(img, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    img.convert("RGB").save(path, "JPEG", quality=94)


def seed_for(week, label, n=0):
    return zlib.crc32(f"{week}|{label}|{n}".encode())


# ── Text Card ─────────────────────────────────────────────────────────────────
def card_notes_app(post, path, seed):
    img = Image.new("RGB", (W, H_FEED), (255, 253, 247))
    d = ImageDraw.Draw(img)
    amber = (214, 150, 20)
    d.text((56, 60), "‹", font=font(SANS, 64), fill=amber)
    d.text((96, 78), "All notes", font=font(SANS, 38), fill=amber)
    d.text((W - 120, 70), "···", font=font(SANS_BOLD, 44), fill=amber)
    date = clean(post.get("card_date") or "")
    y = 190
    if date:
        f = font(SANS, 30)
        d.text(((W - d.textlength(date, font=f)) / 2, y), date, font=f, fill=(150, 145, 140))
        y += 80
    title = post.get("card_title") or ""
    if title:
        f, lines, lh = fit(d, title, SANS_BOLD, W - 140, 300, 76, 48, 1.18)
        y = draw_lines(d, lines, f, 70, y, lh, (30, 28, 32)) + 30
    body = post.get("card_text") or ""
    f, lines, lh = fit(d, body, SANS, W - 140, H_FEED - y - 160, 56, 32, 1.45)
    draw_lines(d, lines, f, 70, y, lh, (40, 38, 44))
    wordmark(d, 70, H_FEED - 95, (190, 180, 200), 34)
    save_jpg(img, path)


def card_text_thread(post, path, seed):
    img = Image.new("RGB", (W, H_FEED), (255, 255, 255))
    d = ImageDraw.Draw(img)
    name = clean(post.get("thread_name") or "me")
    # header
    d.ellipse([(W / 2 - 46, 50), (W / 2 + 46, 142)], fill=LAVENDER)
    init = (name[:1] or "z").upper()
    fi = font(SANS_SEMI, 44)
    d.text((W / 2 - d.textlength(init, font=fi) / 2, 70), init, font=fi, fill=(255, 255, 255))
    fn = font(SANS, 30)
    d.text(((W - d.textlength(name, font=fn)) / 2, 156), name, font=fn, fill=(60, 60, 66))
    d.line([(0, 214), (W, 214)], fill=(232, 228, 238), width=2)
    msgs = post.get("messages") or [{"from": "me", "text": post.get("card_text", "")}]
    fb = font(SANS, 52)
    max_bw = int(W * 0.74)
    y = 260
    blocks = []
    for m in msgs:
        lines = wrap(d, m.get("text", ""), fb, max_bw - 64)
        bw = max(d.textlength(l, font=fb) for l in lines) + 64
        bh = len(lines) * 66 + 44
        blocks.append((m.get("from", "me") == "me", lines, bw, bh))
    total = sum(b[3] + 22 for b in blocks)
    if total < H_FEED - 420:  # vertically settle a short thread
        y = 260 + (H_FEED - 420 - total) // 3
    for mine, lines, bw, bh in blocks:
        x = W - 48 - bw if mine else 48
        fill = VIOLET if mine else (236, 232, 242)
        d.rounded_rectangle([(x, y), (x + bw, y + bh)], radius=40, fill=fill)
        ty = y + 18
        for l in lines:
            d.text((x + 32, ty), l, font=fb, fill=(255, 255, 255) if mine else (30, 28, 36))
            ty += 66
        y += bh + 22
    status = clean(post.get("thread_status") or "")
    if status and blocks and blocks[-1][0]:
        fs = font(SANS, 26)
        d.text((W - 48 - d.textlength(status, font=fs), y), status, font=fs, fill=(150, 146, 156))
    wordmark(d, 48, H_FEED - 95, (200, 190, 214), 34)
    save_jpg(img, path)


def card_fill_blank(post, path, seed):
    img = watercolor(Image.new("RGB", (W, H_FEED), LILAC_BG), ("tr", "bl"), 60, seed)
    d = ImageDraw.Draw(img)
    pad = 110
    y = kicker(d, post.get("series") or "Finish the sentence", pad, 170, VIOLET)
    stem = clean(post.get("card_text") or "").rstrip(" _.…")
    f, lines, lh = fit(d, stem, SERIF_BOLD, W - 2 * pad, 620, 96, 56, 1.18)
    y = draw_lines(d, lines, f, pad, y + 30, lh, INK)
    # the blank
    last_w = d.textlength(lines[-1], font=f) if lines else 0
    bx = pad + last_w + 28
    if bx > W - pad - 220:
        bx, y = pad, y + 10
    else:
        y -= lh
    base = y + int(lh * 0.82)
    d.line([(bx, base), (W - pad, base)], fill=VIOLET, width=6)
    hint = clean(post.get("card_hint") or "")
    if hint:
        d.text((pad, base + 70), hint, font=font(SERIF_ITALIC, 40), fill=SOFT_INK)
    wordmark(d, pad, H_FEED - 150, INK, 40)
    save_jpg(img, path)


def card_big_type(post, path, seed):
    bgs = [(VIOLET, (255, 255, 255), LAVENDER), (BLUSH_BG, INK, VIOLET), (CREAM, INK, VIOLET)]
    bg, fg, accent = bgs[seed % len(bgs)]
    if post.get("card_color") in ("violet", "blush", "cream"):
        bg, fg, accent = bgs[("violet", "blush", "cream").index(post["card_color"])]
    img = Image.new("RGB", (W, H_FEED), bg)
    d = ImageDraw.Draw(img)
    pad = 100
    y = kicker(d, post.get("series"), pad, 150, accent)
    f, lines, lh = fit(d, post.get("card_text", ""), SANS_BOLD, W - 2 * pad, H_FEED - y - 330, 104, 52, 1.16)
    block_h = len(lines) * lh
    y0 = max(y + 20, (H_FEED - block_h) // 2 - 40)
    draw_lines(d, lines, f, pad, y0, lh, fg)
    wordmark(d, pad, H_FEED - 150, accent, 40)
    save_jpg(img, path)


CARD_STYLES = {"notes_app": card_notes_app, "text_thread": card_text_thread,
               "fill_blank": card_fill_blank, "big_type": card_big_type}


def render_text_card(post, week, n):
    style = (post.get("card_style") or "big_type").strip().lower()
    if style not in CARD_STYLES:
        style = "big_type"
    post["card_style"] = style
    rel = f"posts/{week}/text_card_{n}.jpg"
    CARD_STYLES[style](post, rel, seed_for(week, post.get("label", "")))
    return [rel]


# ── Carousel ──────────────────────────────────────────────────────────────────
# "wrapped" style (added 2026-12-15): year-end stat slides, one big stat per slide on
# a run of solid brand colours. Structure borrowed from the Wrapped trend; colours,
# type and layout are Zenie's own.
WRAPPED_BLOCKS = [(VIOLET, (255, 255, 255), LAVENDER), (BLUSH, INK, VIOLET),
                  (INK, (255, 255, 255), BLUSH), (LAVENDER, INK, VIOLET)]


def wrapped_slide(s, role, i, seed, series):
    """One slide of a wrapped-style carousel. Item slides use `title` as the small
    label ("Top genre"), `stat` as the big line ("Spiraling at 11 PM") and `body` as
    an optional footnote."""
    title, body, stat = clean(s.get("title", "")), clean(s.get("body", "")), clean(s.get("stat", ""))
    pad = 100
    if role == "cover":
        img = Image.new("RGB", (W, H_FEED), VIOLET)
        grad = Image.linear_gradient("L").resize((W, H_FEED))
        img = Image.composite(Image.new("RGB", (W, H_FEED), BLUSH), img, grad)
        img = watercolor(img, ("tr", "bl"), 60, seed)
        d = ImageDraw.Draw(img)
        y = kicker(d, series or "Year in review", pad, 150, (255, 255, 255))
        f, lines, lh = fit(d, title, SANS_BOLD, W - 2 * pad, 620, 132, 70, 1.05)
        y0 = max(y + 40, (H_FEED - len(lines) * lh) // 2 - 80)
        y = draw_lines(d, lines, f, pad, y0, lh, (255, 255, 255))
        if body:
            fb, bl, blh = fit(d, body, SERIF_ITALIC, W - 2 * pad, 220, 48, 32, 1.3)
            draw_lines(d, bl, fb, pad, y + 30, blh, INK)
        wordmark(d, pad, H_FEED - 150, (255, 255, 255), 40)
        return img
    bg, fg, accent = WRAPPED_BLOCKS[(i + seed) % len(WRAPPED_BLOCKS)]
    img = Image.new("RGB", (W, H_FEED), bg)
    d = ImageDraw.Draw(img)
    main = stat or title
    label = title if stat else ""
    fl = fs = fb = None
    ll = sl = bl = []
    llh = slh = blh = 0
    if label:
        fl, ll, llh = fit(d, label.upper(), SANS_SEMI, W - 2 * pad, 160, 40, 30, 1.25)
    fs, sl, slh = fit(d, main, SANS_BOLD, W - 2 * pad, 640, 124, 60, 1.06)
    if body:
        fb, bl, blh = fit(d, body, SANS, W - 2 * pad, 260, 46, 30, 1.35)
    block = (len(ll) * llh + 40 if ll else 0) + len(sl) * slh + (40 + len(bl) * blh if bl else 0)
    y = max(150, (H_FEED - block) // 2 - 30)
    if ll:
        y = draw_lines(d, ll, fl, pad, y, llh, accent) + 40
    y = draw_lines(d, sl, fs, pad, y, slh, fg)
    if bl:
        draw_lines(d, bl, fb, pad, y + 40, blh, accent)
    wordmark(d, pad, H_FEED - 140, accent, 34)
    return img


def end_slide(s, seed):
    """A closing slide that is NOT a journaling prompt (2026-12-15): one line to land
    the post, e.g. "Send this to whoever was there for all of it." Uses `title`, then
    an optional smaller `body`."""
    title, body = clean(s.get("title", "")), clean(s.get("body", ""))
    pad = 100
    img = watercolor(Image.new("RGB", (W, H_FEED), CREAM), ("tl", "br"), 70, seed + 2)
    d = ImageDraw.Draw(img)
    f, lines, lh = fit(d, title or body, SERIF_BOLD, W - 2 * pad, 640, 96, 52, 1.18)
    bl = None
    if title and body:
        fb, bl, blh = fit(d, body, SANS, W - 2 * pad, 220, 44, 30, 1.4)
    block = len(lines) * lh + (30 + len(bl) * blh if bl else 0)
    y = max(170, (H_FEED - block) // 2 - 40)
    y = draw_lines(d, lines, f, pad, y, lh, INK)
    if bl:
        draw_lines(d, bl, fb, pad, y + 30, blh, SOFT_INK)
    wordmark(d, pad, H_FEED - 150, INK, 40)
    return img


def render_carousel(post, week, n):
    slides = post.get("slides") or []
    if len(slides) < 3:
        raise RuntimeError(f"carousel needs at least 3 slides, got {len(slides)}")
    slides = slides[:10]                      # Instagram's cap
    total = len(slides)
    series = post.get("series")
    seed = seed_for(week, post.get("label", ""))
    style = (post.get("carousel_style") or "").strip().lower()
    # Since 2026-12-15 only some posts carry a journaling prompt. A carousel without one
    # (`ends_with_prompt: false`) closes on an "end" slide instead of "Journal on this".
    last_role = "prompt" if post.get("ends_with_prompt", True) else "end"
    out = []
    for i, s in enumerate(slides, 1):
        title, body = clean(s.get("title", "")), clean(s.get("body", ""))
        role = s.get("role") or ("cover" if i == 1 else last_role if i == total else "item")
        pad = 100
        if role == "end":
            img = end_slide(s, seed)
        elif style == "wrapped" and role in ("cover", "item"):
            img = wrapped_slide(s, role, i, seed, series)
        elif role == "cover":
            img = watercolor(Image.new("RGB", (W, H_FEED), CREAM), ("tr", "bl"), 75, seed)
            d = ImageDraw.Draw(img)
            y = kicker(d, series, pad, 150, VIOLET)
            f, lines, lh = fit(d, title, SERIF_BOLD, W - 2 * pad, 640, 104, 60, 1.14)
            y0 = max(y + 40, (H_FEED - len(lines) * lh) // 2 - 80)
            y = draw_lines(d, lines, f, pad, y0, lh, INK)
            if body:
                fb, bl, blh = fit(d, body, SANS, W - 2 * pad, 220, 40, 30, 1.4)
                draw_lines(d, bl, fb, pad, y + 30, blh, SOFT_INK)
            ax, ay = W - pad - 70, H_FEED - 122
            d.line([(ax, ay), (ax + 64, ay)], fill=VIOLET, width=6)
            d.line([(ax + 40, ay - 22), (ax + 66, ay), (ax + 40, ay + 22)], fill=VIOLET, width=6, joint="curve")
            wordmark(d, pad, H_FEED - 150, INK, 40)
        elif role == "prompt":
            img = Image.new("RGB", (W, H_FEED), VIOLET)
            img = watercolor(img, ("tl", "br"), 45, seed + 1)
            d = ImageDraw.Draw(img)
            f, lines, lh = fit(d, title or body, SERIF_BOLD, W - 2 * pad, 640, 92, 52, 1.2)
            fb = bl = None
            if title and body:
                fb, bl, blh = fit(d, body, SANS, W - 2 * pad, 220, 44, 30, 1.4)
            block = 60 + len(lines) * lh + (30 + len(bl) * blh if bl else 0)
            y = max(170, (H_FEED - block) // 2 - 40)
            y = kicker(d, s.get("kicker") or "Journal on this", pad, y, LAVENDER)
            y = draw_lines(d, lines, f, pad, y + 10, lh, (255, 255, 255))
            if bl:
                draw_lines(d, bl, fb, pad, y + 30, blh, LAVENDER)
            wordmark(d, pad, H_FEED - 150, (255, 255, 255), 40)
        else:
            img = Image.new("RGB", (W, H_FEED), CREAM)
            d = ImageDraw.Draw(img)
            idx = s.get("number") or f"{i - 1:02d}"
            ft = lines = fb = bl = None
            lh = blh = 0
            if title:
                ft, lines, lh = fit(d, title, SANS_BOLD, W - 2 * pad, 360, 80, 48, 1.18)
            if body:
                fb, bl, blh = fit(d, body, SANS, W - 2 * pad, 520, 52, 32, 1.42)
            block = 190 + (len(lines) * lh + 40 if lines else 0) + (len(bl) * blh if bl else 0)
            y = max(120, (H_FEED - block) // 2 - 30)
            d.text((pad, y), str(idx), font=font(SERIF_BOLD, 150), fill=LAVENDER)
            y += 190
            if lines:
                y = draw_lines(d, lines, ft, pad, y, lh, INK) + 40
            if bl:
                draw_lines(d, bl, fb, pad, y, blh, (70, 60, 86))
            wordmark(d, pad, H_FEED - 140, (190, 175, 210), 34)
        dd = ImageDraw.Draw(img)
        pg = f"{i}/{total}"
        fp = font(SANS_SEMI, 28)
        col = LAVENDER if role == "prompt" else (170, 155, 190)
        dd.text((W - pad - dd.textlength(pg, font=fp), 80), pg, font=fp, fill=col)
        rel = f"posts/{week}/carousel_{n}_{i:02d}.jpg"
        save_jpg(img, rel)
        out.append(rel)
    return out


# ── Story frames ──────────────────────────────────────────────────────────────
CURRENT_STATE = {}   # set in main(); feature frames look up the week's other posts here


def pexels_photo(query, used_ids):
    """A portrait Pexels photo for a visual Story frame, cropped server-side to 1080x1920."""
    url = "https://api.pexels.com/v1/search?" + urllib.parse.urlencode(
        {"query": query, "orientation": "portrait", "per_page": 15})
    req = urllib.request.Request(url, headers={"Authorization": PEXELS_KEY, **UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    for p in data.get("photos", []):
        if p["id"] in used_ids or p.get("width", 0) < 1080:
            continue
        src = p["src"]["original"] + "?auto=compress&cs=tinysrgb&fit=crop&w=1080&h=1920"
        req = urllib.request.Request(src, headers=UA)
        with urllib.request.urlopen(req, timeout=60) as r:
            img = Image.open(io.BytesIO(r.read())).convert("RGB")
        return img, {"id": p["id"], "page": p.get("url", ""), "query": query}
    return None, None


def story_photo_bg(fr, week, label, used_ids):
    """Full-bleed photo, darkened so white text reads. Falls back to the gradient card."""
    if not PEXELS_KEY:
        return None, None
    for q in [fr.get("photo_query")] + list(fr.get("photo_alternates") or []):
        if not q:
            continue
        try:
            img, meta = pexels_photo(q, used_ids)
        except Exception as e:
            print(f"  (pexels photo '{q}' failed: {e})")
            continue
        if img:
            img = img.resize((W, H_TALL)) if img.size != (W, H_TALL) else img
            shade = Image.new("RGB", (W, H_TALL), (30, 16, 52))
            img = Image.blend(img, shade, 0.5)
            used_ids.add(meta["id"])
            return img, meta
    return None, None


def gradient_bg(seed, i):
    img = Image.new("RGB", (W, H_TALL), LILAC_BG)
    grad = Image.linear_gradient("L").resize((W, H_TALL))
    img = Image.composite(Image.new("RGB", (W, H_TALL), BLUSH_BG), img, grad)
    return watercolor(img, ("tl", "br"), 55, seed + i)


def feature_frame(fr, week, seed, i):
    """A passive frame that puts one of this week's feed posts in the Story ("New post")."""
    target = (fr.get("feature_label") or "").strip().lower()
    other = next((p for p in CURRENT_STATE.get("posts", []) if (p.get("label") or "").lower() == target), None)
    rel = None
    for u in (other or {}).get("media_urls") or ([other["media_url"]] if other and other.get("media_url") else []):
        cand = "posts/" + u.split("/posts/", 1)[1] if "/posts/" in u else None
        if cand and cand.lower().endswith((".jpg", ".png")) and os.path.exists(cand):
            rel = cand
            break
    if not rel:
        return None
    img = gradient_bg(seed, i)
    d = ImageDraw.Draw(img)
    pad = 100
    y = kicker(d, fr.get("kicker") or "New post", pad, 230, VIOLET, align="center", box_w=W - 2 * pad)
    post_img = Image.open(rel).convert("RGB")
    max_w, max_h = W - 2 * 110, 1180
    scale = min(max_w / post_img.width, max_h / post_img.height)
    post_img = post_img.resize((int(post_img.width * scale), int(post_img.height * scale)))
    x = (W - post_img.width) // 2
    top = y + 50
    shadow = Image.new("RGB", (post_img.width + 24, post_img.height + 24), (200, 185, 225)).filter(ImageFilter.GaussianBlur(10))
    img.paste(shadow, (x - 6, top + 6))
    img.paste(post_img, (x, top))
    if fr.get("text"):
        f, lines, lh = fit(d, fr["text"], SERIF_BOLD, W - 2 * pad, 200, 56, 40, 1.2)
        draw_lines(d, lines, f, pad, top + post_img.height + 50, lh, INK, "center", W - 2 * pad)
    wordmark(d, pad, H_TALL - 200, INK, 40, "center", W - 2 * pad)
    return img


def render_story(post, week, n):
    """Story frames. Each frame has a `kind`:
       - "photo": full-bleed Pexels photo (photo_query) with short white text. Passive, or carries a sticker.
       - "feature": not rendered; Isabel shares the live post (feature_label) with "Add to story".
       - "card" (default, the old look): text on the lilac gradient. Used for a sticker frame without a photo.
       Stickers (poll / slider / question) are added by hand in the app; frames that have one keep the
       middle band empty for it."""
    frames = post.get("frames") or []
    if not frames:
        raise RuntimeError("story has no frames")
    out = []
    seed = seed_for(week, post.get("label", ""))
    used_ids = {u.get("id") for u in load_used_broll().get("used", [])}
    photos = []
    for i, fr in enumerate(frames[:6], 1):
        # The agent sometimes writes `type` instead of `kind`; a share must never become a card (2026-12-22).
        kind = "feature" if fr.get("feature_label") else (
            fr.get("kind") or fr.get("type") or ("photo" if fr.get("photo_query") else "card")).lower()
        has_sticker = bool(fr.get("sticker"))
        img = None
        pad = 100
        if kind == "feature":
            # Not rendered (Isabel, 2026-12-02): she shares the live post with Instagram's
            # "Add to story", so a mock-up would look wrong. The Slack handoff and preview
            # page give her the steps and the line to type. Its file number is skipped so
            # the other images keep their frame numbers.
            fr["kind"] = "feature"
            continue
        if kind == "template":
            # Fill-in template (added 2026-12-15, replaces polls and question boxes):
            # a frame followers screenshot, fill in with Instagram's text tool and post
            # to their own Story. `text` is the title, `slots` the labels of the blanks.
            img = gradient_bg(seed, i)
            d = ImageDraw.Draw(img)
            y = kicker(d, fr.get("kicker") or "Fill this in", pad, 300, VIOLET, align="center", box_w=W - 2 * pad)
            f, lines, lh = fit(d, fr.get("text", ""), SERIF_BOLD, W - 2 * pad, 300, 84, 52, 1.15)
            y = draw_lines(d, lines, f, pad, y + 20, lh, INK, "center", W - 2 * pad) + 70
            slots = [clean(str(s)) for s in (fr.get("slots") or [])][:7] or ["", "", "", "", ""]
            row_h = min(250, (H_TALL - 420 - y) // len(slots))
            fs = font(SANS_SEMI, 44)
            for s in slots:
                d.rounded_rectangle([(pad, y), (W - pad, y + row_h - 34)], radius=28, fill=(255, 255, 255))
                if s:
                    d.text((pad + 40, y + 30), s, font=fs, fill=VIOLET)
                y += row_h
            wordmark(d, pad, H_TALL - 260, INK, 40, "center", W - 2 * pad)
            fr["kind"] = kind
            rel = f"posts/{week}/story_{n}_{i:02d}.jpg"
            save_jpg(img, rel)
            out.append(rel)
            continue
        if kind == "photo":
            bg, meta = story_photo_bg(fr, week, post.get("label", ""), used_ids)
            if bg is not None:
                fr["photo"] = meta
                photos.append(meta)
                img = bg
                d = ImageDraw.Draw(img)
                top = 300 if has_sticker else 760
                y = kicker(d, fr.get("kicker") or ("" if not has_sticker else post.get("series")), pad, top,
                           CREAM, align="center", box_w=W - 2 * pad)
                f, lines, lh = fit(d, fr.get("text", ""), SERIF_BOLD, W - 2 * pad, 480, 84, 52, 1.2)
                draw_lines(d, lines, f, pad, y + 30, lh, (255, 255, 255), "center", W - 2 * pad)
                wordmark(d, pad, H_TALL - 330, (255, 255, 255), 40, "center", W - 2 * pad)
            else:
                kind = "card"
        if img is None:   # card
            img = gradient_bg(seed, i)
            d = ImageDraw.Draw(img)
            top = 300 if has_sticker else 700
            y = kicker(d, fr.get("kicker") or post.get("series"), pad, top, VIOLET, align="center", box_w=W - 2 * pad)
            f, lines, lh = fit(d, fr.get("text", ""), SERIF_BOLD, W - 2 * pad, 560, 84, 52, 1.2)
            draw_lines(d, lines, f, pad, y + 30, lh, INK, "center", W - 2 * pad)
            # the band from ~y+60 to ~y+560 is left empty for the poll / question sticker
            wordmark(d, pad, H_TALL - 330, INK, 40, "center", W - 2 * pad)
        fr["kind"] = kind
        rel = f"posts/{week}/story_{n}_{i:02d}.jpg"
        save_jpg(img, rel)
        out.append(rel)
    if photos:   # don't reuse Story photos in later weeks
        data = load_used_broll()
        for m in photos:
            if not any(u.get("id") == m["id"] for u in data["used"]):
                data["used"].append({"id": m["id"], "page": m["page"], "week": week,
                                     "label": post.get("label", ""), "kind": "story_photo"})
        json.dump(data, open(USED_BROLL_PATH, "w"), indent=2)
    return out


# ── Reel (moving background) ──────────────────────────────────────────────────
CALM_FALLBACKS = ["window light curtains", "coffee morning light", "rain on window", "notebook writing pen",
                  "city lights night window", "clouds sky timelapse", "candle flame dark", "ocean waves slow"]


def load_used_broll():
    try:
        return json.load(open(USED_BROLL_PATH))
    except Exception:
        return {"used": []}


def pexels_videos(query, used_ids):
    url = "https://api.pexels.com/videos/search?" + urllib.parse.urlencode(
        {"query": query, "orientation": "portrait", "per_page": 15, "size": "medium"})
    req = urllib.request.Request(url, headers={"Authorization": PEXELS_KEY, **UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    out = []
    for v in data.get("videos", []):
        if v["id"] in used_ids or v.get("duration", 0) < 6:
            continue
        files = [f for f in v.get("video_files", []) if f.get("width") and f.get("height")
                 and f["height"] > f["width"] and f["width"] >= 1080]
        if files:
            best = sorted(files, key=lambda f: f["width"])[0]
            out.append({"id": v["id"], "url": best["link"], "page": v.get("url", ""), "duration": v["duration"]})
    return out


def pexels_video_by_id(vid):
    """A specific Pexels clip someone picked by hand (post["broll_id"])."""
    req = urllib.request.Request(f"https://api.pexels.com/videos/videos/{int(vid)}",
                                 headers={"Authorization": PEXELS_KEY, **UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        v = json.load(r)
    files = [f for f in v.get("video_files", []) if f.get("width") and f.get("height") and f["height"] > f["width"]]
    good = [f for f in files if f["width"] >= 1080] or sorted(files, key=lambda f: -f["width"])
    if not good:
        raise RuntimeError(f"pexels video {vid} has no portrait file")
    best = sorted(good, key=lambda f: f["width"])[0] if good[0]["width"] >= 1080 else good[0]
    return {"id": v["id"], "url": best["link"], "page": v.get("url", ""), "duration": v.get("duration", 0),
            "query": f"pinned id {vid}"}


def pick_broll(post):
    if not PEXELS_KEY:
        raise RuntimeError("PEXELS_KEY not set")
    if post.get("broll_id"):
        return pexels_video_by_id(post["broll_id"])
    used_ids = {u.get("id") for u in load_used_broll().get("used", [])}
    queries = [q for q in [post.get("broll_query")] + post.get("broll_alternates", []) if q] + CALM_FALLBACKS
    for q in queries:
        try:
            cands = pexels_videos(q, used_ids)
        except Exception as e:
            print(f"    pexels '{q}' failed: {e}")
            continue
        if cands:
            pick = cands[zlib.crc32(q.encode()) % min(3, len(cands))]
            pick["query"] = q
            return pick
    raise RuntimeError("no usable portrait footage found on Pexels")


# ── Keeping POV text off faces (Isabel's feedback, 2026-11-24) ────────────────
# The 2026-11-23 Reel had its POV text sitting right across the woman's face,
# because the text was always drawn at the same height in the upper third. Now
# the renderer samples frames from the clip, finds faces with OpenCV, and puts
# the text in the band that overlaps them least. Lower band first: in vertical
# stock footage faces usually sit in the upper half. The lower band ends at
# y=1300 so it stays clear of Instagram's caption and buttons at the bottom.
POV_TOP_Y = 330          # where the text used to always go
POV_LOW_BOTTOM = 1300    # bottom edge of the lower band
POV_MAX_H = 560          # text block height cap, so it fits either band


def face_boxes(src, dur):
    """Face boxes (x0, y0, x1, y1) in 1080x1920 frame coordinates, from a few
    frames across the clip. Returns [] if OpenCV isn't installed or nothing is
    found, so a detection problem never stops a Reel from rendering."""
    try:
        import cv2
    except Exception:
        print("    (opencv not installed, POV text goes in the lower band)")
        return []
    boxes = []
    try:
        casc = [cv2.CascadeClassifier(cv2.data.haarcascades + n)
                for n in ("haarcascade_frontalface_default.xml", "haarcascade_profileface.xml")]
        try:  # sample inside the source clip itself (it is looped if shorter than the Reel)
            clip = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                         "-of", "csv=p=0", src], capture_output=True, text=True).stdout.strip())
        except Exception:
            clip = dur
        clip = max(1.0, min(clip, dur))
        for i, t in enumerate((0.3, clip / 2, max(0.3, clip - 0.7))):
            fr = f"/tmp/zenie_face_{i}.png"
            if os.path.exists(fr):
                os.remove(fr)
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", src,
                            "-frames:v", "1", "-vf",
                            "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920",
                            fr], check=True, capture_output=True)
            img = cv2.imread(fr)
            if img is None:
                continue
            gray = cv2.equalizeHist(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
            for c in casc:
                for (x, y, w, h) in c.detectMultiScale(gray, 1.1, 6, minSize=(90, 90)):
                    # pad the box: hair above, chin and neck below
                    boxes.append((x - w * 0.15, y - h * 0.35, x + w * 1.15, y + h * 1.45))
    except Exception as e:
        print(f"    face check failed ({e}), POV text goes in the lower band")
        return []
    return boxes


def pov_text_y(block_h, faces):
    """Top y for the POV text block: lower band unless faces sit there and the
    upper band is clearer."""
    low = POV_LOW_BOTTOM - block_h
    top = POV_TOP_Y

    def overlap(y0):
        y1 = y0 + block_h
        return sum(max(0, min(y1, fy1) - max(y0, fy0)) * max(0, min(W, fx1) - max(0, fx0))
                   for fx0, fy0, fx1, fy1 in faces)

    if not faces:
        return low
    lo, up = overlap(low), overlap(top)
    print(f"    faces: {len(faces)} box(es); overlap lower={int(lo)} upper={int(up)}")
    return low if lo <= up else top


def reel_overlay_png(post, path, faces=None):
    img = Image.new("RGBA", (W, H_TALL), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    style = post.get("reel_style", "pov")
    pad = 90
    if style == "quote":
        # soft scrim behind the centre so the quote reads on any footage
        scrim = Image.new("L", (W, H_TALL), 0)
        ImageDraw.Draw(scrim).rectangle([(0, 520), (W, H_TALL - 520)], fill=150)
        scrim = scrim.filter(ImageFilter.GaussianBlur(160))
        img = Image.composite(Image.new("RGBA", (W, H_TALL), (20, 10, 35, 255)), img, scrim)
        d = ImageDraw.Draw(img)
        q = clean(post.get("quote", ""))
        f, lines, lh = fit(d, f"“{q}”", SERIF_BOLD, W - 2 * pad, 760, 84, 52, 1.22)
        y = (H_TALL - len(lines) * lh) // 2 - 60
        y = draw_lines(d, lines, f, pad, y, lh, (255, 255, 255), "center", W - 2 * pad)
        attr = clean(post.get("attribution", ""))
        if attr:
            fa = font(SERIF_ITALIC, 42)
            t = f"– {attr}"
            d.text(((W - d.textlength(t, font=fa)) / 2, y + 30), t, font=fa, fill=(235, 225, 248))
        kicker(d, post.get("series"), pad, 360, (235, 225, 248), 30, "center", W - 2 * pad)
    else:
        text = clean(post.get("overlay_text", ""))
        f, lines, lh = fit(d, text, SANS_SEMI, W - 2 * pad, POV_MAX_H, 68, 46, 1.24)
        y = pov_text_y(len(lines) * lh, faces or [])
        shadow = Image.new("RGBA", (W, H_TALL), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow)
        draw_lines(sd, lines, f, pad, y, lh, (0, 0, 0, 200), "center", W - 2 * pad)
        img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(10)))
        d = ImageDraw.Draw(img)
        draw_lines(d, lines, f, pad, y, lh, (255, 255, 255, 255), "center", W - 2 * pad)
        if post.get("series"):
            kicker(d, post["series"], pad, y - 100, (255, 255, 255, 230), 28, "center", W - 2 * pad)
    fw = font(SERIF, 44)
    d.text(((W - d.textlength("zenie", font=fw)) / 2, H_TALL - 470), "zenie", font=fw, fill=(255, 255, 255, 235))
    img.save(path, "PNG")


# ── Notes Reel (reel_style "notes") ───────────────────────────────────────────
# The picture IS the writing: a note typed live on a phone, item by item, each one
# ticked off, then the title gets rewritten. No stock footage, so nothing to mismatch.
# Fields: note_title, note_items [{label, text, typo?}], note_title_swap [old, new].
N_BG, N_INK, N_PLUM = (253, 251, 247), (38, 28, 56), (150, 138, 168)
N_X, N_TX, N_RIGHT, N_KEYS_Y = 72, 158, 960, 1300
_KEY_ROWS = ["qwertyuiop", "asdfghjkl", "zxcvbnm"]


def _notes_keyboard():
    """Static keyboard plus a pressed version of each key: (image, {char: (key_img, x, y)})."""
    k = 2
    img = Image.new("RGB", (W * k, (H_TALL - N_KEYS_Y) * k), (226, 217, 240))
    d = ImageDraw.Draw(img)
    f, small = font(SANS, 46 * k), font(SANS, 34 * k)
    kw, kh, gap, boxes = 92, 112, 12, {}

    def key(x, y, w, label, fill, fnt, dr=d):
        dr.rounded_rectangle([x * k, (y + 4) * k, (x + w) * k, (y + kh + 4) * k], 14 * k, fill=(186, 172, 208))
        dr.rounded_rectangle([x * k, y * k, (x + w) * k, (y + kh) * k], 14 * k, fill=fill)
        dr.text(((x + w / 2) * k, (y + kh / 2) * k), label, font=fnt, anchor="mm",
                fill=(255, 255, 255) if fill == VIOLET else N_INK)
    layout = []
    y = 28
    for r, row in enumerate(_KEY_ROWS):
        x = (W - (len(row) * (kw + gap) - gap)) / 2
        for c in row:
            layout.append((c, x, y, kw, c, f))
            x += kw + gap
        y += kh + 22
    layout.append((" ", 260, y, 560, "space", small))
    for c, x, yy, w, lab, fnt in layout:
        key(x, yy, w, lab, (255, 255, 255), fnt)
    for x, yy, w, lab in ((14, 28 + 2 * (kh + 22), 128, "shift"), (W - 142, 28 + 2 * (kh + 22), 128, "del"),
                          (14, y, 234, "123"), (832, y, 234, "return")):
        key(x, yy, w, lab, (208, 196, 226), small)
        boxes[lab] = (x, yy, w)
    pressed = {}
    hot = img.copy()
    hd = ImageDraw.Draw(hot)
    for c, x, yy, w, lab, fnt in layout:
        key(x, yy, w, lab, VIOLET, fnt, hd)
        boxes[c] = (x, yy, w)
    x, yy, w = boxes["del"]
    key(x, yy, w, "del", VIOLET, small, hd)
    size = (W, H_TALL - N_KEYS_Y)
    img, hot = img.resize(size, Image.LANCZOS), hot.resize(size, Image.LANCZOS)
    for c in list("".join(_KEY_ROWS)) + [" ", "del"]:
        x, yy, w = boxes[c]
        b = (int(x) - 2, int(yy) - 2, int(x + w) + 3, int(yy) + kh + 7)
        pressed[c] = (hot.crop(b), b[0], b[1] + N_KEYS_Y)
    return img, pressed


def _notes_tick(scale):
    k, r = 4, 26
    t = Image.new("RGBA", (80 * k, 80 * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(t)
    c = 40 * k
    if scale <= 0:
        d.ellipse([c - r * k, c - r * k, c + r * k, c + r * k], outline=(*LAVENDER, 255), width=4 * k)
    else:
        q = r * k * scale
        d.ellipse([c - q, c - q, c + q, c + q], fill=(*VIOLET, 255))
        d.line([(c - q * .45, c + q * .02), (c - q * .1, c + q * .38), (c + q * .5, c - q * .35)],
               fill=(255, 255, 255, 255), width=int(5.5 * k * scale), joint="curve")
    return t.resize((80, 80), Image.LANCZOS)


_NOTES = {"fs": 52, "lh": 64, "title": 2}


def _notes_fit(post):
    """Pick the row size at which this week's title and items clear the keyboard."""
    d = ImageDraw.Draw(Image.new("L", (1, 1)))
    title, (old, new) = clean(post["note_title"]), post["note_title_swap"]
    if title.count(old) != 1:
        raise RuntimeError("note_title_swap: the old words must appear exactly once in note_title")
    ft = font(SANS_BOLD, 82)
    tl = max(len(wrap(d, t, ft, N_RIGHT - N_X)) for t in (title, title.replace(old, new)))
    for fs in (52, 48, 44, 40):
        lh, rows = int(fs * 1.24), 0
        for it in post["note_items"]:
            room = N_RIGHT - N_TX - d.textlength(it["label"] + " ", font=font(SANS_BOLD, fs)) - 6
            rows += len(wrap(d, it["text"], font(SANS, fs), room)) * lh + 26
        if 262 + tl * 96 + 84 + rows <= N_KEYS_Y:
            _NOTES.update(fs=fs, lh=lh, title=tl)
            return
    raise RuntimeError("note text is too long for the screen: shorten the items")


def notes_timeline(post, fps=30):
    """One state per frame: (title, selected substring, [(label, text, tick_scale)], cursor, key)."""
    title, (old, new) = clean(post["note_title"]), post["note_title_swap"]
    _notes_fit(post)
    frames, done = [], []

    def add(n, t=title, sel="", cur=None, where=None, key=None):
        rows = done + ([cur] if cur else [])
        frames.extend([(t, sel, list(rows), where, key)] * n)

    def type_in(text, start=0, per=.95):
        acc = 0.0
        for i in range(start + 1, len(text) + 1):
            acc += per * (1.9 if text[i - 1] == " " else 1.0)
            n = int(acc)
            acc -= n
            if n:
                yield i, n, text[i - 1].lower().replace("\n", " ")
    add(int(fps * 1.0), where="title")
    for it in post["note_items"]:
        lab, typo = it["label"], clean(it.get("typo", ""))
        probe = ImageDraw.Draw(Image.new("L", (1, 1)))
        room = N_RIGHT - N_TX - probe.textlength(lab + " ", font=font(SANS_BOLD, _NOTES["fs"])) - 6
        text = "\n".join(wrap(probe, it["text"], font(SANS, _NOTES["fs"]), room))
        add(4, cur=(lab, "", 0), where="row")
        if typo:
            for i, n, ch in type_in(typo):
                add(n, cur=(lab, typo[:i], 0), where="row", key=ch)
            add(int(fps * .55), cur=(lab, typo, 0), where="row")
            for i in range(len(typo) - 1, -1, -1):
                add(1, cur=(lab, typo[:i], 0), where="row", key="del")
            add(5, cur=(lab, "", 0), where="row")
        for i, n, ch in type_in(text):
            add(n, cur=(lab, text[:i], 0), where="row", key=ch)
        add(5, cur=(lab, text, 0), where="row")
        for sc in (.5, .95, 1.22, 1.12, 1.0):
            add(1, cur=(lab, text, sc))
        done.append((lab, text, 1.0))
        add(9)
    add(int(fps * .35))
    add(int(fps * .6), sel=old, where=None)
    a, b = title.split(old)
    for i, n, ch in type_in(new, per=1.25):
        add(n, t=a + new[:i] + (b if i == len(new) else ""), where="swap", key=ch)
    add(int(fps * 2.4), t=a + new + b)
    return frames


def notes_frame(state, kb, i, meta=""):
    title, sel, rows, where, key = state
    img = Image.new("RGB", (W, H_TALL), N_BG)
    d = ImageDraw.Draw(img)
    wordmark(d, 0, 176, VIOLET, 46, "center", W)
    ft, fb, fl = font(SANS_BOLD, 82), font(SANS, _NOTES["fs"]), font(SANS_BOLD, _NOTES["fs"])
    blink = (i // 15) % 2 == 0 or key
    y = 262
    lines = wrap(d, title, ft, N_RIGHT - N_X)
    if sel:                                   # highlight the words about to be replaced
        rest = sel
        for n, ln in enumerate(lines):
            for size in range(min(len(rest), len(ln)), 0, -1):
                part = rest[:size]
                if part in ln and (size == len(rest) or ln.endswith(part)):
                    x0 = N_X + d.textlength(ln[:ln.index(part)], font=ft)
                    d.rectangle([x0 - 4, y + n * 96 + 4, x0 + d.textlength(part, font=ft) + 4, y + n * 96 + 100],
                                fill=LAVENDER)
                    rest = rest[size:].strip()
                    break
            if not rest:
                break
    draw_lines(d, lines, ft, N_X, y, 96, N_INK)
    if where in ("title", "swap") and blink:
        cx = N_X + d.textlength(lines[-1], font=ft) + 8
        cy = y + (len(lines) - 1) * 96
        d.rectangle([cx, cy + 8, cx + 6, cy + 96], fill=VIOLET)
    y += _NOTES["title"] * 96 + 84                          # fixed: rows never jump when the title reflows
    for r, (lab, text, tick) in enumerate(rows):
        t = _tick(tick)
        img.paste(t, (N_X - 14, y - 8), t)
        d.text((N_TX, y), lab, font=fl, fill=VIOLET)
        off = d.textlength(lab + " ", font=fl) + 6
        out = text.split("\n")
        for ln in out:
            d.text((N_TX + off, y), ln, font=fb, fill=N_INK)
            y += _NOTES["lh"]
        if where == "row" and r == len(rows) - 1 and blink:
            cx = N_TX + off + d.textlength(out[-1], font=fb) + 5
            d.rectangle([cx, y - _NOTES["lh"] + 2, cx + 5, y - 4], fill=VIOLET)
        y += 26
    if y > N_KEYS_Y:
        raise RuntimeError("note_items run under the keyboard: shorten or drop one")
    img.paste(kb[0], (0, N_KEYS_Y))
    if key in kb[1]:
        ki, kx, ky = kb[1][key]
        img.paste(ki, (kx, ky))
    return img


_TICKS = {}


def _tick(scale):
    if scale not in _TICKS:
        _TICKS[scale] = _notes_tick(scale)
    return _TICKS[scale]


# ── Battery Reel (reel_style "battery") ───────────────────────────────────────
# "The 5 stages of being …" told as one big battery draining: the level IS the joke.
# Fields: stages_title, stages [{pct, text}] (first is full), stages_end {pct, text} (recharging).
B_BOX = (250, 640, 830, 1330)          # the battery body, clear of Instagram's side and bottom buttons


def _mix(a, b, t):
    return tuple(int(x + (y - x) * t) for x, y in zip(a, b))


def _battery_color(pct):
    if pct >= 50:
        return _mix((176, 132, 226), VIOLET, (pct - 50) / 50)
    return _mix((226, 62, 92), (176, 132, 226), pct / 50)


def _ease(t):
    return 1 - (1 - t) ** 3


def battery_timeline(post, fps=30):
    """One state per frame: (level, caption, caption_alpha, step, charging, shake)."""
    st, end, fr = post["stages"], post["stages_end"], []
    lvl = float(st[0]["pct"])
    fr += [(lvl, st[0]["text"], 1.0, 1, False, 0)] * int(fps * 1.9)
    for n, s in enumerate(st[1:], 2):
        a = lvl
        for i in range(1, 19):
            t = _ease(i / 18)
            fr.append((a + (s["pct"] - a) * t, s["text"], min(1, i / 7), n, False, 0))
        lvl = float(s["pct"])
        hold = int(fps * (1.0 + len(s["text"].split()) * .13))
        low = lvl <= 5
        fr += [(lvl, s["text"], 1.0, n, False, (i % 24 < 8) * (1 if i % 4 < 2 else -1) if low else 0)
               for i in range(hold + (12 if low else 0))]
    a = lvl
    for i in range(1, 46):
        fr.append((a + (end["pct"] - a) * _ease(i / 45), end["text"], min(1, i / 7), 0, True, 0))
    return fr + [(float(end["pct"]), end["text"], 1.0, 0, True, 0)] * int(fps * 1.9)


def battery_frame(post, state):
    lvl, text, alpha, step, charging, shake = state
    low = lvl <= 15 and not charging
    bg = _mix(CREAM, (253, 226, 232), 1 - lvl / 15) if low else CREAM
    img = Image.new("RGB", (W, H_TALL), bg)
    d = ImageDraw.Draw(img)
    f, lines, lh = fit(d, post["stages_title"], SANS_BOLD, 860, 230, 84, 60, 1.16)
    draw_lines(d, lines, f, 0, 250, lh, N_INK, "center", W)
    x0, y0, x1, y1 = B_BOX
    x0, x1 = x0 + shake * 9, x1 + shake * 9
    k = 2                                   # antialias the battery on its own small tile
    bw, bh = x1 - x0, y1 - y0
    t = Image.new("RGB", (bw * k, (bh + 50) * k), bg)
    b = ImageDraw.Draw(t)
    b.rounded_rectangle([bw * k * .34, 0, bw * k * .66, 80 * k], 22 * k, fill=N_INK)
    b.rounded_rectangle([0, 40 * k, bw * k - 1, (bh + 50) * k - 1], 92 * k, fill=N_INK)
    b.rounded_rectangle([18 * k, 58 * k, (bw - 18) * k, (bh + 32) * k], 76 * k, fill=(255, 255, 255))
    inner = Image.new("L", t.size, 0)
    ImageDraw.Draw(inner).rounded_rectangle([34 * k, 74 * k, (bw - 34) * k, (bh + 16) * k], 62 * k, fill=255)
    top = (bh + 16) * k - (bh - 58) * k * max(lvl, 3) / 100
    level = Image.new("L", t.size, 0)
    ImageDraw.Draw(level).rectangle([0, top, bw * k, (bh + 50) * k], fill=255)
    col = _battery_color(100 if charging else lvl)
    t.paste(Image.new("RGB", t.size, col), (0, 0), ImageChops.multiply(inner, level))
    # the number, white where the fill covers it and ink where it doesn't
    num, fn = f"{round(lvl)}%", font(SANS_BOLD, 150 * k)
    mask = Image.new("L", t.size, 0)
    ImageDraw.Draw(mask).text((bw * k / 2, (bh / 2 + 45) * k), num, font=fn, fill=255, anchor="mm")
    t.paste(Image.new("RGB", t.size, N_INK), (0, 0), mask)
    t.paste(Image.new("RGB", t.size, (255, 255, 255)), (0, 0), ImageChops.multiply(mask, level))
    if charging:
        cx, cy = bw * k / 2, (bh / 2 + 235) * k
        bolt = [(12, -74), (-40, 12), (-6, 12), (-14, 74), (40, -16), (6, -16)]
        b.polygon([(cx + px * k * .95, cy + py * k * .95) for px, py in bolt], fill=(255, 255, 255))
    img.paste(t.resize((bw, bh + 50), Image.LANCZOS), (x0, y0 - 50))
    f, lines, lh = fit(d, text, SANS_SEMI, 800, 170, 66, 48, 1.2)
    ink = _mix(bg, N_INK, alpha)
    y = 1382
    draw_lines(d, lines, f, 0, y, lh, ink, "center", W)
    n = len(post["stages"])
    for i in range(n):                      # progress dots under the title
        cx = W / 2 + (i - (n - 1) / 2) * 44
        on = i < step or step == 0
        d.ellipse([cx - 9, 516, cx + 9, 534], fill=VIOLET if on else LAVENDER)
    wordmark(d, 0, 172, VIOLET, 46, "center", W)
    return img


def encode_reel(images, week, n):
    """Pipe raw frames to one ffmpeg; identical consecutive states are drawn once."""
    rel = f"posts/{week}/reel_{n}.mp4"
    os.makedirs(os.path.dirname(rel), exist_ok=True)
    tmp = rel.replace(".mp4", ".part.mp4")
    enc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                            "-s", f"{W}x{H_TALL}", "-r", "30", "-i", "-", "-c:v", "libx264", "-preset", "veryfast",
                            "-crf", "17", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", tmp],
                           stdin=subprocess.PIPE)
    last, raw = None, None
    for sig, draw in images:
        if sig != last:
            raw, last = draw().tobytes(), sig
        enc.stdin.write(raw)
    enc.stdin.close()
    if enc.wait() != 0:
        raise RuntimeError("ffmpeg failed on the reel")
    os.replace(tmp, rel)
    return [rel]


def render_battery_reel(post, week, n):
    post.pop("broll", None)
    return encode_reel(((st, lambda st=st: battery_frame(post, st)) for st in battery_timeline(post)), week, n)


def render_notes_reel(post, week, n):
    post.pop("broll", None)
    kb = _notes_keyboard()
    return encode_reel((((st, (i // 15) % 2), lambda st=st, i=i: notes_frame(st, kb, i))
                        for i, st in enumerate(notes_timeline(post))), week, n)


# ── Dawn Reel (reel_style "dawn") ─────────────────────────────────────────────
# A quote over a drawn sky that goes from night to morning while its lines appear.
# Fields: quote_lines [2-3 parts], attribution, kicker.
def render_dawn_reel(post, week, n, only=None):
    import cv2
    import numpy as np
    rng = np.random.default_rng(seed_for(week, post.get("label", "")))
    dur, fps = 12.0, 30
    total = int(dur * fps)
    stops = [0, .42, .68, 1]
    night = [(24, 16, 58), (46, 30, 98), (84, 56, 142), (120, 84, 170)]
    dawn = [(92, 66, 152), (158, 104, 178), (238, 150, 170), (255, 206, 168)]
    ys = np.linspace(0, 1, H_TALL)

    def column(cols):
        return np.stack([np.interp(ys, stops, [c[i] for c in cols]) for i in range(3)], 1)
    c0, c1 = column(night), column(dawn)
    stars = np.zeros((H_TALL, W), np.uint8)
    for _ in range(170):
        x, y = int(rng.integers(0, W)), int(rng.integers(0, 1150))
        if 320 < y < 780 and 90 < x < W - 90:
            continue                                           # keep stars off the words
        cv2.circle(stars, (x * 16, y * 16), int(rng.uniform(10, 34)), int(rng.integers(90, 235)), -1, cv2.LINE_AA, 4)
    # misty ridges, far to near
    ridges = []
    xs = np.arange(-60, W + 61, 6)
    for j, (base, amp, cn, cd) in enumerate([
            (1250, 60, (96, 68, 150), (222, 146, 178)), (1345, 75, (74, 50, 128), (180, 112, 172)),
            (1465, 85, (54, 35, 102), (130, 80, 156)), (1610, 95, (36, 22, 76), (84, 50, 122)),
            (1765, 80, (22, 13, 52), (48, 27, 84))]):
        ph = rng.uniform(0, 6.28, 4)
        top = base - amp * (np.sin(xs / 210 + ph[0]) * .55 + np.sin(xs / 97 + ph[1]) * .28
                            + np.sin(xs / 43 + ph[2]) * .11 + np.sin(xs / 19 + ph[3]) * .035)
        pts = np.concatenate([np.stack([xs, top], 1), [[W + 60, H_TALL + 80], [-60, H_TALL + 80]]])
        m = np.zeros((H_TALL, W), np.uint8)
        cv2.fillPoly(m, [np.round(pts * 16).astype(np.int32)], 255, cv2.LINE_AA, 4)
        fade = np.clip((np.arange(H_TALL) - base + amp) / 330, 0, 1)      # mist pools at each ridge's foot
        ridges.append((m, cn, cd, fade, 5 + 6 * j))
    yy, xx = np.mgrid[0:H_TALL // 4, 0:W // 4].astype(np.float32)
    grain = rng.integers(0, 7, (H_TALL, W, 1), dtype=np.uint8).repeat(3, 2)

    layers, pad = [], 96
    probe = ImageDraw.Draw(Image.new("L", (1, 1)))
    parts = post["quote_lines"]
    f, _, lh = fit(probe, "\n".join(parts), SERIF_BOLD, W - 2 * pad, 640, 88, 60, 1.2)
    y = 340
    for j, part in enumerate(parts):
        L = Image.new("RGBA", (W, H_TALL), (0, 0, 0, 0))
        d = ImageDraw.Draw(L)
        lines = wrap(d, part, f, W - 2 * pad)
        if j == 0:
            kicker(d, post.get("kicker"), pad, 236, (255, 255, 255, 235), 30, "center", W - 2 * pad)
        y = draw_lines(d, lines, f, pad, y, lh, (255, 255, 255, 255), "center", W - 2 * pad) + 30
        if j == len(parts) - 1:
            fa = font(SERIF_ITALIC, 44)
            t = f"– {clean(post.get('attribution', ''))}"
            d.text(((W - d.textlength(t, font=fa)) / 2, y + 12), t, font=fa, fill=(255, 255, 255, 240))
        sh = L.getchannel("A").resize((W // 4, H_TALL // 4)).filter(ImageFilter.GaussianBlur(5)).resize((W, H_TALL))
        a = np.asarray(L.getchannel("A"))
        layers.append((cv2.merge([a] * 3), cv2.merge([np.asarray(sh)] * 3)))
    wm = Image.new("L", (W, H_TALL), 0)
    wordmark(ImageDraw.Draw(wm), 0, 1500, 235, 46, "center", W)
    wm = cv2.merge([np.asarray(wm)] * 3)
    starts = [-1.0, 3.4, 5.6][:len(layers)]
    white = np.full((H_TALL, W, 3), 255, np.uint8)
    plum = np.full((H_TALL, W, 3), (40, 20, 70), np.uint8)

    def over(img, color, alpha):
        inv = cv2.bitwise_not(alpha)
        return cv2.add(cv2.multiply(img, inv, scale=1 / 255), cv2.multiply(color, alpha, scale=1 / 255))

    def frame(i):
        t = i / fps
        g = min(1, max(0, (t - .6) / 8.2))
        g = g * g * (3 - 2 * g)
        col = np.clip(c0 + (c1 - c0) * g, 0, 255).astype(np.uint8)
        img = cv2.resize(col[:, None, :], (W, H_TALL), interpolation=cv2.INTER_NEAREST)
        sv = max(0, 1 - g * 1.6)
        if sv > 0:
            img = cv2.add(img, cv2.merge([cv2.convertScaleAbs(stars, alpha=sv * (.92 + .08 * math.sin(t * 3)))] * 3))
        sy = 1390 - 135 * g                                    # the sun clears the far ridge
        r = np.sqrt((xx * 4 - 640) ** 2 + (yy * 4 - sy) ** 2)
        halo = (np.exp(-(r / 330) ** 1.4) * 125 * g)[..., None] * np.array([1, .72, .46], np.float32)
        img = cv2.add(img, cv2.resize(np.clip(halo, 0, 255).astype(np.uint8), (W, H_TALL), interpolation=cv2.INTER_CUBIC))
        sun = np.zeros((H_TALL, W), np.uint8)
        cv2.circle(sun, (640 * 16, int(sy * 16)), 82 * 16, int(255 * min(1, g * 2)), -1, cv2.LINE_AA, 4)
        img = over(img, np.full_like(img, (255, 236, 206)), cv2.merge([sun] * 3))
        for m, cn, cd, fade, drift in ridges:
            base = np.array(cn) + (np.array(cd) - np.array(cn)) * g
            mist = base + (col[1240] .astype(float) - base) * .42
            rc = (base + (mist - base) * fade[:, None]).astype(np.uint8)
            M = np.float32([[1, 0, 0], [0, 1, drift * (t / dur)]])
            a = cv2.warpAffine(m, M, (W, H_TALL), borderMode=cv2.BORDER_REPLICATE)
            img = over(img, cv2.resize(rc[:, None, :], (W, H_TALL), interpolation=cv2.INTER_NEAREST), cv2.merge([a] * 3))
        img = cv2.add(img, grain)
        for (a, sh), t0 in zip(layers, starts):
            k = min(1, max(0, (t - t0) / .9))
            if k > 0:
                img = over(img, plum, cv2.convertScaleAbs(sh, alpha=.62 * k))
                img = over(img, white, cv2.convertScaleAbs(a, alpha=k))
        return over(img, white, wm)
    if only is not None:
        return [frame(i) for i in only]
    post.pop("broll", None)
    return encode_reel(((i, lambda i=i: frame(i)) for i in range(total)), week, n)


def render_reel(post, week, n):
    if post.get("reel_style") == "notes":
        return render_notes_reel(post, week, n)
    if post.get("reel_style") == "battery":
        return render_battery_reel(post, week, n)
    if post.get("reel_style") == "dawn":
        return render_dawn_reel(post, week, n)
    pick = pick_broll(post)
    src = f"/tmp/zenie_broll_{n}.mp4"
    with urllib.request.urlopen(urllib.request.Request(pick["url"], headers=UA), timeout=120) as r, open(src, "wb") as f:
        f.write(r.read())
    words = len(clean(post.get("quote") or post.get("overlay_text") or "").split())
    dur = max(7, min(12, round(3 + words * 0.35)))
    png = f"/tmp/zenie_reel_overlay_{n}.png"
    faces = face_boxes(src, dur) if post.get("reel_style", "pov") != "quote" else []
    reel_overlay_png(post, png, faces)
    rel = f"posts/{week}/reel_{n}.mp4"
    os.makedirs(os.path.dirname(rel), exist_ok=True)
    fc = ("[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,"
          "eq=brightness=-0.04:saturation=0.92,fps=30[base];[base][1:v]overlay=0:0,"
          f"fade=t=in:st=0:d=0.4,fade=t=out:st={dur - 0.5}:d=0.5[v]")
    cmd = ["ffmpeg", "-y", "-stream_loop", "-1", "-t", str(dur), "-i", src, "-i", png,
           "-filter_complex", fc, "-map", "[v]", "-t", str(dur), "-c:v", "libx264",
           "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", rel]
    subprocess.run(cmd, check=True, capture_output=True)
    if os.path.getsize(rel) < 100_000:
        raise RuntimeError("rendered reel too small")
    post["broll"] = {"id": pick["id"], "page": pick["page"], "query": pick["query"]}
    return [rel]


def mark_broll_used(post, week):
    b = post.get("broll")
    if not b:
        return
    data = load_used_broll()
    if not any(u.get("id") == b["id"] for u in data["used"]):
        data["used"].append({"id": b["id"], "page": b["page"], "week": week, "label": post.get("label", "")})
        json.dump(data, open(USED_BROLL_PATH, "w"), indent=2)


# ── main ──────────────────────────────────────────────────────────────────────
RENDERERS = {"text card": render_text_card, "carousel": render_carousel,
             "reel": render_reel, "story": render_story}


def cdn(rel):
    # GitHub Pages, not jsDelivr: jsDelivr stopped fetching this repo (2026-11-16,
    # "Failed to fetch ... from GitHub" once the repo outgrew its size limit).
    return f"https://isabelhoppmann.github.io/ART-Lab-Social-Media/{rel}"


def main():
    state = json.load(open(STATE_PATH))
    CURRENT_STATE.update(state)
    week = state.get("week_date", "")
    changed = False
    posts = sorted(state.get("posts", []), key=lambda p: (p.get("post_type") or "").lower() == "story")
    for post in posts:
        ptype = (post.get("post_type") or "").strip().lower()
        if ptype not in HANDLED:
            continue
        needs = bool(post.get("needs_render")) or (not post.get("media_url") and not post.get("nothing_to_render"))
        if not needs:
            continue
        label = post.get("label", "")
        m = re.search(r"\d+", label)
        n = m.group(0) if m else "1"
        print(f"Rendering {label} ({ptype})")
        try:
            files = RENDERERS[ptype](post, week, n)
            post["media_urls"] = [cdn(f) for f in files]
            # A Story made only of "share the live post" frames has no images (Isabel, 2026-12-02).
            post["media_url"] = post["media_urls"][0] if files else None
            if files:
                post.pop("nothing_to_render", None)
            else:
                post["nothing_to_render"] = True
            post["skipped"] = False
            post.pop("skip_reason", None)
            post["slack_posted"] = False
            if post.get("needs_render"):
                post["revised"] = True
            post.pop("needs_render", None)
            if ptype == "reel":
                mark_broll_used(post, week)
                if post.get("reel_style") == "quote" and post.get("quote"):
                    try:
                        sys.path.insert(0, HERE)
                        from regenerate_quotes import mark_quote_used
                        mark_quote_used(post["quote"], post.get("attribution", ""), week, label)
                    except Exception as e:
                        print(f"  (could not mark quote used: {e})")
            print(f"  OK {label}: {len(files)} file(s)")
        except Exception as e:
            print(f"  FAILED {label}: {e}")
            traceback.print_exc()
            post["skipped"] = True
            post["skip_reason"] = str(e)[:300]
            post.pop("needs_render", None)
        changed = True
    if changed:
        json.dump(state, open(STATE_PATH, "w"), indent=2, ensure_ascii=False)
        print("render_zenie_formats: updated review-state.json + assets")
    else:
        print("render_zenie_formats: nothing to render")


if __name__ == "__main__":
    main()
