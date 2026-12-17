#!/usr/bin/env python3
"""Write config/keyview.json, the key labels the keyboard view draws.

Reads config/cradio-original.keymap and writes one entry per layer and per
key position (34 keys). Labels are short. A hold-tap gives a tap label and a
hold label. &trans shows the label from the next active layer with a
non-transparent binding, and &none is empty.
Windows overlays use their corresponding macOS layers for fallback labels.
The keymap stays the only home of the bindings. This file only translates them.

  keyview_labels.py            write config/keyview.json
  keyview_labels.py --check    exit 1 when config/keyview.json is out of date
  keyview_labels.py --keymap PATH --out PATH

Stdlib only. An unknown behavior or key is an error, never a blank label.
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEFAULT_KEYMAP = os.path.join(ROOT, "config", "cradio-original.keymap")
DEFAULT_OUT = os.path.join(ROOT, "config", "keyview.json")
KEY_COUNT = 34


class KeymapError(Exception):
    pass


# Number of parameters each behavior takes. bt is special, see param_count.
PARAMS = {
    "kp": 1, "lt": 2, "tog": 1, "num_word": 1, "out": 1, "msc": 1,
    "mkp": 1, "mmv": 1, "ext_power": 1, "mo": 1,
    "trans": 0, "none": 0, "bootloader": 0, "sys_reset": 0, "bt_mac": 0, "bt_win": 0,
    "caps_word": 0, "emoji": 0,
}

# Hold-taps that take a modifier and a key, like &ht LSHFT A. The positional
# home-row mods differ only in when they hold, so they share one label rule.
HOLD_TAPS = ("ht", "hm_ld", "hm_lf", "hm_rj", "hm_rk", "hm_rl")
PARAMS.update({name: 2 for name in HOLD_TAPS})

# &df takes a command and a layer, like &df DF_SEL 1. param_count reads it as 2.
DF_LABELS = {"0": "MAC LYR", "1": "WIN LYR"}

# Active layers to consult for &trans, in priority order for each layer view.
ACTIVE_BELOW = {
    "BASE": (),
    "WIN": ("BASE",),
    "NUMSYM": ("BASE",),
    "NUMSYM_WIN": ("NUMSYM", "BASE"),
    "NAV": ("BASE",),
    "NAV_WIN": ("NAV", "BASE"),
    "SYSTEM": ("NAV", "NUMSYM", "BASE"),
    "MOUSE": ("BASE",),
    "MSLOW": ("MOUSE", "BASE"),
}

# &mo layer labels. Any other layer shows its own name.
MO_LABELS = {"MSLOW": "SLOW"}

MOD_LABELS = {
    "LSHFT": "SHIFT", "RSHFT": "SHIFT", "LALT": "ALT", "RALT": "ALT",
    "LCTRL": "CTRL", "RCTRL": "CTRL", "LGUI": "CMD", "RGUI": "CMD",
}

KEY_LABELS = {
    "GRAVE": "`", "EQUAL": "=", "MINUS": "-", "BSLH": "\\", "SEMI": ";",
    "LBKT": "[", "RBKT": "]", "SQT": "'", "COMMA": ",", "DOT": ".", "FSLH": "/",
    "TAB": "TAB", "ENTER": "ENTER", "SPACE": "SPACE", "BSPC": "BSPC",
    "ESC": "ESC", "DEL": "DEL",
    "LARW": "←", "UARW": "↑", "RARW": "→", "DARW": "↓",
    "K_MUTE": "MUTE", "C_VOL_DN": "VOL-", "C_VOL_UP": "VOL+",
    "C_PP": "PLAY", "C_PREV": "PREV", "C_NEXT": "NEXT",
    "F20": "WAKE", "GLOBE": "GLOBE",
    "HOME": "HOME", "END": "END", "PG_UP": "PGUP", "PG_DN": "PGDN",
    "C_BRI_DN": "BRI-", "C_BRI_UP": "BRI+",
}

# Modifier functions such as LC(LG(Q)). Named shortcuts get a short word. Any other
# shortcut shows its modifier symbols and key, for example LC(A) is ⌃A.
FUNC_MODS = {"LC": "⌃", "RC": "⌃", "LS": "⇧", "RS": "⇧", "LA": "⌥", "RA": "⌥", "LG": "⌘", "RG": "⌘"}
SHORTCUT_LABELS = {
    "LC(LG(Q))": "LOCK", "LS(LG(N4))": "SHOT", "LG(LARW)": "LSTART", "LG(RARW)": "LEND",
    "LG(L)": "LOCK", "LG(LS(S))": "SHOT", "LG(DOT)": "EMOJI",
}

OTHER_LABELS = {
    "out": {"OUT_TOG": "OUT", "OUT_BLE": "BLE", "OUT_USB": "USB"},
    "ext_power": {"EP_ON": "EP ON", "EP_OFF": "EP OFF"},
    "msc": {"SCRL_UP": "SCRL↑", "SCRL_DOWN": "SCRL↓"},
    "mkp": {"LCLK": "LCLK", "RCLK": "RCLK", "MCLK": "MCLK"},
    "mmv": {"MOVE_LEFT": "←", "MOVE_RIGHT": "→", "MOVE_UP": "↑", "MOVE_DOWN": "↓"},
}

NO_PARAM_LABELS = {
    "bootloader": "BOOT", "sys_reset": "RESET", "bt_mac": "MAC", "bt_win": "WIN",
    "caps_word": "CAPS", "emoji": "EMOJI",
}

MACROS = {
    "HRML": ["&ht LSHFT {0}", "&hm_ld LALT {1}", "&hm_ld LCTRL {2}", "&hm_lf LGUI {3}"],
    "HRMR": ["&hm_rj RGUI {0}", "&hm_rk RCTRL {1}", "&hm_rl RALT {2}", "&ht RSHFT {3}"],
}


def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r"//[^\n]*", " ", text)


def read_defines(text):
    """Layer index defines such as #define NAV 2."""
    return {m.group(1): int(m.group(2)) for m in re.finditer(r"^\s*#define\s+(\w+)\s+(\d+)\s*$", text, re.M)}


