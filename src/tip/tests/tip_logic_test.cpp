// The TIP's decisions without TSF.
#include "../tip_logic.h"

#include <cassert>
#include <cstdio>
#include <iostream>
#include <tuple>

using namespace tip_logic;

static Message Parse(const std::string& line) {
    Message m;
    assert(ParseMessage(line, m));
    return m;
}

static void ReadingReplies() {
    // An engine reply as the broker forwards it (with the sid it added).
    Message r = Parse(R"({"sid":4,"seq":17,"direct":false,
        "composition":"か","commit":"","converted":true,"fsm":"S1","n_tokens":1,
        "timer":1234,"candidates":["花","x"],"cand_index":1,"segments":[
        {"start":0,"end":1,"display_start":0,"display_end":1}],"focus":0,
        "candidate_page":2,"has_next_page":true,
        "predicting":false,"pending":true})");
    assert(r.has_seq && r.seq == 17 && r.engine && !r.hello);
    assert(r.composition == "\xE3\x81\x8B" && r.converted && r.pending);
    assert(r.has_timer && r.timer == 1234 && r.n_tokens == 1 && r.page == 2);
    assert(r.candidates.size() == 2 && r.cand_index == 1 && r.has_next_page);
    assert(r.candidate_notes.empty());  // older engines still show their candidates
    assert(r.segments.size() == 1 && r.segments[0].display_end == 1);
    assert(r.ambiguous_ranges.empty());
    auto raw = Parse(R"({"composition":"abc","ambiguous_ranges":[
        {"display_start":1,"display_end":3},{"display_start":-1,"display_end":2},
        {"display_start":2,"display_end":2},{}]})");
    assert((raw.ambiguous_ranges == std::vector<Segment>{{1, 3}}));
    assert(Parse(R"({"converted":true,"ambiguous_ranges":[
        {"display_start":0,"display_end":1}]})").ambiguous_ranges.empty());

    Message annotated = Parse(R"({"candidates":["花",false,"ハナ","はな"],
        "candidate_notes":[null,"記号","カタカナ"]})");
    assert((annotated.candidate_notes == std::vector<std::string>{"", "カタカナ", ""}));

    // DESIGN「互換の規則」: missing fields default, unknown ones are ignored.
    // An older engine must not leave a previous shortcut on screen.
    auto preview = Parse(R"({"suggesting":true,"suggestion_hint":"Ctrl+変換 で選択"})");
    assert(preview.suggestion_hint == "Ctrl+変換 で選択");
    assert(ParseMessage(R"({"suggesting":true})", preview));
    assert(preview.suggestion_hint == "予測候補");
    Message sparse = Parse(R"({"seq":3,"new_field":{"x":[1]}})");
    assert(sparse.engine && sparse.composition.empty() && !sparse.has_timer);
    assert(sparse.focus == -1 && sparse.candidates.empty() && !sparse.error && sparse.fsm_idle);
    Message held = Parse(R"({"seq":4,"fsm":"S6","commit":"　"})");
    assert(held.composition.empty() && !held.has_timer && !held.fsm_idle);

    // Fields of another type are as good as missing: nothing is read from them.
    Message odd = Parse(R"({"seq":5,"composition":7,"candidates":{},"timer":"soon","focus":"x",
        "segments":[1,{"display_start":"x"}],"commit":null,"converted":"yes"})");
    assert(odd.has_seq && odd.composition.empty() && odd.commit.empty() && !odd.converted);
    assert(odd.candidates.empty() && !odd.has_timer && odd.focus == -1);
    Message text_seq = Parse(R"({"seq":"7"})");
    assert(!text_seq.has_seq);

    Message notjson;
    assert(!ParseMessage("not json", notjson) && !ParseMessage("[1]", notjson));
}

static void ReadingBrokerMessages() {
    Message hello = Parse(R"({"proto":1,"state":"starting"})");
    assert(hello.hello && hello.state == "starting" && !hello.engine);
    Message down = Parse(R"({"seq":9,"state":"down"})");
    assert(down.has_seq && !down.engine && down.state == "down");
    Message event = Parse(R"({"event":"state","state":"ready"})");
    assert(event.event == "state" && event.state == "ready" && !event.has_seq);
}

