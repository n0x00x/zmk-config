"""Tests for tools/keyview_labels.py. Reads the real keymap, writes nothing.

Run: python3 tools/test_keyview_labels.py
"""
import importlib.util
import json
import os
import re
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
_spec = importlib.util.spec_from_file_location("keyview_labels", os.path.join(HERE, "keyview_labels.py"))
kl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kl)

KEYMAP = os.path.join(ROOT, "config", "cradio-original.keymap")
LAYER_NAMES = ["BASE", "WIN", "NUMSYM", "NUMSYM_WIN", "NAV", "NAV_WIN", "SYSTEM", "MOUSE", "MSLOW"]


class RealKeymap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = kl.build(KEYMAP)

    def key(self, layer, pos):
        return self.doc["layers"][LAYER_NAMES.index(layer)]["keys"][pos]

    def test_nine_layers_of_34_keys(self):
        self.assertEqual([l["name"] for l in self.doc["layers"]], LAYER_NAMES)
        for layer in self.doc["layers"]:
            self.assertEqual(len(layer["keys"]), 34, layer["name"])
            for k in layer["keys"]:
                self.assertEqual(set(k), {"tap", "hold"})

    def test_base_letters_and_home_row_mods(self):
        self.assertEqual(self.key("BASE", 0), {"tap": "Q", "hold": ""})
        self.assertEqual(self.key("BASE", 10), {"tap": "A", "hold": "SHIFT"})
        self.assertEqual(self.key("BASE", 11), {"tap": "S", "hold": "ALT"})
        self.assertEqual(self.key("BASE", 12), {"tap": "D", "hold": "CTRL"})
        self.assertEqual(self.key("BASE", 13), {"tap": "F", "hold": "CMD"})
        self.assertEqual(self.key("BASE", 16), {"tap": "J", "hold": "CMD"})
        self.assertEqual(self.key("BASE", 19), {"tap": "'", "hold": "SHIFT"})

    def test_positional_hold_taps_are_labelled(self):
        for name in kl.HOLD_TAPS:
            self.assertEqual(kl.label((name, ["LCTRL", "F"]), LAYER_NAMES), ("F", "CTRL"), name)

    def test_keymap_positional_hold_tap_properties(self):
        with open(KEYMAP, encoding="utf-8") as f:
            text = kl.strip_comments(f.read())
        defs = {m.group(1): m.group(2).split() for m in re.finditer(r"^#define\s+(KEYS_L|KEYS_R|THUMBS)\s+([\d ]+)$", text, re.M)}
        self.assertEqual(defs["KEYS_L"] + defs["KEYS_R"], [str(i) for i in range(5)] + [str(i) for i in range(10, 15)] + [str(i) for i in range(20, 25)] + [str(i) for i in range(5, 10)] + [str(i) for i in range(15, 20)] + [str(i) for i in range(25, 30)])
        self.assertEqual(defs["THUMBS"], ["30", "31", "32", "33"])
        expected = {
            # Left S, D and F: every key triggers, so same-hand Cmd+A and Ctrl+A work.
            "hm_l": defs["KEYS_L"] + defs["KEYS_R"] + defs["THUMBS"],
            "hm_rj": defs["KEYS_L"] + defs["THUMBS"] + ["17"],
            "hm_rk": defs["KEYS_L"] + defs["THUMBS"] + ["16"],
            "hm_rl": defs["KEYS_L"] + defs["THUMBS"] + ["16", "17"],
        }
        own = {"hm_l": (), "hm_rj": ("16",), "hm_rk": ("17",), "hm_rl": ("18",)}
        for name, tokens in expected.items():
            node = re.search(r"\b%s:\s*\w+\s*\{(.*?)\};" % name, text, re.S)
            self.assertIsNotNone(node, name)
            body = node.group(1)
            self.assertIn('flavor = "balanced"', body)
            self.assertIn("tapping-term-ms = <280>", body)
            self.assertIn("quick-tap-ms = <175>", body)
            self.assertIn("require-prior-idle-ms = <150>", body)
            self.assertIn("hold-trigger-on-release;", body)
            pos = re.search(r"hold-trigger-key-positions = <([^>]*)>", body).group(1)
            for macro, vals in defs.items():
                pos = re.sub(r"\b%s\b" % macro, " ".join(vals), pos)
            self.assertEqual(pos.split(), tokens, name)
            self.assertEqual(len(set(pos.split())), len(pos.split()), name)
            for p in own[name]:
                self.assertNotIn(p, pos.split(), "%s lists its own position %s" % (name, p))

    def test_number_layer_quote_shifts_right_after_a_number(self):
        # &ht there typed "5'5" for a fast "5%" (log 2026-12-26 00:03:28 to 00:03:35).
        with open(KEYMAP, encoding="utf-8") as f:
            text = kl.strip_comments(f.read())
        layer = re.search(r"\bnumsym_layer\s*\{\s*bindings = <(.*?)>;", text, re.S).group(1)
        self.assertEqual(["&" + b.strip() for b in layer.split("&")[1:]][19], "&ht_num RSHFT SQT")
        node = re.search(r"\bht_num:\s*\w+\s*\{(.*?)\};", text, re.S)
        self.assertIsNotNone(node)
        self.assertIn('flavor = "balanced"', node.group(1))
        self.assertNotIn("require-prior-idle-ms", node.group(1))

    def test_thumb_layer_taps(self):
        self.assertEqual(self.key("BASE", 30), {"tap": "TAB", "hold": "NAV"})
        self.assertEqual(self.key("BASE", 33), {"tap": "SPACE", "hold": "NUMSYM"})

    def test_nav_arrows_and_media(self):
        self.assertEqual(self.key("NAV", 16)["tap"], "←")
        self.assertEqual(self.key("NAV", 17)["tap"], "↑")
        self.assertEqual(self.key("NAV", 18)["tap"], "→")
        self.assertEqual(self.key("NAV", 27)["tap"], "↓")
        self.assertEqual(self.key("NAV", 23)["tap"], "PLAY")
        self.assertEqual(self.key("NAV", 26)["tap"], "MOUSE")
        self.assertEqual(self.key("NAV", 32)["tap"], "DEL")

    def test_nav_selection_mods_and_line_keys(self):
        self.assertEqual([self.key("NAV", p)["tap"] for p in (10, 11, 12, 13)], ["SHIFT", "ALT", "CTRL", "CMD"])
        self.assertEqual(self.key("NAV", 15)["tap"], "LSTART")
        self.assertEqual(self.key("NAV", 19)["tap"], "LEND")
        self.assertEqual(self.key("NAV", 25)["tap"], "PGUP")
        self.assertEqual(self.key("NAV", 28)["tap"], "PGDN")

    def test_none_is_empty_and_trans_shows_layer_below(self):
        self.assertEqual(self.key("MOUSE", 0), {"tap": "", "hold": ""})
        self.assertEqual(self.key("NAV", 21)["tap"], "GLOBE")
        # NUMSYM comma and dot are &trans, so a fast "2." roll off the Space hold
        # still types the dot. F20 there once ate the dot (log 2026-12-17 19:18).
        self.assertEqual(self.key("NUMSYM", 27), self.key("BASE", 27))
        self.assertEqual(self.key("NUMSYM", 28), self.key("BASE", 28))
        # NUMSYM L and quote are &trans, so their Alt and Shift holds work with
        # the Space hold. WAKE there turned "5%" into 5 (log 2026-12-18 to 12-20).
        self.assertEqual(self.key("NUMSYM", 18), self.key("BASE", 18))
        self.assertEqual(self.key("NUMSYM", 19), self.key("BASE", 19))
        # NUMSYM position 17 is &trans over BASE K.
        self.assertEqual(self.key("NUMSYM", 17), self.key("BASE", 17))
        # MOUSE position 26 is &trans. MOUSE stays on after Tab is released, so only
        # BASE is active under it. The NAV MOUSE toggle at 26 is not.
        self.assertEqual(self.key("MOUSE", 26), self.key("BASE", 26))

    def test_trans_skips_overlay_layers(self):
        # NUMSYM position 17 is &trans. WIN position 17 is &hm_rk RGUI K. The Mac view
        # must show BASE K with CTRL, never the WIN overlay with WIN.
        self.assertEqual(self.key("NUMSYM", 17), {"tap": "K", "hold": "CTRL"})
        # NAV thumbs 30 and 31 are &trans. Holding Tab activates NAV over BASE only,
        # so they show BASE Tab and Enter, never the NUMSYM Shift and Esc.
        self.assertEqual(self.key("NAV", 30), {"tap": "TAB", "hold": "NAV"})
        self.assertEqual(self.key("NAV", 31), {"tap": "ENTER", "hold": ""})
        self.assertEqual(self.key("NAV_WIN", 31), self.key("NAV", 31))
        self.assertEqual(self.key("MOUSE", 31), self.key("BASE", 31))
        # SYSTEM is active only with NAV and NUMSYM held, so its &trans thumbs
        # reach NUMSYM Shift through NAV.
        self.assertEqual(self.key("SYSTEM", 30), self.key("NUMSYM", 30))
        # An overlay own &trans also resolves to the Mac layer under it.
        self.assertEqual(self.key("WIN", 10), self.key("BASE", 10))
        self.assertEqual(self.key("NAV_WIN", 17), self.key("NAV", 17))

    def test_win_layers(self):
        self.assertEqual(self.key("WIN", 12), {"tap": "D", "hold": "WIN"})
        self.assertEqual(self.key("WIN", 13), {"tap": "F", "hold": "CTRL"})
        self.assertEqual(self.key("WIN", 16), {"tap": "J", "hold": "CTRL"})
        self.assertEqual(self.key("WIN", 17), {"tap": "K", "hold": "WIN"})
        self.assertEqual(self.key("NAV_WIN", 11)["tap"], "CTRL")
        self.assertEqual(self.key("NAV_WIN", 12)["tap"], "WIN")
        self.assertEqual(self.key("NAV_WIN", 15)["tap"], "HOME")
        self.assertEqual(self.key("NAV_WIN", 19)["tap"], "END")
        self.assertEqual(self.key("NUMSYM_WIN", 20)["tap"], "LOCK")
        self.assertEqual(self.key("NUMSYM_WIN", 22)["tap"], "EMOJI")

    def test_numsym_bottom_row(self):
        row = [self.key("NUMSYM", p)["tap"] for p in range(20, 29)]
        self.assertEqual(row, ["LOCK", "SHOT", "EMOJI", "F11", "F12", "BRI-", "BRI+", ",", "."])

    def test_mouse_layers(self):
        self.assertEqual(self.key("MOUSE", 16)["tap"], "←")
        self.assertEqual(self.key("MOUSE", 13)["tap"], "LCLK")
        self.assertEqual(self.key("MOUSE", 29)["tap"], "MOUSE")
        self.assertEqual(self.key("MOUSE", 10)["tap"], "SLOW")
        # MSLOW is all &trans, so it shows MOUSE.
        self.assertEqual(self.doc["layers"][8]["keys"], self.doc["layers"][7]["keys"])

    def test_system_layer(self):
        self.assertEqual(self.key("SYSTEM", 0)["tap"], "MAC")
        self.assertEqual(self.key("SYSTEM", 2)["tap"], "WIN")
        self.assertEqual(self.key("SYSTEM", 5)["tap"], "BOOT")
        self.assertEqual(self.key("SYSTEM", 20)["tap"], "BT CLR")
        self.assertEqual(self.key("SYSTEM", 11)["tap"], "MAC LYR")
        self.assertEqual(self.key("SYSTEM", 12)["tap"], "WIN LYR")


