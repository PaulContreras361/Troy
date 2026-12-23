"""Troy makes animated GIFs — like Claude does for Paul.

Troy's brain describes the GIF as a list of scenes; this file draws it with Pillow:
  * Paul's photos (or a GIF he sends) as scenes, with moves: zoom in/out, pan, Ken Burns;
  * cross-fades between scenes;
  * text that fades, slides up, or types on — with outline or a box behind it;
  * edit a GIF he sent: resize, speed up/slow down, trim, reverse, add captions;
  * plain-color title cards.
Real photos only — no cartoon characters (Paul's rule unless the GIF is for kids).
It can't invent new photo-real people or cut people out of photos.

Paul's files from the chat are remembered by name (remember_uploads); the tool refers to
them by that name. The finished GIF is handed to app.py with take_made().
"""

import io
import math

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageSequence

from troy_visit import visit_dict, visit_list

MAX_SIDE = 800
MAX_FRAMES = 360
MAX_BYTES = 12_000_000
_uploads = visit_dict("troy_gif_uploads")      # name -> bytes (images and GIFs Paul sent this visit)
_made = visit_list("troy_gif_made")         # [(filename, bytes)] made during this turn


def remember_uploads(files):
    for f in files or []:
        if str(f.get("mime", "")).startswith("image/"):
            _uploads[f["name"]] = f["data"]
            if len(_uploads) > 40:
                _uploads.pop(next(iter(_uploads)))


def take_made():
    out = list(_made)
    _made.clear()
    return out


def handles(name):
    return name in ("make_gif", "gif_list_files")


# ---- helpers ----------------------------------------------------------------
def _color(c, default=(0, 0, 0)):
    if not c:
        return default
    if isinstance(c, (list, tuple)):
        return tuple(int(v) for v in c[:4])
    c = str(c).strip().lstrip("#")
    named = {"white": "ffffff", "black": "000000", "red": "e53935", "blue": "1e88e5",
             "green": "43a047", "yellow": "fdd835", "orange": "fb8c00", "gray": "9e9e9e",
             "grey": "9e9e9e", "navy": "1a237e", "gold": "ffc107"}
    c = named.get(c.lower(), c)
    try:
        if len(c) == 3:
            c = "".join(ch * 2 for ch in c)
        v = tuple(int(c[i:i + 2], 16) for i in range(0, len(c), 2))
        return v if len(v) in (3, 4) else default
    except ValueError:
        return default