static void CommittingVisibleText() {
    assert(CommitsVisibleText(Parse(R"({"event":"reset"})")));
    assert(CommitsVisibleText(Parse(R"({"seq":1,"error":true,"composition":""})")));
    assert(CommitsVisibleText(Parse(R"({"seq":2,"state":"down"})")));
    assert(CommitsVisibleText(Parse(R"({"event":"state","state":"down"})")));
    assert(!CommitsVisibleText(Parse(R"({"event":"state","state":"starting"})")));
    assert(!CommitsVisibleText(Parse(R"({"event":"state","state":"ready"})")));
    assert(!CommitsVisibleText(Parse(R"({"seq":3,"composition":"x"})")));
}

static void EatingKeys() {
    const auto table = DefaultKeyTable();

    auto take = [&](uint32_t vk, Mods mods, Phase phase, bool unsettled = false) {
        return WantKey(NormalizeKey(vk, mods), {phase, unsettled}, table);
    };
    Mods none, shift, ctrl, alt, win;
    shift.shift = ctrl.ctrl = alt.alt = win.win = true;
    assert(take(VK_RETURN_, none, Phase::Empty) == Take::Pass);
    assert(take(VK_RETURN_, none, Phase::Empty, true) == Take::Send);
    assert(take(VK_LEFT_, none, Phase::Empty, true) == Take::Send);
    assert(take(0x61, none, Phase::Empty) == Take::Send);  // numpad
    assert(take(VK_SPACE_, shift, Phase::Empty) == Take::Send);
    assert(take('C', ctrl, Phase::Composing) == Take::Send); // commit, then replay
    assert(take(VK_F6_, shift, Phase::Selecting, true) == Take::Pass);
    assert(take(0x12, alt, Phase::Composing) == Take::Pass); // Alt is observed separately
    assert(take('C', win, Phase::Composing) == Take::Pass);
    assert(take('A', none, Phase::Direct) == Take::Pass);

    auto kanji = NormalizeKey(0x19, alt);  // Alt+`
    assert(kanji.Code() == 0x19 && AltOnly(kanji));
    assert(table.global.at(kanji.Code()) == GlobalCommand::Toggle);
    assert(NormalizeKey(0xF3, ctrl).Code() == NormalizeKey(0xF4, ctrl).Code());
    assert(take(0xF4, ctrl, Phase::Composing) == Take::Pass);  // Ctrl+`: Ctrl+半角/全角
    assert(take(0xC0, none, Phase::Composing) == Take::Send);
    auto caps = NormalizeKey(0xF0, shift);  // Shift+CapsLock: 英数
    auto ctrl_caps = NormalizeKey(0xF2, ctrl);  // Ctrl+CapsLock: ひらがな
    assert(caps.Code() == 0xF0 && ctrl_caps.Code() == 0xF2);
    assert(UseGlobal(caps.Code(), {Phase::Empty, true}, table) == GlobalUse::Ask);
    assert(UseGlobal(ctrl_caps.Code(), {Phase::Empty, true}, table) == GlobalUse::Run);
    assert(UseGlobal(caps.Code(), {Phase::Empty, false}, table) == GlobalUse::Run);
    assert(UseGlobal(caps.Code(), {Phase::Composing, false}, table) == GlobalUse::None);
    assert(WantKey(caps, {Phase::Empty, true}, table) == Take::Send);
    assert(WantKey(caps, {Phase::Predicting, false}, table) == Take::Send);

    const Chord width = NormalizeKey(0x1D, shift);
    assert(take(width.vk, width.mods, Phase::Composing) == Take::Send);
    assert(UseGlobal(width.Code(), {Phase::Direct, false}, table) == GlobalUse::Run);
    {
        // 変換 = IME オン: run at the down while the IME is off, judged by the engine while it is on.
        auto ime_keys = table;
        ime_keys.global[0x1C] = GlobalCommand::On;
        assert(UseGlobal(0x1C, {Phase::Direct, false}, ime_keys) == GlobalUse::Run);
        assert(UseGlobal(0x1C, {Phase::Empty, false}, ime_keys) == GlobalUse::Ask);
        assert(WantKey({0x1C, none}, {Phase::Empty, false}, ime_keys) == Take::Send);
        assert(WantKey({0x1C, none}, {Phase::Direct, false}, ime_keys) == Take::Pass);
    }
    assert(table.GlobalAt(Phase::Direct, width.Code()) == GlobalCommand::FullAlnum);
    {
        // 単語登録 set for every phase: with input the engine must get the key, or the window
        // opens without the word and reading. Also right after a character key.
        auto words = table;
        const Chord key = NormalizeKey(0x76, {true, true});  // Ctrl+Shift+F7
        words.global[key.Code()] = GlobalCommand::Words;
        assert(WantKey(key, {Phase::Composing, false}, words) == Take::Send);
        assert(WantKey(key, {Phase::Empty, true}, words) == Take::Send);
    }
    assert(!HoldDuringCarry({0xEB, none}, 0xEB, 0x7B0000, false));
    assert(HoldDuringCarry({0x1D, none}, 0x1D, 0x7B0000, false));

    auto toggle = Parse(R"({"seq":1,"eat":false,"global":"ime_toggle"})");
    assert(toggle.eat == false && toggle.global == GlobalCommand::Toggle);
    auto registered = Parse(R"({"seq":5,"global":"open_word_register",
        "word":"親指","reading":"おやゆび"})");
    assert(registered.global == GlobalCommand::Words && registered.word == "親指" &&
           registered.reading == "おやゆび");
    auto final = Parse(R"({"seq":4,"phase":"empty","commit":"x","global":"future_command",
        "resolved_keys":[{"seq":2,"eat":false,"global":"ime_toggle"},{"seq":3,"eat":false}]})");
    assert(final.phase == Phase::Empty && !final.eat && final.commit == "x");
    assert(!final.global && final.resolved_keys.size() == 2);
    const auto& first = final.resolved_keys[0];
    assert(first.seq == 2 && !first.eat && first.global == GlobalCommand::Toggle);
    assert(!final.resolved_keys[1].global);
    auto deferred = Parse(R"({"seq":8,"resolved_keys":[{"seq":7,"eat":false,
        "global":"open_word_register","word":"語","reading":"ご"}]})");
    assert(deferred.resolved_keys[0].global == GlobalCommand::Words &&
           deferred.resolved_keys[0].word == "語" && deferred.resolved_keys[0].reading == "ご");
    auto pending = Parse(R"({"seq":2,"eat":true,"eat_pending":true,"pending":true})");
    assert(pending.eat_pending && pending.eat == true);
    auto again = Parse(R"({"seq":3,"eat":false,"global":"ime_toggle","again":true})");
    assert(again.again && again.eat == false && again.global == GlobalCommand::Toggle);
    assert(!Parse(R"({"seq":4,"op":"up","global":"ime_toggle"})").again);
}