def extract_layers(text):
    """Return [(name, bindings_text)] in keymap order."""
    m = re.search(r"keymap\s*\{\s*compatible\s*=\s*\"zmk,keymap\"\s*;", text)
    if not m:
        raise KeymapError("no zmk,keymap node found")
    body = text[m.end():]
    layers = []
    for lm in re.finditer(r"(\w+?)_layer\s*\{(.*?)\bbindings\s*=\s*<(.*?)>\s*;", body, re.S):
        layers.append((lm.group(1).upper(), lm.group(3)))
    if not layers:
        raise KeymapError("no layers found")
    return layers


def expand_macros(text):
    def repl(m):
        args = [a.strip() for a in m.group(2).split(",")]
        if len(args) != 4:
            raise KeymapError("%s needs 4 arguments, got %d" % (m.group(1), len(args)))
        return " ".join(t.format(*args) for t in MACROS[m.group(1)])
    return re.sub(r"\b(HRML|HRMR)\(([^)]*)\)", repl, text)


def param_count(name, tokens, i):
    if name == "bt":
        return 2 if i + 1 < len(tokens) and tokens[i + 1] == "BT_SEL" else 1
    if name == "df":
        return 2 if i + 1 < len(tokens) and tokens[i + 1] == "DF_SEL" else 1
    if name not in PARAMS:
        raise KeymapError("unknown behavior &%s" % name)
    return PARAMS[name]


def parse_bindings(text):
    tokens = expand_macros(text).split()
    out = []
    i = 0
    while i < len(tokens):
        if not tokens[i].startswith("&"):
            raise KeymapError("expected a behavior, got %r" % tokens[i])
        name = tokens[i][1:]
        n = param_count(name, tokens, i)
        params = tokens[i + 1:i + 1 + n]
        if len(params) != n or any(p.startswith("&") for p in params):
            raise KeymapError("&%s needs %d parameters" % (name, n))
        out.append((name, params))
        i += 1 + n
    return out


def key_label(code):
    if code in SHORTCUT_LABELS:
        return SHORTCUT_LABELS[code]
    fm = re.fullmatch(r"(L[CSAG]|R[CSAG])\((.+)\)", code)
    if fm:
        # Nested functions chain their symbols, so LC(LG(A)) is ⌃⌘A.
        return FUNC_MODS[fm.group(1)] + key_label(fm.group(2))
    if code in KEY_LABELS:
        return KEY_LABELS[code]
    if code in MOD_LABELS:
        return MOD_LABELS[code]
    if re.fullmatch(r"[A-Z]", code):
        return code
    if re.fullmatch(r"N[0-9]", code):
        return code[1:]
    if re.fullmatch(r"F([1-9]|1[0-9]|2[0-4])", code):
        return code
    raise KeymapError("no label for key %s" % code)


def is_win_layer(layer):
    return layer == "WIN" or layer.endswith("_WIN")


def label(binding, layer_names, layer=""):
    """Return (tap, hold), or None for &trans. The GUI key is WIN on a Windows layer."""
    lab = _label(binding, layer_names)
    if lab is not None and is_win_layer(layer):
        lab = tuple("WIN" if t == "CMD" else t for t in lab)
    return lab


