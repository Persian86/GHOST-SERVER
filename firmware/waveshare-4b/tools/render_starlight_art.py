"""Draws the room screen's Ghost from the real starlight character the PC shows.

    xvfb-run -a python3 tools/render_starlight_art.py <desktop repo> [--preview out.png]

Writes main/ghost_art.bin (RGB565, no transparency) and main/ghost_art.h. Needs PyQt6, numpy and Pillow.

The screen can't draw him live, so every picture is a rectangle cut from one finished 480x480 scene: the sky, his
body, and small patches for each arm, his eyes and his mouth. Nothing is blended on the screen, and because patches
are cut in place they always line up.
"""
import argparse
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
os.environ.setdefault("QSG_RHI_BACKEND", "opengl")
_tmp = tempfile.TemporaryDirectory()
os.environ["GHOST_APPEARANCE_PATH"] = str(Path(_tmp.name) / "appearance.json")
import numpy as np
from PIL import Image, ImageFilter

MAIN = Path(__file__).resolve().parents[1] / "main"
SIZE, TALL, TOP = 480, 300, 42          # the screen, Ghost's height, and where his head starts
ARMS = [-.26, -.19, -.12, -.06, 0, .07, .15, .24, .33, .43, .54]      # low .. raised
GAZE_X, GAZE_Y = [-4, -2, 0, 2, 4], [-2.4, 0, 2.4]


