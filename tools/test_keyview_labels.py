"""Tests for tools/keyview_labels.py. Reads the real keymap, writes nothing.

Run: python3 tools/test_keyview_labels.py
"""
import importlib.util
import json
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
_spec = importlib.util.spec_from_file_location("keyview_labels", os.path.join(HERE, "keyview_labels.py"))
kl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kl)

KEYMAP = os.path.join(ROOT, "config", "cradio-original.keymap")
LAYER_NAMES = ["BASE", "NUMSYM", "NAV", "SYSTEM", "MOUSE"]


class RealKeymap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = kl.build(KEYMAP)

    def key(self, layer, pos):
        return self.doc["layers"][LAYER_NAMES.index(layer)]["keys"][pos]

    def test_five_layers_of_34_keys(self):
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

    def test_thumb_layer_taps(self):
        self.assertEqual(self.key("BASE", 30), {"tap": "TAB", "hold": "NAV"})
        self.assertEqual(self.key("BASE", 33), {"tap": "SPACE", "hold": "NUMSYM"})

    def test_nav_arrows_and_media(self):
        self.assertEqual(self.key("NAV", 16)["tap"], "←")
        self.assertEqual(self.key("NAV", 17)["tap"], "↑")
        self.assertEqual(self.key("NAV", 18)["tap"], "→")
        self.assertEqual(self.key("NAV", 27)["tap"], "↓")
        self.assertEqual(self.key("NAV", 15)["tap"], "PLAY")
        self.assertEqual(self.key("NAV", 26)["tap"], "MOUSE")

    def test_none_is_empty_and_trans_shows_layer_below(self):
        self.assertEqual(self.key("NAV", 20), {"tap": "", "hold": ""})
        self.assertEqual(self.key("NAV", 19)["tap"], "WAKE")
        self.assertEqual(self.key("NAV", 21)["tap"], "GLOBE")
        # NUMSYM position 17 is &trans over BASE I.
        self.assertEqual(self.key("NUMSYM", 17), self.key("BASE", 17))
        # MOUSE position 26 is &trans. Chain MOUSE, SYSTEM, NAV, NUMSYM, BASE
        # stops at the first non-trans label, SYSTEM position 26 is &trans,
        # NAV position 26 is the MOUSE toggle.
        self.assertEqual(self.key("MOUSE", 26), self.key("NAV", 26))

    def test_mouse_layer(self):
        self.assertEqual(self.key("MOUSE", 16)["tap"], "←")
        self.assertEqual(self.key("MOUSE", 13)["tap"], "LCLK")
        self.assertEqual(self.key("MOUSE", 29)["tap"], "MOUSE")

    def test_system_layer(self):
        self.assertEqual(self.key("SYSTEM", 0)["tap"], "MAC")
        self.assertEqual(self.key("SYSTEM", 2)["tap"], "WIN")
        self.assertEqual(self.key("SYSTEM", 5)["tap"], "BOOT")
        self.assertEqual(self.key("SYSTEM", 20)["tap"], "BT CLR")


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


class Output(unittest.TestCase):
    def test_committed_json_matches_generator(self):
        with open(os.path.join(ROOT, "config", "keyview.json"), encoding="utf-8") as f:
            committed = json.load(f)
        self.assertEqual(committed, kl.build(KEYMAP))


if __name__ == "__main__":
    unittest.main()