def _label(binding, layer_names):
    name, p = binding
    if name == "trans":
        return None
    if name == "none":
        return ("", "")
    if name == "kp":
        return (key_label(p[0]), "")
    if name in HOLD_TAPS:
        if p[0] not in MOD_LABELS:
            raise KeymapError("no label for modifier %s" % p[0])
        return (key_label(p[1]), MOD_LABELS[p[0]])
    if name == "lt":
        if p[0] not in layer_names:
            raise KeymapError("unknown layer %s" % p[0])
        return (key_label(p[1]), p[0])
    if name == "tog":
        if p[0] not in layer_names:
            raise KeymapError("unknown layer %s" % p[0])
        return (p[0], "")
    if name == "num_word":
        return ("NUM", "")
    if name == "mo":
        if p[0] not in layer_names:
            raise KeymapError("unknown layer %s" % p[0])
        return (MO_LABELS.get(p[0], p[0]), "")
    if name == "df":
        if p[0] != "DF_SEL" or len(p) != 2 or p[1] not in DF_LABELS:
            _bad(name, p)
        return (DF_LABELS[p[1]], "")
    if name in NO_PARAM_LABELS:
        return (NO_PARAM_LABELS[name], "")
    if name == "bt":
        return ("BT CLR" if p[0] == "BT_CLR" else "BT %s" % p[1], "") if p[0] in ("BT_CLR", "BT_SEL") else _bad(name, p)
    if name in OTHER_LABELS:
        if p[0] not in OTHER_LABELS[name]:
            _bad(name, p)
        return (OTHER_LABELS[name][p[0]], "")
    raise KeymapError("no label rule for &%s" % name)


def _bad(name, p):
    raise KeymapError("no label for &%s %s" % (name, " ".join(p)))


def build(keymap_path):
    with open(keymap_path, encoding="utf-8") as f:
        text = strip_comments(f.read())
    layers = extract_layers(text)
    defines = read_defines(text)
    names = [n for n, _ in layers]
    for idx, n in enumerate(names):
        if n in defines and defines[n] != idx:
            raise KeymapError("layer %s has index %d in the keymap but #define %d" % (n, idx, defines[n]))
    layer_names = set(names)
    fallback_names = {below for chain in ACTIVE_BELOW.values() for below in chain}
    unknown = (ACTIVE_BELOW.keys() | fallback_names) - layer_names
    missing = layer_names - ACTIVE_BELOW.keys()
    if unknown:
        raise KeymapError("ACTIVE_BELOW names unknown layers: " + ", ".join(sorted(unknown)))
    if missing:
        raise KeymapError("ACTIVE_BELOW is missing layers: " + ", ".join(sorted(missing)))
    parsed = {}
    for n, b in layers:
        bindings = parse_bindings(b)
        if len(bindings) != KEY_COUNT:
            raise KeymapError("layer %s has %d keys, expected %d" % (n, len(bindings), KEY_COUNT))
        parsed[n] = bindings
    resolved = []
    for n, bindings in parsed.items():
        keys = []
        for pos, b in enumerate(bindings):
            lab = label(b, names, n)
            for below in ACTIVE_BELOW[n]:
                if lab is not None:
                    break
                lab = label(parsed[below][pos], names, below)
            tap, hold = lab if lab is not None else ("", "")
            keys.append({"tap": tap, "hold": hold})
        resolved.append({"name": n, "keys": keys})
    return {"layers": resolved}


def render(doc):
    lines = ['{"layers": [']
    for li, layer in enumerate(doc["layers"]):
        lines.append('  {"name": %s, "keys": [' % json.dumps(layer["name"]))
        for ki, k in enumerate(layer["keys"]):
            comma = "," if ki < len(layer["keys"]) - 1 else ""
            lines.append("    " + json.dumps(k, ensure_ascii=False) + comma)
        lines.append("  ]}" + ("," if li < len(doc["layers"]) - 1 else ""))
    lines.append("]}")
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--keymap", default=DEFAULT_KEYMAP)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    try:
        text = render(build(args.keymap))
    except (KeymapError, OSError) as e:
        print("keyview_labels: %s" % e, file=sys.stderr)
        return 2
    if args.check:
        try:
            with open(args.out, encoding="utf-8") as f:
                current = f.read()
        except OSError as e:
            print("keyview_labels: %s" % e, file=sys.stderr)
            return 2
        if current != text:
            print("keyview_labels: %s is out of date" % args.out, file=sys.stderr)
            return 1
        print("keyview_labels: up to date")
        return 0
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(text)
    print("keyview_labels: wrote %s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