def bayer(n):
    return np.zeros((1, 1)) if n == 1 else np.block([[4 * bayer(n // 2), 4 * bayer(n // 2) + 2],
                                                     [4 * bayer(n // 2) + 3, 4 * bayer(n // 2) + 1]])


DITHER = np.tile((bayer(8) + .5) / 64 - .5, (SIZE // 8, SIZE // 8))     # dark gradients band badly in 16-bit colour


def rgb565(scene):
    """Dithered by where each pixel is on the screen, so patches match what's under them."""
    out = []
    for channel, top in ((0, 31), (1, 63), (2, 31)):
        out.append(np.clip(np.floor(scene[..., channel] / 255 * top + .5 + DITHER * .9), 0, top).astype(np.uint16))
    return (out[0] << 11) | (out[1] << 5) | out[2]


def back(packed):
    return np.dstack([(packed >> 11) * 255 // 31, (packed >> 5 & 63) * 255 // 63, (packed & 31) * 255 // 31]).astype(np.uint8)


def sky(shade):
    """Deep space with a soft light behind him; stars keep clear of him and of the words."""
    y, x = np.mgrid[0:SIZE, 0:SIZE] / SIZE
    im = np.zeros((SIZE, SIZE, 3)) + (9, 9, 28)
    for (cx, cy), color, reach, much in (((.12, .1), (62, 86, 205), .62, .5), ((.95, .5), (146, 62, 190), .62, .5),
                                         ((.2, .95), (40, 74, 170), .55, .38), ((.5, .38), (96, 96, 220), .48, .42)):
        im += np.array(color) * (np.clip(1 - np.hypot(x - cx, y - cy) / reach, 0, 1) ** 1.8)[..., None] * much
    glow = np.asarray(shade.filter(ImageFilter.GaussianBlur(20)), float) / 255
    im += np.array((120, 128, 255)) * glow[..., None] * .34
    floor = np.exp(-(((x - .5) / .17) ** 2 + ((y - .742) / .016) ** 2))
    im += np.array((120, 110, 240)) * floor[..., None] * .22
    rng = np.random.default_rng(7)
    clear = np.asarray(shade.filter(ImageFilter.GaussianBlur(9)), float) < 6
    for i in range(170):
        px, py = rng.uniform(4, SIZE - 4, 2)
        if not clear[int(py), int(px)] or (py > 350 and 60 < px < 420):
            continue
        big = i % 13 == 0
        r = np.hypot(x * SIZE - px, y * SIZE - py)
        im += np.array((214, 222, 255) if i % 3 else (255, 226, 246)) * (np.exp(-(r / (1.5 if big else .8)) ** 2) * (1 if big else rng.uniform(.25, .7))
                        + (np.exp(-(r / 6) ** 2) * .22 if big else 0))[..., None]
    return np.clip(im, 0, 255)


class Stage:
    """The PC's character, held still while one thing at a time is posed."""
    POSE = dict(headTurn=0, headTilt=0, headPitch=0, leftArm=0, rightArm=0, clothLagX=0, clothLagZ=0, flutterX=0,
                flutterZ=0, flutterLift=0, gazeX=0, gazeY=0)
    REST = dict(faceJoy=0, faceCurious=0, faceWorried=0, faceSurprise=0, mouthOpen=0, mouthWide=0, speaking=False,
                ghostState="LISTENING", blinkAt=-10.)

    def __init__(self, desktop):
        sys.path.insert(0, str(desktop))
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QApplication, QWidget
        from core import ghost_appearance
        from core.ghost_scene import GhostScene
        ghost_appearance.set_value("starlight", True)
        self.wait, self.app, self.host = QTest.qWait, QApplication(sys.argv[:1]), QWidget()
        self.host.resize(1200, 1130)
        self.scene = GhostScene(self.host); self.scene.setGeometry(self.host.rect()); self.host.show()
        idle = lambda: self.scene.sync(True, "LISTENING", False, False, 0, 0, 0, 0)
        for _ in range(600):
            if idle():
                break
            self.wait(20)
        idle()
        self.root = self.scene.rootObject()
        for key, value in {"nextTrickAt": 1e4, "nextBlinkAt": 1e4, "wardrobeHat": "none"}.items():
            self.root.setProperty(key, value)
        self.wait(900); self.root.setProperty("animationActive", False); self.wait(300)
        self.seconds = float(self.root.property("seconds"))
        self.root.setProperty("bodyPose", dict(x=0, y=0, roll=0, yaw=0, pitch=0))
        self.root.setProperty("attention", dict(gaze=0, head=0, nod=0, energy=1, micro=0, rest=0, listen=0, think=0))
        self.box = None

    def shot(self, **how):
        pose = {**self.POSE, **{k: how.pop(k) for k in list(how) if k in self.POSE}}
        self.root.setProperty("pose", pose)
        if "shut" in how:                     # how far down his eyelids are
            lids = np.linspace(.001, .32, 300); x = lids / .32
            how["blinkAt"] = self.seconds - .22 * float(lids[np.argmin(abs(x * x * (3 - 2 * x) - how.pop("shut")))])
        for key, value in {**self.REST, **how}.items():
            self.root.setProperty(key, value)
        self.root.setProperty("reactionAt", -100.)      # a new state starts a nod; hold him still
        self.wait(60)
        for _ in range(2):
            im = self.scene.grabFramebuffer()
        im = im.convertToFormat(im.Format.Format_RGBA8888_Premultiplied)
        bits = im.constBits(); bits.setsize(im.sizeInBytes())
        a = np.frombuffer(bits, np.uint8).reshape(im.height(), im.bytesPerLine() // 4, 4)[:, :im.width()].copy()
        if self.box is None:
            ys, xs = np.where(a[..., 3] > 40)
            scale = TALL / (ys.max() + 1 - ys.min())
            middle = (xs.min() + xs.max() + 1) / 2
            side = SIZE / scale
            self.box = (middle - side / 2, ys.min() - TOP / scale, middle + side / 2, ys.min() - TOP / scale + side)
        pad = 400                             # the screen shows more sky than his window does
        a = np.pad(a, ((pad, pad), (pad, pad), (0, 0)))
        return np.asarray(Image.fromarray(a, "RGBA").resize((SIZE, SIZE), Image.LANCZOS, box=tuple(v + pad for v in self.box)), float)

    def close(self):
        self.host.close()


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("desktop"); ap.add_argument("--preview")
    args = ap.parse_args()
    stage = Stage(Path(args.desktop).resolve())
    stage.shot()
    stage.wait(1500)                          # his first pose is still settling
    plain = stage.shot()
    assert np.abs(stage.shot() - plain).max() < 3, "he's still moving"
    shade = Image.fromarray(plain[..., 3].astype(np.uint8))
    space = sky(shade)

    def scene(a):                             # his pixels are premultiplied; lift the dark glass so he reads across a room
        alpha = a[..., 3:] / 255
        color = np.minimum(255, a[..., :3] / np.maximum(alpha, 1 / 255))
        return space * (1 - alpha) + 255 * (color / 255) ** .74 * alpha

    base = scene(plain)
    ys, xs = np.where(plain[..., 3] > 2)
    parts = {"sky": [(0, 0, SIZE, SIZE, [space])],
             "body": [(xs.min() - 2, ys.min() - 2, xs.max() + 3, ys.max() + 3, [base])]}

    def box(frames, within, margin=3):
        """What changes across [frames], inside [within]."""
        moved = np.max([np.abs(f - base).max(axis=2) for f in frames], axis=0) > 5
        x0, y0, x1, y1 = within
        ry, rx = np.where(moved[y0:y1, x0:x1])
        return (max(x0, x0 + rx.min() - margin), max(y0, y0 + ry.min() - margin),
                min(x1, x0 + rx.max() + 1 + margin), min(y1, y0 + ry.max() + 1 + margin))

    def eased(frames, b, soft=3):
        """Fades each frame into the plain picture at the patch's edge, so no edge can show."""
        mask = np.zeros((SIZE, SIZE)); x0, y0, x1, y1 = b
        yy, xx = np.mgrid[0:SIZE, 0:SIZE]
        mask = np.clip(np.minimum.reduce([xx - x0 + 1, x1 - xx, yy - y0 + 1, y1 - yy]) / soft, 0, 1)[..., None]
        return [base + (f - base) * mask for f in frames]

    mid = SIZE // 2
    eyes = [scene(stage.shot(gazeX=x / 2.6, gazeY=-y / 2.6)) for y in GAZE_Y for x in GAZE_X]
    eyes += [scene(stage.shot(shut=s)) for s in (.45, .8, 1.)]
    eyes += [scene(stage.shot(faceJoy=.9)), scene(stage.shot(faceSurprise=.9)), scene(stage.shot(faceWorried=.9))]
    mouths = [scene(stage.shot(speaking=True, mouthOpen=o, mouthWide=w)) for o, w in ((.0, .1), (.16, .2), (.34, .3), (.56, .25), (.82, .1))]
    mouths += [base, scene(stage.shot(ghostState="THINKING"))]
    mouth_box = box(mouths, (mid - 50, TOP + 70, mid + 50, TOP + 140))
    eye_box = box(eyes, (mid - 75, TOP + 8, mid + 75, mouth_box[1]))
    lefts = [scene(stage.shot(leftArm=-a)) for a in ARMS]
    rights = [scene(stage.shot(rightArm=a)) for a in ARMS]
    print("arms move", box(lefts, (0, 0, SIZE, SIZE)), box(rights, (0, 0, SIZE, SIZE)), "eyes", box(eyes, (0, 0, SIZE, SIZE)), "mouth", box(mouths, (0, 0, SIZE, SIZE)))
    left_box = box(lefts, (0, 0, eye_box[0], SIZE))
    right_box = box(rights, (eye_box[2], 0, SIZE, SIZE))
    parts["eyes"] = [(*eye_box, eased(eyes, eye_box))]
    parts["mouth"] = [(*mouth_box, eased(mouths, mouth_box))]
    parts["arm_l"] = [(*left_box, eased(lefts, left_box))]
    parts["arm_r"] = [(*right_box, eased(rights, right_box))]
    stage.close()

    blob, lines = bytearray(), []
    flat = {}
    for name, [(x0, y0, x1, y1, frames)] in parts.items():
        x0, y0, x1, y1 = (int(v) for v in (x0, y0, x1, y1))
        x1 += (x1 - x0) % 2                   # whole 32-bit words a row
        flat[name] = (x0, y0, x1, y1, [rgb565(f)[y0:y1, x0:x1] for f in frames])
        up = name.upper()
        lines += [f"#define GHOST_ART_{up}_AT {len(blob)}", f"#define GHOST_ART_{up}_N {len(frames)}",
                  f"#define GHOST_ART_{up}_X {x0}", f"#define GHOST_ART_{up}_Y {y0}",
                  f"#define GHOST_ART_{up}_W {x1 - x0}", f"#define GHOST_ART_{up}_H {y1 - y0}"]
        for f in flat[name][4]:
            blob += f.astype("<u2").tobytes()
    lines += [f"#define GHOST_ART_BYTES {len(blob)}", f"#define GHOST_ART_GAZE_COLS {len(GAZE_X)}", f"#define GHOST_ART_GAZE_ROWS {len(GAZE_Y)}"]
    names = ["HALF", "NEARLY", "SHUT", "HAPPY", "SURPRISED", "WORRIED"]
    lines += [f"#define GHOST_EYES_{n} {len(GAZE_X) * len(GAZE_Y) + i}" for i, n in enumerate(names)]
    lines += ["#define GHOST_MOUTH_SMILE 5", "#define GHOST_MOUTH_THINK 6", f"#define GHOST_ART_ARM_REST {ARMS.index(0)}"]
    (MAIN / "ghost_art.bin").write_bytes(blob)
    (MAIN / "ghost_art.h").write_text("#pragma once\n#include <stdint.h>\n// Generated by tools/render_starlight_art.py - do not edit.\n"
                                      "// RGB565 pictures, one after another; _AT is where a set starts and _N how many it holds.\n"
                                      "extern const uint8_t ghost_art[];\n" + "\n".join(lines) + "\n")
    print(len(blob), {n: (v[:4], len(v[4])) for n, v in flat.items()})

    if args.preview:
        def put(**pick):
            im = back(flat["sky"][4][0]).copy()
            for name in ("body", "arm_l", "arm_r", "eyes", "mouth"):
                x0, y0, x1, y1, frames = flat[name]
                im[y0:y1, x0:x1] = back(frames[pick.get(name, {"arm_l": 4, "arm_r": 4, "eyes": 7, "mouth": 5}.get(name, 0))])
            return im
        rows = [[put(), put(eyes=5, arm_l=6, arm_r=3), put(eyes=18, arm_l=8, arm_r=8)],
                [put(mouth=3, arm_l=7, arm_r=5), put(mouth=4, arm_l=3, arm_r=10, eyes=16), put(eyes=17, mouth=0, arm_l=2, arm_r=2)],
                [put(eyes=3, mouth=6, arm_r=9), put(eyes=19, arm_l=10, arm_r=10), put(eyes=20, mouth=0, arm_l=1, arm_r=1)]]
        Image.fromarray(np.vstack([np.hstack(r) for r in rows])).save(args.preview)


if __name__ == "__main__":
    main()
