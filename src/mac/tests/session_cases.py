"""Real engine replies for the Mac tests, independent of the user's chosen preset."""
import json

from tests.support import Keys, kana_session
from yuragi.chord.keys import Chord, SPACE, VK_SPACE
from yuragi.ime.keymap import Keymap


session = kana_session()
bindings = {
    ("global", Chord.parse("Ctrl+D")): "send_right",
    ("empty", Chord.parse("Shift+Space")): "insert_alt_space",
}
session.keymap = Keymap(bindings)
print(json.dumps({"keymap": session.keymap.eat_table(session.keyboard)}))
keys = Keys(session)


def emit(op, vk, step=30):
    print(json.dumps(keys.send(op, vk, step=step)))


# Unbound Space, bound Space, then a thumb chord with overlapping downs.
emit("down", VK_SPACE)
emit("up", VK_SPACE)
session.keymap = Keymap({**bindings, ("empty", SPACE): "insert_space"})
emit("down", VK_SPACE, step=250)
emit("up", VK_SPACE)
emit("down", VK_SPACE, step=250)
emit("down", ord("W"))
emit("up", ord("W"))
emit("up", VK_SPACE)

# First letter before and after the chord is decided.
keys = Keys(kana_session())
emit("down", ord("S"))
emit("up", ord("S"))
