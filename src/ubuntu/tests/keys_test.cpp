// src/ubuntu/keys.h with src/ubuntu/keys.json. Key values are made up here, one for each name.
#include <cassert>
#include <map>
#include <string>

#include "../keys.h"
#include "keys_json.h"

int main() {
    std::map<std::string, uint32_t> values;
    auto keyval = [&](const std::string& name) {
        return values.emplace(name, (uint32_t)values.size() + 1).first->second;
    };
    keys::Table table;
    assert(table.Load(kKeysJson, keyval));

    // No position (a keyboard on the screen): a character key is not read (docs/UBUNTU.md §4.2).
    assert(table.Vk("jis106", 0, keyval("a"), false) == 0);
    // A row's fourth column is the key with Shift: カタカナひらがなローマ字 is カタカナ.
    assert(table.Vk("jis106", 93, keyval("Hiragana_Katakana"), true) == 0xF1);
    // Two names of one key (Tab, and Tab with Shift): the first row is the one sent.
    auto sent = table.Sent(0x09);
    assert(sent && sent->keyval == keyval("Tab"));
    return 0;
}