static void KeysSentInPlace() {
    // A user's table: Ctrl+H sends Backspace (composing keeps 前字削除), Ctrl+Q sends ↑.
    tip_json::Value json;
    const std::string encoded(kDefaultKeyTable);
    assert(tip_json::Parser(encoded).Parse(json));
    auto& global = json.object.at("global").array;
    for (auto [code, id] : {std::pair{0x248, "send_backspace"}, std::pair{0x251, "send_up"}}) {
        tip_json::Value entry;
        assert(tip_json::Parser("{\"code\":" + std::to_string(code) + ",\"command\":\"" + id + "\"}")
               .Parse(entry));
        global.push_back(entry);
    }
    const auto table = ParseKeyTable(json).value();
    Mods ctrl;
    ctrl.ctrl = true;
    const Chord back{'H', ctrl}, up{'Q', ctrl};
    auto take = [&](Chord chord, Phase phase, bool unsettled = false) {
        return WantKey(chord, {phase, unsettled}, table);
    };
    // No input: the TIP sends the key itself, also with the keyboard closed.
    assert(take(back, Phase::Empty) == Take::Pass);
    assert(table.GlobalAt(Phase::Direct, up.Code()) == GlobalCommand::SendUp);
    assert(WorksClosed(GlobalCommand::SendUp) && !WorksClosed(GlobalCommand::Settings));
    // With input: the phase's row runs, or the engine commits before the key is sent.
    assert(take(back, Phase::Composing) == Take::Send);
    assert(table.GlobalAt(Phase::Composing, back.Code()) == GlobalCommand::None);
    assert(take(up, Phase::Composing) == Take::Send);
    assert(take(up, Phase::Empty, true) == Take::Send);
}

