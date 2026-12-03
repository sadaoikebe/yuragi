// The keys IBus gives, as the engine's key codes (Win32 virtual keys), and back (docs/UBUNTU.md
// §4.2): keys.json, read once. Character keys are read by their position on the keyboard, the
// other keys by their name. Nothing here needs IBus: the names come in as key values already.
#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <optional>
#include <string>

#include "../tip/tip_json.h"

namespace keys {

// A key as IBus gives it and takes it back: its key value (the name), and its position.
struct Key {
    uint32_t keyval = 0;
    uint32_t keycode = 0;
};

class Table {
public:
    // keyval_of: the key value for a name; 0 for none.
    bool Load(const std::string& json, const std::function<uint32_t(const std::string&)>& keyval_of) {
        tip_json::Value v;
        if (!tip_json::Parser(json).Parse(v) || v.kind != tip_json::Value::Object) return false;
        for (const auto& [keyboard, positions] : v.Get("characters").object)
            for (const auto& [position, vk] : positions.object) characters_[keyboard][Number(position, 10)] = Number(vk.text, 16);
        for (const auto& row : v.Get("names").array) {
            if (row.array.size() < 3) return false;
            const uint32_t keyval = keyval_of(row.array[0].text);
            const uint32_t vk = Number(row.array[1].text, 16);
            long long keycode = 0;
            if (!keyval || !vk || !row.array[2].Int(keycode)) return false;
            Named named{vk, row.array.size() > 3 ? Number(row.array[3].text, 16) : vk};
            names_.emplace(keyval, named);
            sent_.emplace(vk, Key{keyval, (uint32_t)keycode});  // the first row of a key is the one sent
        }
        return !characters_.empty() && !names_.empty();
    }

    // The engine's key code; 0 when the key has none (it passes). keycode: the position, 0 when
    // the key has none (a keyboard on the screen): then a character key cannot be read.
    uint32_t Vk(const std::string& keyboard, uint32_t keycode, uint32_t keyval, bool shift) const {
        auto table = characters_.find(keyboard);
        if (keycode && table != characters_.end()) {
            auto found = table->second.find(keycode);
            if (found != table->second.end()) return found->second;
        }
        auto named = names_.find(keyval);
        if (named == names_.end()) return 0;
        return shift ? named->second.shifted : named->second.vk;
    }

    // The key sent for a send_* command (KEYBIND §7.5).
    std::optional<Key> Sent(uint32_t vk) const {
        auto found = sent_.find(vk);
        if (found == sent_.end()) return std::nullopt;
        return found->second;
    }

private:
    struct Named {
        uint32_t vk, shifted;
    };
    static uint32_t Number(const std::string& text, int base) {
        return (uint32_t)std::strtoul(text.c_str(), nullptr, base);
    }
    std::map<std::string, std::map<uint32_t, uint32_t>> characters_;
    std::map<uint32_t, Named> names_;
    std::map<uint32_t, Key> sent_;
};

}  // namespace keys