def _font(size, bold=True):
    names = (["DejaVuSans-Bold.ttf", "arialbd.ttf", "Arial Bold.ttf", "LiberationSans-Bold.ttf"]
             if bold else ["DejaVuSans.ttf", "arial.ttf", "Arial.ttf", "LiberationSans-Regular.ttf"])
    for n in names:
        try:
            return ImageFont.truetype(n, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _find(name):
    if not name:
        return None
    if name in _uploads:
        return _uploads[name]
    low = name.lower()
    for k, v in _uploads.items():          # forgiving match: "photo1" -> "photo1.jpg"
        if k.lower() == low or k.lower().startswith(low) or low in k.lower():
            return v
    raise ValueError(f"no file named '{name}' — Paul's files this visit: {', '.join(_uploads) or 'none'}")


def _frames_of(data):
    """All frames (RGB) and per-frame ms of an image or GIF."""
    im = Image.open(io.BytesIO(data))
    frames, durs = [], []
    for fr in ImageSequence.Iterator(im):
        frames.append(ImageOps.exif_transpose(fr.convert("RGBA")).convert("RGB"))
        durs.append(int(fr.info.get("duration", im.info.get("duration", 100)) or 100))
        if len(frames) >= MAX_FRAMES:
            break
    return frames, durs


def _fit(img, W, H, fit, zoom=1.0, cx=0.5, cy=0.5, bg=(0, 0, 0)):
    """Place img on a W×H canvas. cover = fill (crop), contain = whole picture."""
    iw, ih = img.size
    scale = (max(W / iw, H / ih) if fit != "contain" else min(W / iw, H / ih)) * zoom
    nw, nh = max(1, round(iw * scale)), max(1, round(ih * scale))
    big = img.resize((nw, nh), Image.LANCZOS)
    canvas = Image.new("RGB", (W, H), bg)
    x = round((W - nw) * cx) if nw > W else (W - nw) // 2
    y = round((H - nh) * cy) if nh > H else (H - nh) // 2
    canvas.paste(big, (x, y))
    return canvas


def _move(effect, t):
    """-> zoom, cx, cy for progress t (0..1)."""
    e = (effect or "none").lower()
    ease = 0.5 - 0.5 * math.cos(math.pi * t)
    if e == "zoom_in":
        return 1.0 + 0.25 * ease, 0.5, 0.5
    if e == "zoom_out":
        return 1.25 - 0.25 * ease, 0.5, 0.5
    if e == "pan_left":
        return 1.15, 1 - ease, 0.5
    if e == "pan_right":
        return 1.15, ease, 0.5
    if e == "pan_up":
        return 1.15, 0.5, 1 - ease
    if e == "pan_down":
        return 1.15, 0.5, ease
    if e == "ken_burns":
        return 1.0 + 0.2 * ease, 0.3 + 0.4 * ease, 0.4 + 0.2 * ease
    return 1.0, 0.5, 0.5


def _draw_text(frame, tx, t_sec, scene_len):
    start = float(tx.get("start", 0) or 0)
    end = float(tx.get("end", scene_len) or scene_len)
    if not (start <= t_sec <= end):
        return frame
    W, H = frame.size
    size = int(tx.get("size") or max(14, H // 10))
    font = _font(size, tx.get("bold", True))
    text = str(tx.get("text", ""))
    anim = (tx.get("animate") or "none").lower()
    p = min(1.0, (t_sec - start) / 0.6) if anim != "none" else 1.0
    if anim == "typewriter":
        text = text[:max(1, int(len(text) * min(1.0, (t_sec - start) / max(0.3, 0.06 * len(text)))))]
    # wrap to the frame width
    draw = ImageDraw.Draw(frame)
    lines, maxw = [], W * 0.9
    for para in text.split("\n"):
        cur = ""
        for word in para.split(" "):
            test = (cur + " " + word).strip()
            if draw.textlength(test, font=font) <= maxw or not cur:
                cur = test
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
    lh = int(size * 1.2)
    bw = int(max(draw.textlength(l, font=font) for l in lines)) if lines else 0
    bh = lh * len(lines)
    xs, ys = (tx.get("x") or "center").lower(), (tx.get("y") or "bottom").lower()
    pad = max(8, size // 3)
    x = {"left": pad, "right": W - bw - pad}.get(xs, (W - bw) // 2)
    y = {"top": pad, "middle": (H - bh) // 2}.get(ys, H - bh - pad)
    if anim == "slide_up":
        y += int((1 - p) * H * 0.15)
    alpha = p if anim in ("fade", "slide_up") else 1.0
    layer = Image.new("RGBA", frame.size, (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    if tx.get("box"):
        bc = _color(tx.get("box"), (0, 0, 0))
        ba = bc[3] if len(bc) == 4 else 170
        ld.rounded_rectangle([x - pad, y - pad // 2, x + bw + pad, y + bh + pad // 2],
                             radius=pad // 2, fill=bc[:3] + (int(ba * alpha),))
    col = _color(tx.get("color"), (255, 255, 255))[:3]
    oc = tx.get("outline", None if tx.get("box") else "black")
    for i, line in enumerate(lines):
        lx = x + (bw - draw.textlength(line, font=font)) / 2 if xs == "center" else x
        kw = {}
        if oc:
            kw = {"stroke_width": max(1, size // 14), "stroke_fill": _color(oc)[:3] + (int(255 * alpha),)}
        ld.text((lx, y + i * lh), line, font=font, fill=col + (int(255 * alpha),), **kw)
    return Image.alpha_composite(frame.convert("RGBA"), layer).convert("RGB")


# ---- the tool ---------------------------------------------------------------
def make_gif(a):
    scenes = a.get("scenes") or []
    if not scenes:
        return "Give at least one scene."
    fps = max(2, min(30, int(a.get("fps") or 12)))
    bg = _color(a.get("background"), (0, 0, 0))[:3]
    # canvas size: given, else the first picture's shape, capped at MAX_SIDE
    W, H = a.get("width"), a.get("height")
    first_img = next((s.get("image") for s in scenes if s.get("image")), None)
    if not (W and H):
        if first_img:
            iw, ih = Image.open(io.BytesIO(_find(first_img))).size
        else:
            iw, ih = 640, 360
        sc = min(1.0, MAX_SIDE / max(iw, ih))
        W, H = W or round(iw * sc), H or round(ih * sc)
    W, H = int(min(MAX_SIDE, max(32, W))), int(min(MAX_SIDE, max(32, H)))

    frames, durs = [], []
    for s in scenes:
        texts = s.get("texts") or []
        fit = s.get("fit", "cover")
        sbg = _color(s.get("background"), bg)[:3]
        src = _frames_of(_find(s["image"])) if s.get("image") else ([Image.new("RGB", (W, H), sbg)], [100])
        sf, sd = src
        animated = len(sf) > 1
        if animated:          # a GIF Paul sent: keep its own frames
            speed = float(s.get("speed") or 1.0)
            a0 = int(s.get("trim_start_frame") or 0)
            a1 = int(s.get("trim_end_frame") or len(sf))
            sf, sd = sf[a0:a1], sd[a0:a1]
            if s.get("reverse"):
                sf, sd = sf[::-1], sd[::-1]
            sd = [max(20, int(d / max(0.1, speed))) for d in sd]
            total = sum(sd) / 1000
            t = 0.0
            for fr, d in zip(sf, sd):
                img = _fit(fr, W, H, fit, bg=sbg)
                for tx in texts:
                    img = _draw_text(img, tx, t, total)
                frames.append(img)
                durs.append(d)
                t += d / 1000
        else:
            secs = max(0.2, min(20.0, float(s.get("seconds") or 2.0)))
            n = max(1, round(secs * fps))
            for i in range(n):
                tt = i / max(1, n - 1)
                z, cx, cy = _move(s.get("effect"), tt)
                img = _fit(sf[0], W, H, fit, z, cx, cy, sbg)
                for tx in texts:
                    img = _draw_text(img, tx, i / fps, secs)
                frames.append(img)
                durs.append(round(1000 / fps))
        s["_end"] = len(frames)
        if len(frames) > MAX_FRAMES:
            return f"Too long: over {MAX_FRAMES} frames. Use fewer seconds, lower fps, or fewer scenes."

    # cross-fades: blend the last frame of a scene into the first of the next
    out_f, out_d, start = [], [], 0
    for k, s in enumerate(scenes):
        seg_f, seg_d = frames[start:s["_end"]], durs[start:s["_end"]]
        if k > 0 and (s.get("transition") or a.get("transition")) == "fade" and out_f:
            steps = max(2, fps // 3)
            last = out_f[-1]
            for j in range(1, steps + 1):
                out_f.append(Image.blend(last, seg_f[0], j / (steps + 1)))
                out_d.append(round(1000 / fps))
        out_f += seg_f
        out_d += seg_d
        start = s["_end"]

    if (a.get("fade_out") or False) and out_f:
        last = out_f[-1]
        black = Image.new("RGB", last.size, (0, 0, 0))
        for j in range(1, fps // 2 + 1):
            out_f.append(Image.blend(last, black, j / (fps // 2)))
            out_d.append(round(1000 / fps))

    data = _encode(out_f, out_d, a.get("loop", True))
    while len(data) > MAX_BYTES and out_f[0].size[0] > 200:   # too big: shrink and retry
        out_f = [f.resize((int(f.width * 0.8), int(f.height * 0.8)), Image.LANCZOS) for f in out_f]
        data = _encode(out_f, out_d, a.get("loop", True))
    name = str(a.get("filename") or "troy.gif").replace("/", "_").replace("\\", "_")
    if not name.lower().endswith(".gif"):
        name += ".gif"
    _made.append((name, data))
    secs = sum(out_d) / 1000
    return (f"Made {name}: {out_f[0].width}×{out_f[0].height}, {len(out_f)} frames, {secs:.1f} s, "
            f"{len(data) / 1e6:.1f} MB. It shows under your reply with a Download button. "
            "You can't see it yourself — say what you built, not how it looks.")


def _encode(frames, durs, loop=True):
    pal = [f.quantize(colors=255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG)
           for f in frames]
    buf = io.BytesIO()
    kw = {"loop": 0} if loop else {}
    pal[0].save(buf, format="GIF", save_all=True, append_images=pal[1:], duration=durs,
                optimize=True, disposal=2, **kw)
    return buf.getvalue()


def run(name, args):
    try:
        if name == "gif_list_files":
            if not _uploads:
                return "Paul hasn't sent any pictures or GIFs this visit."
            out = []
            for k, v in _uploads.items():
                im = Image.open(io.BytesIO(v))
                out.append(f"{k}: {im.width}×{im.height}, {getattr(im, 'n_frames', 1)} frame(s)")
            return "\n".join(out)
        return make_gif(args or {})
    except Exception as e:
        return f"Couldn't make the GIF: {e}"


_TEXT = {"type": "object", "properties": {
    "text": {"type": "string"},
    "x": {"type": "string", "enum": ["left", "center", "right"]},
    "y": {"type": "string", "enum": ["top", "middle", "bottom"]},
    "size": {"type": "integer", "description": "font px; default about 1/10 of the height"},
    "color": {"type": "string", "description": "hex like #ffffff or a name"},
    "outline": {"type": "string", "description": "outline color; default black unless box is set"},
    "box": {"type": "string", "description": "box color behind the text, hex with optional alpha e.g. #000000aa"},
    "bold": {"type": "boolean"},
    "start": {"type": "number", "description": "seconds into the scene it appears"},
    "end": {"type": "number", "description": "seconds into the scene it disappears"},
    "animate": {"type": "string", "enum": ["none", "fade", "slide_up", "typewriter"]}},
    "required": ["text"]}

TOOLS = [
    {"name": "gif_list_files", "description": "List the pictures and GIFs Paul sent this visit (names, sizes, frame counts) to use in make_gif.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "make_gif", "description": (
        "Make an animated GIF for Paul. Scenes play in order. A scene is one of Paul's photos (with a "
        "move: zoom_in, zoom_out, pan_left/right/up/down, ken_burns), one of his GIFs (its own frames; "
        "speed, trim, reverse), or a plain color card (no image). Each scene can have text overlays. "
        "Use transition 'fade' for cross-fades. To edit a GIF he sent: one scene with that GIF plus "
        "width/height, speed, trim or texts. The GIF appears under your reply with a Download button."),
     "input_schema": {"type": "object", "properties": {
         "filename": {"type": "string", "description": "e.g. sas_shoes_ad.gif"},
         "width": {"type": "integer", "description": "px, max 800; default from the first picture"},
         "height": {"type": "integer"},
         "fps": {"type": "integer", "description": "frames per second for photo/color scenes, 2-30, default 12"},
         "loop": {"type": "boolean", "description": "loop forever (default true)"},
         "background": {"type": "string", "description": "default color for empty space and color cards"},
         "transition": {"type": "string", "enum": ["cut", "fade"], "description": "default between scenes"},
         "fade_out": {"type": "boolean", "description": "fade to black at the end"},
         "scenes": {"type": "array", "items": {"type": "object", "properties": {
             "image": {"type": "string", "description": "name of a picture or GIF Paul sent; leave out for a color card"},
             "seconds": {"type": "number", "description": "length for a photo or color card (default 2)"},
             "effect": {"type": "string", "enum": ["none", "zoom_in", "zoom_out", "pan_left", "pan_right",
                                                   "pan_up", "pan_down", "ken_burns"]},
             "fit": {"type": "string", "enum": ["cover", "contain"], "description": "cover fills (crops), contain shows it all"},
             "background": {"type": "string"},
             "transition": {"type": "string", "enum": ["cut", "fade"], "description": "into this scene"},
             "speed": {"type": "number", "description": "for a GIF: 2 = twice as fast, 0.5 = half speed"},
             "trim_start_frame": {"type": "integer"}, "trim_end_frame": {"type": "integer"},
             "reverse": {"type": "boolean"},
             "texts": {"type": "array", "items": _TEXT}}}}},
         "required": ["scenes"]}},
]

SYSTEM_NOTE = """
GIFS: You can make animated GIFs for Paul with make_gif (and gif_list_files to see his pictures).
Use his own photos/GIFs; plain color title cards are fine. Real photos only — no cartoon or drawn
characters unless the GIF is for kids. You can't invent new photo-real people, cut people out of
photos, or paste a person into a scene — say so plainly and offer what you can do. If someone real
will appear in an ad or be shown to others, make sure Paul has their OK. After making one, say in a
line or two what's in it (scenes, length, text) — it appears under your reply with a Download button.
"""


def selftest():
    _uploads.clear()
    im = Image.new("RGB", (400, 300), (30, 120, 200))
    b = io.BytesIO()
    im.save(b, "JPEG")
    remember_uploads([{"name": "photo.jpg", "mime": "image/jpeg", "data": b.getvalue()}])
    r = run("make_gif", {"filename": "t", "fps": 8, "transition": "fade", "fade_out": True, "scenes": [
        {"seconds": 1, "background": "navy", "texts": [{"text": "Hello Paul", "animate": "typewriter", "y": "middle"}]},
        {"image": "photo", "seconds": 1.5, "effect": "ken_burns",
         "texts": [{"text": "Real photo", "box": "#000000aa", "animate": "slide_up"}]}]})
    assert r.startswith("Made t.gif"), r
    made = take_made()
    assert len(made) == 1 and made[0][1][:6] == b"GIF89a"
    g = Image.open(io.BytesIO(made[0][1]))
    assert g.n_frames > 15
    # edit that GIF: as an upload, speed it up and caption it
    remember_uploads([{"name": "in.gif", "mime": "image/gif", "data": made[0][1]}])
    r2 = run("make_gif", {"scenes": [{"image": "in.gif", "speed": 2, "reverse": True,
                                      "texts": [{"text": "Faster"}]}], "width": 200, "height": 150})
    assert r2.startswith("Made troy.gif"), r2
    assert Image.open(io.BytesIO(take_made()[0][1])).size == (200, 150)
    assert "no file named" in run("make_gif", {"scenes": [{"image": "nope.png"}]})
    return "troy_gif: 4/4 passed"


if __name__ == "__main__":
    print(selftest())