static void CharacterKeysComeWithTheTable() {
    // The engine's keyboard names its character keys: VK_OEM_102 (ろ) is one on JIS only.
    tip_json::Value json;
    const std::string encoded(kDefaultKeyTable);
    assert(tip_json::Parser(encoded).Parse(json));
    const auto ansi = ParseKeyTable(json).value();
    Mods none;
    assert(WantKey(NormalizeKey(0xE2, none), {Phase::Empty, false}, ansi) == Take::Pass);
    assert(WantKey(NormalizeKey('A', none), {Phase::Empty, false}, ansi) == Take::Send);
    tip_json::Value vk;
    assert(tip_json::Parser("226").Parse(vk));
    json.object.at("characters").array.push_back(vk);
    const auto jis = ParseKeyTable(json).value();
    assert(WantKey(NormalizeKey(0xE2, none), {Phase::Empty, false}, jis) == Take::Send);
    json.object.erase("characters");
    assert(!ParseKeyTable(json));  // a table without them is not the engine's
}

static void OrderOfReplies() {
    InFlight f;
    assert(!f.Waiting());
    long long a = f.Next(), b = f.Next(), c = f.Next();
    assert(a == 1 && b == 2 && c == 3 && f.Waiting(2));
    assert(f.Answer(1));
    assert(!f.Answer(1));  // already answered
    assert(f.Answer(2) && f.Answer(3));
    assert(!f.Waiting() && f.Last() == 3);

    const auto old = f.Next();
    f.Clear();  // retiring the context drops outstanding requests
    const auto current = f.Next();
    assert(current > old);
    assert(!f.Answer(old) && f.Waiting(current));
    assert(f.Answer(current));

    const auto suggestion = f.Next(false);
    assert(!f.Waiting() && f.Waiting(suggestion));
    const auto key = f.Next();
    assert(f.Waiting() && f.Answer(suggestion) && f.Waiting(key));
    assert(f.Answer(key) && !f.Waiting());

    // A reply that never came (the engine ended): the next one is still in order, the late one is not.
    const auto lost = f.Next(), next = f.Next();
    assert(f.Answer(next) && !f.Answer(lost) && !f.Waiting());

    // A request that could not be written: the one before it is still answered.
    const auto before = f.Next(), unsent = f.Next();
    f.Cancel(unsent);
    assert(f.Waiting(before) && !f.Waiting(unsent) && f.Answer(before) && !f.Waiting());
}

// DESIGN「使えない間の打鍵」: keys go to the engine only when it is ready.
static void ModesFollowTheLinkAndTheBroker() {
    assert(ModeFor(Link::Connected, "ready") == Mode::Normal);
    assert(ModeFor(Link::Connected, "") == Mode::Preparing);  // before the hello reply
    assert(ModeFor(Link::Connected, "starting") == Mode::Preparing);
    assert(ModeFor(Link::Connected, "later") == Mode::Preparing);  // a state this version does not know
    assert(ModeFor(Link::Connected, "down") == Mode::Stopped);
    assert(ModeFor(Link::Unreachable, "ready") == Mode::Stopped);
    assert(ModeFor(Link::NotAllowed, "ready") == Mode::Excluded);
    assert(!SendsKeys(Mode::Preparing) && Toggles(Mode::Preparing));
    assert(!SendsKeys(Mode::Stopped) && !Toggles(Mode::Stopped));
}

static void CarryFollowsOnlyTheReplayAndItsRoot() {
    constexpr uintptr_t form = 11, another_window = 22;
    Carry carry;
    assert(!carry.OnFocusMoved(form, false, 90));  // ordinary focus change
    carry.ReplayPassed(form);
    carry.Pumped();
    assert(!carry.OnFocusMoved(form, false, 95));  // focus moved after the pump

    carry.ReplayPassed(form);
    assert(carry.OnFocusMoved(form, false, 100));
    carry.Pumped();
    assert(carry.OnFocusMoved(form, false, 175));  // another notification for the move
    assert(carry.Started() == 100);
    assert(!carry.OnFocusMoved(another_window, false, 180));
    assert(!carry.Active());

    carry.ReplayPassed(form);
    assert(!carry.OnFocusMoved(form, true, 200));
    carry.ReplayPassed(0);
    assert(!carry.OnFocusMoved(0, false, 210));

    carry.Adopt(form, 220); // Windows delivered a promised down to the new field
    assert(carry.Active() && carry.Started() == 220);
    carry.Finished();
    assert(!carry.OnFocusMoved(form, false, 230));
}

