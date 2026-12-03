// The input program's side of the input fields (docs/UBUNTU.md §3.2–§3.5): takes the keys IBus
// gives, asks the engine, shows the text being converted and the candidates, commits. IBus joins
// every field to the same one engine: there is one of this, for both input sources.
#pragma once

#include <ibus.h>

#include <deque>
#include <map>
#include <optional>
#include <set>
#include <string>

#include "engine.h"
#include "keys.h"

namespace yuragi {

class Input : public Session {
public:
    static Input& Get();

    // The IBus engine's calls. engine: the one of the input source that is selected.
    bool ProcessKey(IBusEngine* engine, uint32_t keyval, uint32_t keycode, uint32_t state);
    void Enable(IBusEngine* engine);
    void FocusIn(IBusEngine* engine);
    void EndInput();  // focus out, reset, disable: IBus commits what is shown
    void ContentType(uint32_t purpose);
    void Activate(const std::string& property);
    void Destroyed(IBusEngine* engine);

    void Receive(const tip_logic::Message& m) override;

private:
    Input();
    struct Down {
        uint32_t keyval, keycode, state;
        uint32_t vk;  // 0: the engine has no name for it
        int64_t t;
    };
    struct Answer {
        bool eat, again;
    };

    tip_logic::Mods ModsOf(uint32_t state) const;
    long long SendDown(const Down& key);
    bool Decide(const Down& key, long long seq);
    std::optional<Answer> AnswerTo(long long seq);
    bool RunGlobal(const Down& key);
    bool Run(tip_logic::GlobalCommand command);
    void SwitchDirect(bool direct);
    void SetMode(const char* mode);
    long long Request(const std::string& op, const std::string& extra = "", std::optional<int64_t> t = {});
    std::string Context();
    void Forward(uint32_t keyval, uint32_t keycode, uint32_t state);
    void UpdatePreedit(const tip_logic::Message& m);
    void HidePreedit();
    void CommitShown();
    void ShowCandidates(const tip_logic::Message& m);
    void HideCandidates();
    void EngineLost();
    void SetTimer(std::optional<int64_t> at);
    void SetSuggestTimer(std::optional<int64_t> at);
    tip_logic::Mode CurrentMode() const;
    int FirstItem() const;
    void UpdateProperties();
    void RegisterProperties();

    keys::Table keys_;
    IBusEngine* engine_ = nullptr;
    std::string keyboard_ = "jis106";
    std::string state_;  // the engine's, as the watcher tells it: ready, starting, down
    bool direct_ = true;  // docs/UBUNTU.md §3.5: direct input when the program starts
    std::string input_mode_ = "hiragana";
    bool password_ = false;
    tip_logic::Phase phase_ = tip_logic::Phase::Empty;
    bool idle_ = true;  // the engine holds no key whose chord is still being judged
    std::string shown_;  // the text being converted, on screen
    std::deque<long long> waiting_;  // requests without a reply yet, oldest first
    std::set<long long> asked_;  // the downs ProcessKey waits for
    std::map<long long, Answer> answers_;
    // The downs the engine has not decided: one it passes later goes to the application then.
    std::map<long long, Down> undecided_;
    std::map<uint64_t, uint32_t> pressed_;  // the downs sent, by key: their ups go too
    long long ignore_before_ = 0;  // replies to requests older than this change nothing (a reset followed)
    long long last_sent_ = 0;  // a suggestion answered after a newer request is stale
    std::optional<std::pair<long long, std::string>> last_commit_;  // DESIGN「通信」 after_commit_seq
    unsigned timer_ = 0, suggest_timer_ = 0;
    IBusPropList* properties_ = nullptr;
    IBusProperty* mode_property_ = nullptr;
    IBusProperty* settings_property_ = nullptr;
};

}  // namespace yuragi
