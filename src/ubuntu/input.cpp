#include "input.h"

#include <algorithm>

#include "keys_json.h"  // src/ubuntu/keys.json, embedded at build time

namespace yuragi {

using tip_logic::GlobalCommand;
using tip_logic::Phase;

namespace {
IBusText* Text(const std::string& s) { return ibus_text_new_from_string(s.c_str()); }

int Length(const std::string& s) { return (int)g_utf8_strlen(s.c_str(), (gssize)s.size()); }

bool EndsWith(const std::string& s, const std::string& end) {
    return s.size() >= end.size() && s.compare(s.size() - end.size(), end.size(), end) == 0;
}

uint64_t KeyId(uint32_t keyval, uint32_t keycode) {
    return keycode ? keycode : (uint64_t)keyval << 32;
}
}  // namespace

Input& Input::Get() {
    static Input input;
    return input;
}

Input::Input() {
    keys_.Load(kKeysJson, [](const std::string& name) {
        const guint keyval = ibus_keyval_from_name(name.c_str());
        return keyval == IBUS_KEY_VoidSymbol ? 0u : (uint32_t)keyval;
    });
}

tip_logic::Mods Input::ModsOf(uint32_t state) const {
    tip_logic::Mods mods;
    mods.shift = state & IBUS_SHIFT_MASK;
    mods.ctrl = state & IBUS_CONTROL_MASK;
    mods.alt = state & IBUS_MOD1_MASK;
    mods.win = state & (IBUS_SUPER_MASK | IBUS_MOD4_MASK);
    return mods;
}

// -- keys (docs/UBUNTU.md §3.3) ----------------------------------------------------------

bool Input::ProcessKey(IBusEngine* engine, uint32_t keyval, uint32_t keycode, uint32_t state) {
    engine_ = engine;
    if (state & IBUS_RELEASE_MASK) {
        // Ups are not eaten. One whose down went to the engine goes there too.
        auto down = pressed_.find(KeyId(keyval, keycode));
        if (down != pressed_.end()) {
            Request("up", "\"vk\":" + std::to_string(down->second) + ",\"mods\":[]");
            pressed_.erase(down);
        }
        return false;
    }
    if (password_) return false;
    const Down key{keyval, keycode, state, keys_.Vk(keyboard_, keycode, keyval, state & IBUS_SHIFT_MASK), NowMs()};
    return Decide(key, SendDown(key));
}

// Sends the down to the engine if the engine takes this key now: its request number, or 0.
long long Input::SendDown(const Down& key) {
    if (state_ != "ready" || !key.vk) return 0;
    const auto mods = ModsOf(key.state);
    tip_logic::Local local;
    local.phase = direct_ ? Phase::Direct : phase_;
    local.unsettled = !waiting_.empty() || timer_;
    if (tip_logic::WantKey(tip_logic::NormalizeKey(key.vk, mods), local, Engine::Get().Table(keyboard_)) !=
        tip_logic::Take::Send)
        return 0;
    const long long seq = Engine::Get().NextSeq();
    std::string request = "{\"seq\":" + std::to_string(seq) + ",\"op\":\"down\",\"vk\":" + std::to_string(key.vk) +
                          ",\"keyboard\":" + tip_json::Quote(keyboard_) + ",\"t\":" + std::to_string(key.t) +
                          ",\"mods\":" + tip_logic::ModsJson(mods);
    if (key.state & IBUS_LOCK_MASK) request += ",\"caps_lock\":true";
    if (phase_ == Phase::Empty) request += Context();
    request += "}";
    waiting_.push_back(seq);
    undecided_[seq] = key;
    pressed_[KeyId(key.keyval, key.keycode)] = key.vk;
    last_sent_ = seq;
    Engine::Get().Send(request);
    return seq;
}

// Whether the down is eaten. seq: its request, when it went to the engine.
bool Input::Decide(const Down& key, long long seq) {
    if (!seq) return RunGlobal(key);
    auto answer = AnswerTo(seq);
    // KEYBIND §7.6: the engine left this down unprocessed, for after the command its reply
    // carried. Receive() has run that command: the key is decided again, once.
    if (answer && answer->again) {
        const long long next = SendDown(key);
        if (!next) return false;
        answer = AnswerTo(next);
    }
    // No reply in time: the table said the engine takes this key, so it is eaten.
    return answer ? answer->eat : true;
}

// Waits for the reply to a down that was sent: none when none came within the key budget.
std::optional<Input::Answer> Input::AnswerTo(long long seq) {
    asked_.insert(seq);
    const bool answered = Engine::Get().Wait(NowMs() + tip_logic::KEY_BUDGET_MS, [&] {
        return std::find(waiting_.begin(), waiting_.end(), seq) == waiting_.end();
    });
    asked_.erase(seq);
    if (!answered) Engine::Get().Log("no reply within the key budget");
    auto found = answers_.find(seq);
    if (found == answers_.end()) return std::nullopt;
    const Answer answer = found->second;
    answers_.erase(found);
    return answer;
}

// A key that does not go to the engine and has a 「常時」 command (KEYBIND §7.5): the command
// runs here and the key is eaten. false: no such command, or it could not run; the key passes.
bool Input::RunGlobal(const Down& key) {
    const auto mods = ModsOf(key.state);
    if (!key.vk || mods.win) return false;
    const Phase at = direct_ ? Phase::Direct : phase_;
    const auto command = Engine::Get().Table(keyboard_).GlobalAt(at, tip_logic::NormalizeKey(key.vk, mods).Code());
    if (command == GlobalCommand::None || (at == Phase::Direct && !tip_logic::WorksClosed(command))) return false;
    return Run(command);
}

// A 「常時」 command: from the engine's reply, or for a key that did not go to the engine.
bool Input::Run(GlobalCommand command) {
    switch (command) {
        case GlobalCommand::Toggle: SwitchDirect(!direct_); return true;
        case GlobalCommand::On: if (direct_) SwitchDirect(false); return true;
        case GlobalCommand::Off: if (!direct_) SwitchDirect(true); return true;
        case GlobalCommand::Hiragana: SetMode("hiragana"); return true;
        case GlobalCommand::Katakana: SetMode("katakana"); return true;
        case GlobalCommand::FullAlnum: SetMode("full_alnum"); return true;
        case GlobalCommand::Settings: Engine::Get().OpenSettings(nullptr); return true;
        case GlobalCommand::Words: Engine::Get().OpenSettings("words"); return true;
        default: break;
    }
    const auto* sent = tip_logic::SentKeyOf(command);
    const auto key = sent ? keys_.Sent(sent->vk) : std::nullopt;
    if (!key) return false;
    Forward(key->keyval, key->keycode, 0);
    return true;
}

// docs/UBUNTU.md §3.5: the engine hears of it first (it commits what is being input), and its
// reply changes the mode. Before the engine is ready, here only; it is told once it is.
void Input::SwitchDirect(bool direct) {
    if (state_ == "ready") {
        Request("set_direct", direct ? "\"direct\":true,\"commit\":true" : "\"direct\":false");
        return;
    }
    direct_ = direct;
    UpdateProperties();
}

void Input::SetMode(const char* mode) {
    if (state_ == "ready") {
        Request("set_mode", "\"mode\":" + tip_json::Quote(mode));
        return;
    }
    input_mode_ = mode;
    direct_ = false;
    UpdateProperties();
}

long long Input::Request(const std::string& op, const std::string& extra, std::optional<int64_t> t) {
    const long long seq = Engine::Get().NextSeq();
    waiting_.push_back(seq);
    last_sent_ = seq;
    Engine::Get().Send(tip_logic::OpRequest(seq, op, "\"t\":" + std::to_string(t.value_or(NowMs())) +
                                                         (extra.empty() ? "" : "," + extra)));
    return seq;
}

// DESIGN「通信」: the text left of the caret when an input starts, and the commit it follows.
// IBus gives it to the engine that asked for it, where the application tells it.
std::string Input::Context() {
    std::optional<std::string> left;
    if (engine_ && (engine_->client_capabilities & IBUS_CAP_SURROUNDING_TEXT)) {
        IBusText* text = nullptr;
        guint cursor = 0, anchor = 0;
        ibus_engine_get_surrounding_text(engine_, &text, &cursor, &anchor);
        const char* all = text ? ibus_text_get_text(text) : nullptr;
        if (all && cursor <= (guint)g_utf8_strlen(all, -1)) {
            const guint from = cursor > tip_logic::CONTEXT_CHARS ? cursor - (guint)tip_logic::CONTEXT_CHARS : 0;
            const char* start = g_utf8_offset_to_pointer(all, from);
            left = std::string(start, (const char*)g_utf8_offset_to_pointer(all, cursor));
        }
        if (text) g_object_unref(text);
    }
    std::string out = ",\"left_context\":" + (left ? tip_json::Quote(*left) : std::string("null"));
    if (last_commit_) {
        // null: the caret is not where that commit ended.
        out += ",\"after_commit_seq\":" + (!left || EndsWith(*left, last_commit_->second)
                                               ? std::to_string(last_commit_->first) : std::string("null"));
    }
    return out;
}

// A key to the application: one the engine passed after it was eaten, or one sent in place of
// the pressed one. IBus gives it to the application without bringing it here again.
void Input::Forward(uint32_t keyval, uint32_t keycode, uint32_t state) {
    if (!engine_) return;
    ibus_engine_forward_key_event(engine_, keyval, keycode, state & ~IBUS_RELEASE_MASK);
    ibus_engine_forward_key_event(engine_, keyval, keycode, state | IBUS_RELEASE_MASK);
}

// -- the engine's answers ------------------------------------------------------------------

void Input::Receive(const tip_logic::Message& m) {
    if (m.hello || m.event == "state" || (m.has_seq && !m.engine)) {
        const std::string was = state_;
        state_ = m.state;
        // DESIGN「使えない間の打鍵」: a ready engine has opened a new session, in kana input.
        if (was != "ready" && state_ == "ready") {
            if (input_mode_ != "hiragana") Request("set_mode", "\"mode\":" + tip_json::Quote(input_mode_));
            if (direct_) Request("set_direct", "\"direct\":true");
        }
        if (state_ != was) UpdateProperties();
    }
    if (m.event == "lm_done") Request("resolve");
    // DESIGN「見えている文字の確定」: the engine ended, and every conversion with it.
    if (tip_logic::CommitsVisibleText(m)) EngineLost();
    if (!m.has_seq) return;
    const long long seq = m.seq;
    while (!waiting_.empty() && waiting_.front() <= seq) waiting_.pop_front();
    // DESIGN「打鍵の処理」4: the engine did not get this request (it is starting or down): its
    // key goes to the application.
    if (!m.engine) {
        if (asked_.count(seq)) answers_[seq] = {false, false};
        undecided_.erase(seq);
        return;
    }
    std::optional<Down> late;  // eaten when no reply came in time, and now passed
    if (m.eat) {
        const bool eat = *m.eat || m.eat_pending;
        auto down = undecided_.find(seq);
        if (asked_.count(seq)) {
            answers_[seq] = {eat, m.again};
        } else if (!eat && down != undecided_.end()) {
            late = down->second;
        }
        if (!m.eat_pending && down != undecided_.end()) undecided_.erase(down);
    }
    if (seq < ignore_before_) {
        if (late) Forward(late->keyval, late->keycode, late->state);
        return;
    }
    if (m.suggestion_only) {
        // Only the candidates and the next deadline; nothing if a key went out since.
        if (seq == last_sent_) {
            SetSuggestTimer(m.suggest_at ? std::optional<int64_t>(*m.suggest_at) : std::nullopt);
            ShowCandidates(m);
        }
        return;
    }
    if (m.error) {
        phase_ = Phase::Empty;
        idle_ = true;
        HideCandidates();
        CommitShown();
        return;
    }
    const bool mode_changed = direct_ != m.direct;
    direct_ = m.direct;
    if (!m.input_mode.empty()) input_mode_ = m.input_mode;
    if (m.phase) phase_ = *m.phase;
    idle_ = m.fsm_idle;
    SetSuggestTimer(m.suggest_at ? std::optional<int64_t>(*m.suggest_at) : std::nullopt);
    SetTimer(m.has_timer && !m.pending ? std::optional<int64_t>(m.timer) : std::nullopt);

    if (!m.commit.empty()) {
        last_commit_ = {seq, m.commit};
        if (!shown_.empty()) HidePreedit();
        shown_.clear();
        if (engine_) ibus_engine_commit_text(engine_, Text(m.commit));
    }
    if (!m.composition.empty() || !shown_.empty()) UpdatePreedit(m);
    ShowCandidates(m);
    // KEYBIND §7.2: the key of a reply whose command ran is eaten.
    if (m.global && Run(*m.global) && asked_.count(seq)) answers_[seq].eat = true;
    for (const auto& key : m.resolved_keys) {
        auto down = undecided_.find(key.seq);
        if (down == undecided_.end()) continue;
        const Down passed = down->second;
        undecided_.erase(down);
        if (key.global) Run(*key.global);
        else if (!key.eat) Forward(passed.keyval, passed.keycode, passed.state);
    }
    if (late) Forward(late->keyval, late->keycode, late->state);
    if (mode_changed) UpdateProperties();
}

// docs/UBUNTU.md §3.4: all of it, and the focused clause, are marked as such; IBus and the
// application draw them. The clause whose reading is edited is not marked. Committed by IBus
// when the field is left.
void Input::UpdatePreedit(const tip_logic::Message& m) {
    shown_ = m.composition;
    if (!engine_) return;
    if (shown_.empty()) {
        HidePreedit();
        return;
    }
    const int length = Length(shown_);
    IBusText* text = Text(shown_);
    IBusAttrList* attrs = ibus_attr_list_new();
    ibus_attr_list_append(attrs, ibus_attr_hint_new(IBUS_ATTR_PREEDIT_WHOLE, 0, length));
    int caret = length;
    for (size_t i = 0; i < m.segments.size() && m.converted; ++i) {
        const int from = std::clamp(m.segments[i].display_start, 0, length);
        const int to = std::clamp(m.segments[i].display_end, 0, length);
        if (to <= from || (int)i != m.focus) continue;
        caret = from;
        if (m.phase == Phase::Editing) continue;
        ibus_attr_list_append(attrs, ibus_attr_hint_new(IBUS_ATTR_PREEDIT_SELECTION, from, to));
    }
    if (m.caret >= 0) caret = std::min(m.caret, length);
    ibus_text_set_attributes(text, attrs);
    ibus_engine_update_preedit_text_with_mode(engine_, text, (guint)caret, TRUE, IBUS_ENGINE_PREEDIT_COMMIT);
}

void Input::HidePreedit() {
    if (engine_) ibus_engine_update_preedit_text_with_mode(engine_, Text(""), 0, FALSE, IBUS_ENGINE_PREEDIT_COMMIT);
}

void Input::CommitShown() {
    if (shown_.empty()) return;
    const std::string text = shown_;
    shown_.clear();
    HidePreedit();
    if (engine_) ibus_engine_commit_text(engine_, Text(text));
}

// The page of candidates, in IBus's table; the desktop draws it at the caret.
void Input::ShowCandidates(const tip_logic::Message& m) {
    if (!engine_) return;
    if (!m.ShowsCandidates()) {
        HideCandidates();
        return;
    }
    const guint count = (guint)m.candidates.size();
    IBusLookupTable* table = ibus_lookup_table_new(count, (guint)std::clamp(m.cand_index, 0, (int)count - 1),
                                                   !m.suggesting, FALSE);
    for (const auto& candidate : m.candidates) ibus_lookup_table_append_candidate(table, Text(candidate));
    ibus_engine_update_lookup_table(engine_, table, TRUE);
    std::string footer;
    if (m.suggesting) {
        footer = m.suggestion_hint;
    } else if (m.page > 0 || m.has_next_page) {
        footer = std::to_string(std::max(0, m.page) + 1) + " ページ";
        if (m.has_next_page) footer += "  ▾";
    }
    if (footer.empty()) ibus_engine_hide_auxiliary_text(engine_);
    else ibus_engine_update_auxiliary_text(engine_, Text(footer), TRUE);
}

void Input::HideCandidates() {
    if (!engine_) return;
    ibus_engine_hide_lookup_table(engine_);
    ibus_engine_hide_auxiliary_text(engine_);
}

void Input::EngineLost() {
    waiting_.clear();
    undecided_.clear();
    SetTimer(std::nullopt);
    SetSuggestTimer(std::nullopt);
    HideCandidates();
    phase_ = Phase::Empty;
    idle_ = true;
    CommitShown();
}

void Input::SetTimer(std::optional<int64_t> at) {
    if (timer_) g_source_remove(timer_);
    timer_ = 0;
    if (!at) return;
    auto* deadline = new int64_t(*at);
    timer_ = g_timeout_add_full(G_PRIORITY_DEFAULT, (guint)std::max<int64_t>(0, *at - NowMs()), [](gpointer data) -> gboolean {
        Input& self = Get();
        self.timer_ = 0;
        self.Request("timeout", "", std::max(*static_cast<int64_t*>(data), NowMs()));
        return G_SOURCE_REMOVE;
    }, deadline, [](gpointer data) { delete static_cast<int64_t*>(data); });
}

// DESIGN「タイマー」: predictions are asked for at the engine's deadline, unless a key is being answered.
void Input::SetSuggestTimer(std::optional<int64_t> at) {
    if (suggest_timer_) g_source_remove(suggest_timer_);
    suggest_timer_ = 0;
    if (!at) return;
    suggest_timer_ = g_timeout_add((guint)std::max<int64_t>(0, *at - NowMs()), [](gpointer) -> gboolean {
        Input& self = Get();
        self.suggest_timer_ = 0;
        if (self.waiting_.empty()) self.Request("suggest");
        return G_SOURCE_REMOVE;
    }, nullptr);
}

// -- the field and the input source ------------------------------------------------------------

// docs/UBUNTU.md §3.2: the field was left, the application ended the input, or another input
// source was chosen. IBus commits what is shown; the engine starts afresh.
void Input::EndInput() {
    HideCandidates();
    SetSuggestTimer(std::nullopt);
    shown_.clear();
    // A first key whose chord is being judged shows nothing yet, and the engine holds it.
    if (phase_ != Phase::Empty || !idle_ || !waiting_.empty()) {
        SetTimer(std::nullopt);
        phase_ = Phase::Empty;
        idle_ = true;
        undecided_.clear();
        ignore_before_ = Request("reset");
    }
}

void Input::Enable(IBusEngine* engine) {
    engine_ = engine;
    const char* name = ibus_engine_get_name(engine);
    keyboard_ = name && std::string(name) == "yuragi-us" ? "ansi101" : "jis106";
    // Asked once: IBus then gives the text around the caret to this engine (docs/UBUNTU.md §3.4).
    ibus_engine_get_surrounding_text(engine, nullptr, nullptr, nullptr);
    RegisterProperties();
}

void Input::FocusIn(IBusEngine* engine) {
    engine_ = engine;
    RegisterProperties();
}

void Input::ContentType(uint32_t purpose) {
    password_ = purpose == IBUS_INPUT_PURPOSE_PASSWORD || purpose == IBUS_INPUT_PURPOSE_PIN;
}

void Input::Destroyed(IBusEngine* engine) {
    if (engine_ == engine) engine_ = nullptr;
}

// -- the glyph and the menu (DESIGN「メニュー」) ------------------------------------------------

tip_logic::Mode Input::CurrentMode() const { return tip_logic::ModeFor(tip_logic::Link::Connected, state_); }

// The menu's first item, carried by the input mode's item (its glyph is shown at the top of the
// screen); 「設定を開く」 is the second.
int Input::FirstItem() const { return tip_logic::MenuFor(CurrentMode()).front(); }

void Input::RegisterProperties() {
    if (!engine_) return;
    if (!properties_) {
        properties_ = (IBusPropList*)g_object_ref_sink(ibus_prop_list_new());
        mode_property_ = (IBusProperty*)g_object_ref_sink(ibus_property_new(
            "InputMode", PROP_TYPE_NORMAL, Text(""), nullptr, nullptr, TRUE, TRUE, PROP_STATE_UNCHECKED, nullptr));
        settings_property_ = (IBusProperty*)g_object_ref_sink(ibus_property_new(
            "Settings", PROP_TYPE_NORMAL, Text("設定を開く"), nullptr, nullptr, TRUE, TRUE, PROP_STATE_UNCHECKED, nullptr));
        ibus_prop_list_append(properties_, mode_property_);
        ibus_prop_list_append(properties_, settings_property_);
    }
    UpdateProperties();
    ibus_engine_register_properties(engine_, properties_);
}

void Input::UpdateProperties() {
    if (!mode_property_) return;
    const auto mode = CurrentMode();
    const char* label = "";
    switch (FirstItem()) {
        case tip_logic::MENU_TOGGLE: label = direct_ ? "かな入力に切り替え" : "直接入力に切り替え"; break;
        case tip_logic::MENU_PREPARING: label = "（変換の準備をしています）"; break;
        case tip_logic::MENU_RETRY: label = "もう一度試す"; break;
    }
    ibus_property_set_label(mode_property_, Text(label));
    ibus_property_set_symbol(mode_property_, Text(tip_logic::Glyph(mode, direct_)));
    ibus_property_set_sensitive(mode_property_, FirstItem() != tip_logic::MENU_PREPARING);
    if (engine_) ibus_engine_update_property(engine_, mode_property_);
}

void Input::Activate(const std::string& property) {
    if (property == "Settings") {
        Engine::Get().OpenSettings(nullptr);
        return;
    }
    if (property != "InputMode") return;
    switch (FirstItem()) {
        case tip_logic::MENU_TOGGLE: SwitchDirect(!direct_); break;
        case tip_logic::MENU_RETRY: Engine::Get().Retry(); break;
    }
}

}  // namespace yuragi