static void HeldKeysRespectScopeAndSystemKeys() {
    constexpr uint64_t start = 100, deadline = start + KEY_BUDGET_MS;
    assert(DeliverHeld({true, true, Scope::Allowed}, start, start) == Deliver::Decide);
    assert(DeliverHeld({true, true, Scope::Password}, start, start) == Deliver::Raw);
    assert(DeliverHeld({true, false, Scope::Unknown}, start, start) == Deliver::Raw);
    assert(DeliverHeld({false, true, Scope::Unknown}, start, start) == Deliver::Raw);
    assert(DeliverHeld({true, true, Scope::Unknown}, deadline - 1, start) == Deliver::Wait);
    assert(DeliverHeld({true, true, Scope::Unknown}, deadline, start) == Deliver::Raw);
    assert(DeliverHeld({true, true, Scope::Unavailable}, deadline - 1, start) == Deliver::Wait);
    assert(DeliverHeld({true, true, Scope::Unavailable}, deadline, start) == Deliver::Raw);
    assert(DeliverHeld({true, true, Scope::Unavailable}, start, std::nullopt) == Deliver::Decide);

    Mods alt{}, ctrl_alt{}, win{}, shift{};
    alt.alt = ctrl_alt.alt = ctrl_alt.ctrl = win.win = shift.shift = true;
    assert(HoldDuringCarry({'A', {}}, 'A', 0, false));
    assert(!HoldDuringCarry({'A', win}, 'A', 0, false));
    assert(!HoldDuringCarry({0x12, alt}, 0x12, 0, false));
    assert(!HoldDuringCarry({0xA0, {}}, 0xA0, 0, false));
    assert(!HoldDuringCarry({0x15, {}}, 0x15, 0x3A << 16, false));  // kbd101 Ctrl+Shift+CapsLock
    assert(!HoldDuringCarry({0x15, {}}, 0x15, 0x70 << 16, false));  // kbd106 Ctrl+Shift+ひらがな
    assert(!HoldDuringCarry({0x14, {}}, 0x14, 0x3A << 16, false));
    assert(!HoldDuringCarry({0x14, shift}, 0x14, 0x3A << 16, false));  // kbd106 Shift+英数
    assert(!HoldDuringCarry({'F', alt}, 'F', 0, false));
    assert(HoldDuringCarry({'F', ctrl_alt}, 'F', 0, false));
    assert(HoldDuringCarry({0x19, {}}, 0x19, 0, true));
    assert(!HoldDuringCarry({0x19, {}}, 0x19, 0, false));
}

static void CandidatePlacement() {
    assert(CandidateTop(400, 420, 176, 4, 1000) == 424);  // room below
    assert(CandidateTop(800, 820, 176, 4, 1000) == 824);  // exactly fits
    assert(CandidateTop(800, 820, 177, 4, 1000) == 619);  // one pixel past: above
    assert(CandidateTop(-120, -100, 176, 4, 0) == -300);  // monitor above the primary
    assert(CandidateTop(1180, 1210, 264, 6, 1440) == 910);  // scaled height and gap
}

static void CandidatePopupLayout() {
    const auto m = ScalePopup(144);
    const auto compact = MeasurePopup(m, 1920, 1, -1, m.text_font, 0, 0, false);
    const auto paged = MeasurePopup(m, 1920, 9, 8, 2000, 60, 100, false);
    assert(compact.width < paged.width && compact.selected == -1);
    assert(compact.footer_top == compact.height);
    assert(paged.width == m.max_width && paged.text_right - paged.text_left < 2000);
    assert(paged.text_right < paged.note_left);
    assert(paged.Row(m, paged.selected).bottom < paged.footer_top && paged.footer_top < paged.height);
    const auto narrow = MeasurePopup(m, 320, 1, 8, 2000, 60, 0, false);
    assert(narrow.width <= 320 && narrow.selected == -1);
    assert(narrow.text_left < narrow.text_right && narrow.text_right < narrow.note_left);

}