class Parser(unittest.TestCase):
    def write(self, text):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = os.path.join(d.name, "t.keymap")
        with open(p, "w") as f:
            f.write(text)
        return p

    def test_wrong_key_count_is_an_error(self):
        p = self.write("/ { keymap { compatible = \"zmk,keymap\"; a_layer { bindings = < &kp A &kp B >; }; }; };")
        with self.assertRaises(kl.KeymapError):
            kl.build(p)

    def test_unknown_key_is_an_error(self):
        keys = " ".join(["&kp NOSUCHKEY"] * 34)
        p = self.write("/ { keymap { compatible = \"zmk,keymap\"; a_layer { bindings = < %s >; }; }; };" % keys)
        with self.assertRaises(kl.KeymapError):
            kl.build(p)

    def test_unknown_behavior_is_an_error(self):
        keys = " ".join(["&zzz"] * 34)
        p = self.write("/ { keymap { compatible = \"zmk,keymap\"; a_layer { bindings = < %s >; }; }; };" % keys)
        with self.assertRaises(kl.KeymapError):
            kl.build(p)


class Labels(unittest.TestCase):
    def test_modifier_functions(self):
        self.assertEqual(kl.key_label("LC(LG(Q))"), "LOCK")
        self.assertEqual(kl.key_label("LG(LARW)"), "LSTART")
        # Unnamed shortcuts chain their modifier symbols.
        self.assertEqual(kl.key_label("LC(A)"), "⌃A")
        self.assertEqual(kl.key_label("LS(LG(A))"), "⇧⌘A")

    def test_new_keys(self):
        self.assertEqual(kl.key_label("HOME"), "HOME")
        self.assertEqual(kl.key_label("END"), "END")
        self.assertEqual(kl.key_label("PG_UP"), "PGUP")
        self.assertEqual(kl.key_label("PG_DN"), "PGDN")
        self.assertEqual(kl.key_label("C_BRI_UP"), "BRI+")
        self.assertEqual(kl.key_label("F11"), "F11")
        self.assertEqual(kl.key_label("F24"), "F24")
        self.assertEqual(kl.key_label("LSHFT"), "SHIFT")

    def test_unknown_function_key_is_an_error(self):
        with self.assertRaises(kl.KeymapError):
            kl.key_label("F25")
        with self.assertRaises(kl.KeymapError):
            kl.key_label("LC(NOSUCHKEY)")

    def test_df_mo_caps_word(self):
        names = ["BASE", "MSLOW"]
        self.assertEqual(kl.label(("df", ["DF_SEL", "0"]), names), ("MAC LYR", ""))
        self.assertEqual(kl.label(("df", ["DF_SEL", "1"]), names), ("WIN LYR", ""))
        self.assertEqual(kl.label(("mo", ["MSLOW"]), names), ("SLOW", ""))
        self.assertEqual(kl.label(("caps_word", []), names), ("CAPS", ""))
        with self.assertRaises(kl.KeymapError):
            kl.label(("df", ["DF_SEL", "2"]), names)
        with self.assertRaises(kl.KeymapError):
            kl.label(("mo", ["NOSUCH"]), names)

    def test_df_takes_two_parameters(self):
        self.assertEqual(kl.parse_bindings("&df DF_SEL 1 &kp A"), [("df", ["DF_SEL", "1"]), ("kp", ["A"])])

    def test_gui_is_win_only_on_windows_layers(self):
        names = ["BASE", "WIN"]
        self.assertEqual(kl.label(("kp", ["LGUI"]), names, "NAV"), ("CMD", ""))
        self.assertEqual(kl.label(("kp", ["LGUI"]), names, "NAV_WIN"), ("WIN", ""))


class Output(unittest.TestCase):
    def test_committed_json_matches_generator(self):
        with open(os.path.join(ROOT, "config", "keyview.json"), encoding="utf-8") as f:
            committed = json.load(f)
        self.assertEqual(committed, kl.build(KEYMAP))


if __name__ == "__main__":
    unittest.main()