static void Requests() {
    Mods m;
    m.shift = m.alt = true;
    assert(KeyRequest(7, true, 74, 123, m) ==
           R"({"seq":7,"op":"down","vk":74,"t":123,"mods":["shift","alt"]})");
    KeyContext context;
    assert(KeyRequest(8, true, 65, 124, {}, &context) ==
           R"({"seq":8,"op":"down","vk":65,"t":124,"mods":[],"left_context":null})");
    assert(KeyRequest(9, true, 65, 125, {}, nullptr, true) ==
           R"({"seq":9,"op":"down","vk":65,"t":125,"mods":[],"caps_lock":true})");
    context.disconnected = true;
    context.text = "";
    assert(KeyRequest(8, true, 65, 124, {}, &context) ==
           R"({"seq":8,"op":"down","vk":65,"t":124,"mods":[],"left_context":"","after_commit_seq":null})");
    context.disconnected = false;
    context.text.reset();
    context.after_commit_seq = 7;
    assert(KeyRequest(8, true, 65, 124, {}, &context) ==
           R"({"seq":8,"op":"down","vk":65,"t":124,"mods":[],"left_context":null,"after_commit_seq":7})");
    context.text = "原稿の誤字を\"\n";
    tip_json::Value key;
    assert(tip_json::Parser(KeyRequest(8, true, 65, 124, {}, &context)).Parse(key));
    assert(key.Get("left_context").text == *context.text);
    assert(OpRequest(8, "set_direct", "\"direct\":true") ==
           R"({"seq":8,"op":"set_direct","direct":true})");
    const std::string hello = Hello();
    tip_json::Value v;
    assert(tip_json::Parser(hello).Parse(v) && v.Get("op").text == "hello");
}

static void LeftContextTail() {
    std::wstring tail = {0xd842, 0xdfb7};  // U+20BB7
    tail.append(199, L'あ');
    assert(ContextTail(L"それより前" + tail, false) == tail);
    assert(ContextTail(tail, false) == tail);
    assert(ContextTail(L"", false) == L"");
    auto cut = std::wstring(1, 0xdfb7) + tail;
    assert(ContextTail(cut, true) == tail);
    assert(ContextTail(cut, false) == tail);  // a lone surrogate before the tail is cut off with it
    assert(!ContextTail(tail + std::wstring(1, 0xd842), true));
    std::wstring astral;
    for (size_t i = 0; i < CONTEXT_CHARS; ++i) astral += {0xd842, 0xdfb7};
    assert(ContextTail(astral, true) == astral);
}

static int CompareEngineKeys() {
    const auto table = DefaultKeyTable();
    std::string name;
    unsigned vk, flags;
    bool sends;
    size_t checked = 0;
    while (std::cin >> name >> vk >> flags >> sends) {
        auto it = std::find(kPhaseNames.begin(), kPhaseNames.end(), name);
        assert(it != kPhaseNames.end());
        auto phase = static_cast<Phase>(it - kPhaseNames.begin());
        Mods mods{bool(flags & 1), bool(flags & 2), bool(flags & 4), bool(flags & 8)};
        if ((WantKey(NormalizeKey(vk, mods), {phase, false}, table) == Take::Send) != sends) {
            std::fprintf(stderr, "%s vk=%u mods=%u disagrees with engine\n", name.c_str(), vk, flags);
            return 1;
        }
        ++checked;
    }
    return std::cin.eof() && checked > 0 ? 0 : 1;
}

// DESIGN「接続」: keystrokes try the connection at most once per CONNECT_MIN_INTERVAL_MS;
// a new gate (a new activation) tries at once.
void ConnectAttemptsKeepTheirInterval() {
    ConnectGate gate;
    assert(gate.Allow(5000));
    assert(!gate.Allow(5000 + CONNECT_MIN_INTERVAL_MS - 1));
    assert(gate.Allow(5000 + CONNECT_MIN_INTERVAL_MS));
    gate = {};
    assert(gate.Allow(5000 + CONNECT_MIN_INTERVAL_MS + 1));
}

int main(int argc, char** argv) {
    if (argc == 2 && std::string_view(argv[1]) == "--key-cases") return CompareEngineKeys();
    ReadingReplies();
    ReadingBrokerMessages();
    CommittingVisibleText();
    EatingKeys();
    KeysSentInPlace();
    CharacterKeysComeWithTheTable();
    OrderOfReplies();
    ModesFollowTheLinkAndTheBroker();
    ConnectAttemptsKeepTheirInterval();
    CarryFollowsOnlyTheReplayAndItsRoot();
    HeldKeysRespectScopeAndSystemKeys();
    CandidatePlacement();
    CandidatePopupLayout();
    Requests();
    LeftContextTail();
    std::puts("tip_logic_test: all passed");
    return 0;
}
