// yuragi TSF text service (DESIGN「TIP」).
//
// The TIP runs inside other people's applications, so it does as little as
// possible: it sends keys to the broker over a named pipe and writes the
// replies on screen. The broker starts Python and supervises the engine.
// See DESIGN「ブローカーを起動する条件」 for when the TIP starts the broker.
// Its decisions that need no TSF live in tip_logic.h (tested on any OS).
//
// Practices from SampleIME / CorvusSKK / Mozc:
//   - disabled / empty context / keyboard closed: not our key
//   - empty composition: Back/Enter/Esc go to the application
//   - RequestEditSession: SYNC, then ASYNCDONTCARE on TF_E_SYNCHRONOUS
// Never block ActivateEx (Windows 11's TextInputHost is shared).

#include <windows.h>
#include <oleauto.h>
#include <olectl.h>
#include <initguid.h>
#include <msctf.h>
#include <tsattrs.h>
#include <ctffunc.h>
#include <inputscope.h>

#include <algorithm>
#include <cstdio>
#include <cwchar>
#include <deque>
#include <memory>
#include <string>
#include <vector>
#include <wrl/client.h>

#include "attributes.h"
#include "broker_link.h"
#include "com_object.h"
#include "icons.h"
#include "tip_common.h"
#include "tip_json.h"
#include "tip_logic.h"
#include "tip_popup.h"

using tip_logic::Link;
using tip_logic::Message;
using tip_logic::Mode;
using Microsoft::WRL::ComPtr;

// Key times for the chord FSM: the high-resolution counter.
static ULONGLONG NowMs() {
    static LARGE_INTEGER frequency = [] {
        LARGE_INTEGER f;
        QueryPerformanceFrequency(&f);
        return f;
    }();
    LARGE_INTEGER c;
    QueryPerformanceCounter(&c);
    return (ULONGLONG)(c.QuadPart * 1000 / frequency.QuadPart);
}

static UINT VkOf(WPARAM w) { return (UINT)(w & 0xFF); }

static tip_logic::Mods HeldMods() {
    tip_logic::Mods m;
    m.shift = (GetKeyState(VK_SHIFT) & 0x8000) != 0;
    m.ctrl = (GetKeyState(VK_CONTROL) & 0x8000) != 0;
    m.alt = (GetKeyState(VK_MENU) & 0x8000) != 0;
    m.win = ((GetKeyState(VK_LWIN) | GetKeyState(VK_RWIN)) & 0x8000) != 0;
    return m;
}

// A compartment's value as a LONG, when it has one.
static std::optional<LONG> ReadCompartment(ITfCompartmentMgr* cm, REFGUID guid) {
    std::optional<LONG> value;
    ComPtr<ITfCompartment> c;
    if (SUCCEEDED(cm->GetCompartment(guid, &c)) && c) {
        VARIANT v;
        VariantInit(&v);
        if (SUCCEEDED(c->GetValue(&v)) && v.vt == VT_I4) value = v.lVal;
        VariantClear(&v);
    }
    return value;
}

static bool WriteCompartment(ITfCompartmentMgr* cm, TfClientId id, REFGUID guid, LONG value) {
    ComPtr<ITfCompartment> c;
    if (FAILED(cm->GetCompartment(guid, &c)) || !c) return false;
    VARIANT v;
    VariantInit(&v);
    v.vt = VT_I4;
    v.lVal = value;
    const bool changed = SUCCEEDED(c->SetValue(id, &v));
    VariantClear(&v);
    return changed;
}

// Disabled or empty contexts are not ours (SampleIME / CorvusSKK / Mozc).
// Why the focused field takes no keys, or nullptr when it does.
static const wchar_t* DisabledReason(ITfThreadMgr* tm) {
    if (!tm) return L"no-thread-manager";
    ComPtr<ITfDocumentMgr> dm;
    if (FAILED(tm->GetFocus(&dm)) || !dm) return L"no-focus-document";
    ComPtr<ITfContext> ctx;
    if (FAILED(dm->GetTop(&ctx)) || !ctx) return L"no-context";
    const wchar_t* reason = nullptr;
    ComPtr<ITfCompartmentMgr> cm;
    if (SUCCEEDED(ctx->QueryInterface(IID_ITfCompartmentMgr, &cm)) && cm) {
        if (ReadCompartment(cm.Get(), GUID_COMPARTMENT_KEYBOARD_DISABLED).value_or(0))
            reason = L"keyboard-disabled";
        else if (ReadCompartment(cm.Get(), GUID_COMPARTMENT_EMPTYCONTEXT).value_or(0))
            reason = L"empty-context";
    }
    return reason;
}

static bool KeyboardDisabled(ITfThreadMgr* tm) { return DisabledReason(tm) != nullptr; }

// The thread's open/close (DESIGN「オンとオフ」), or nothing while no one has set it.
static std::optional<bool> KeyboardOpen(ITfThreadMgr* tm) {
    if (!tm) return std::nullopt;
    ComPtr<ITfCompartmentMgr> cm;
    if (FAILED(tm->QueryInterface(IID_ITfCompartmentMgr, &cm)) || !cm) return std::nullopt;
    const auto value = ReadCompartment(cm.Get(), GUID_COMPARTMENT_KEYBOARD_OPENCLOSE);
    if (!value) return std::nullopt;
    return *value != 0;
}

static bool KeyboardClosed(ITfThreadMgr* tm) { return !tm || KeyboardOpen(tm) == false; }

static bool SetKeyboardOpen(ITfThreadMgr* tm, TfClientId id, bool open) {
    if (!tm || id == TF_CLIENTID_NULL) return false;
    ComPtr<ITfCompartmentMgr> cm;
    if (FAILED(tm->QueryInterface(IID_ITfCompartmentMgr, &cm)) || !cm) return false;
    return WriteCompartment(cm.Get(), id, GUID_COMPARTMENT_KEYBOARD_OPENCLOSE, open ? 1 : 0);
}

static bool ReadJsonFile(const std::wstring& path, tip_json::Value& value) {
    FILE* f = nullptr;
    if (_wfopen_s(&f, path.c_str(), L"rb") || !f) return false;
    std::string bytes;
    char buf[4096];
    size_t n;
    while ((n = fread(buf, 1, sizeof(buf), f)) != 0) bytes.append(buf, n);
    fclose(f);
    if (bytes.compare(0, 3, "\xEF\xBB\xBF") == 0) bytes.erase(0, 3);
    return tip_json::Parser(bytes).Parse(value) && value.kind == tip_json::Value::Object;
}

// %USERPROFILE%\.yuragi-ime\tip.json (optional):
//   {"log":false,"log_text":false,"document_context":true}
struct TipConfig {
    bool log = false, log_text = false;
    bool document_context = true;
    void Load() {
        wchar_t profile[MAX_PATH];
        DWORD n = GetEnvironmentVariableW(L"USERPROFILE", profile, MAX_PATH);
        if (!n || n >= MAX_PATH) return;
        tip_json::Value v;
        if (!ReadJsonFile(std::wstring(profile) + L"\\.yuragi-ime\\tip.json", v)) return;
        tip_logic::ReadBool(v, "log", log);
        tip_logic::ReadBool(v, "log_text", log_text);
        tip_logic::ReadBool(v, "document_context", document_context);
    }
};

static std::optional<uint32_t> TextForeground(ITfContext* ctx, TfEditCookie ec, ITfRange* range) {
    ComPtr<ITfReadOnlyProperty> prop;
    HRESULT hr = ctx->GetAppProperty(TSATTRID_Font_Style_Color, &prop);
    if (!prop) return std::nullopt;
    VARIANT v;
    VariantInit(&v);
    if (hr == S_OK) hr = prop->GetValue(ec, range, &v);
    std::optional<uint32_t> color;
    if (hr == S_OK) {
        switch (v.vt) {
        case VT_I4: color = static_cast<uint32_t>(v.lVal); break;
        case VT_UI4: color = v.ulVal; break;
        case VT_INT: color = static_cast<uint32_t>(v.intVal); break;
        case VT_UINT: color = v.uintVal; break;
        }
    }
    VariantClear(&v);
    return color;
}

// -- the input field's kind (DESIGN「パスワード欄」) -------------------------------------------------

static tip_logic::Scope FieldScope(ITfContext* ctx, TfEditCookie ec, ITfRange* range) {
    using tip_logic::Scope;
    Scope kind = Scope::Unavailable;
    ComPtr<ITfReadOnlyProperty> prop;
    HRESULT property_hr = ctx->GetAppProperty(GUID_PROP_INPUTSCOPE, &prop);
    if (property_hr == S_FALSE) return Scope::Allowed;
    if (property_hr == S_OK) {
        VARIANT v;
        VariantInit(&v);
        HRESULT hr = prop->GetValue(ec, range, &v);
        if (SUCCEEDED(hr) && v.vt == VT_EMPTY) {
            kind = Scope::Allowed;
        } else if (SUCCEEDED(hr) && v.vt == VT_UNKNOWN && v.punkVal) {
            ComPtr<ITfInputScope> scope;
            if (SUCCEEDED(v.punkVal->QueryInterface(IID_ITfInputScope, &scope))) {
                InputScope* scopes = nullptr;
                UINT count = 0;
                if (SUCCEEDED(scope->GetInputScopes(&scopes, &count))) {
                    kind = Scope::Allowed;
                    for (UINT i = 0; i < count; ++i)
                        if (scopes[i] == IS_PASSWORD || scopes[i] == IS_NUMERIC_PASSWORD)
                            kind = Scope::Password;
                }
                CoTaskMemFree(scopes);
            }
        }
        VariantClear(&v);
    }
    return kind;
}

static tip_logic::Scope SelectionScope(ITfContext* ctx, TfEditCookie ec) {
    TF_SELECTION selection{};
    ULONG fetched = 0;
    if (FAILED(ctx->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &selection, &fetched)) || !fetched)
        return tip_logic::Scope::Unavailable;
    ComPtr<ITfRange> range;
    range.Attach(selection.range);
    return FieldScope(ctx, ec, range.Get());
}

// -- composition and its edits ------------------------------------------------------

static bool SameObject(IUnknown* a, IUnknown* b) {
    if (!a || !b) return false;
    if (a == b) return true;
    ComPtr<IUnknown> x, y;
    return SUCCEEDED(a->QueryInterface(IID_PPV_ARGS(&x))) &&
           SUCCEEDED(b->QueryInterface(IID_PPV_ARGS(&y))) && x && x.Get() == y.Get();
}

// The host may move the range twice before the next message. Even cleanup
// needs the edit cookie of its current owner, which need not have focus.
static ComPtr<ITfContext> CompositionOwner(ITfComposition* composition) {
    if (!composition) return {};
    ComPtr<ITfComposition> kept(composition);
    ComPtr<ITfRange> range;
    ComPtr<ITfContext> owner;
    if (SUCCEEDED(kept->GetRange(&range)) && range) range->GetContext(&owner);
    return owner;
}

struct CompositionState {
    // What the last preedit write left on screen (Write): a reply that shows the same is
    // not written again (the engine answers up and timeout with the same text).
    struct Shown {
        std::wstring text;
        std::vector<tip_logic::Segment> segments, ambiguous_ranges;
        int focus, caret;
        bool converted, editing;
        bool operator==(const Shown& o) const {
            return text == o.text && focus == o.focus && caret == o.caret && converted == o.converted &&
                   editing == o.editing && segments == o.segments && ambiguous_ranges == o.ambiguous_ranges;
        }
    };
    ComPtr<ITfContext> ctx;
    ComPtr<ITfComposition> composition;
    ComPtr<ITfRange> commit_end;
    long long commit_seq = 0;
    long long applied_seq = 0;
    bool track_commit;
    bool disconnected = false;
    bool active = true, ending = false, position_pending = false, show_candidates = false;
    bool suspended = false, writing = false;
    std::optional<Shown> shown;  // while composition is set
    std::vector<Message> pending;
    CompositionState(ITfContext* c, bool track)
        : ctx(c), track_commit(track), disconnected(track) {}
    void BreakContinuity() {
        commit_end.Reset();
        commit_seq = 0;
        disconnected = true;
    }
    // Outstanding requests retain their original context and must never
    // receive the new editor's range or edit cookie.
    std::shared_ptr<CompositionState> Transfer(ITfContext* dest, bool track) {
        auto next = std::make_shared<CompositionState>(dest, track);
        active = false;
        next->composition.Swap(composition);
        next->pending.swap(pending);
        next->applied_seq = applied_seq;
        next->show_candidates = show_candidates;
        next->disconnected = true;
        return next;
    }
};

// Python's display offsets count code points; TSF ranges count UTF-16 units.
static LONG Utf16Offset(const std::wstring& text, int codepoints) {
    size_t i = 0;
    for (int n = 0; n < codepoints && i < text.size(); ++n) {
        wchar_t c = text[i++];
        if (c >= 0xd800 && c <= 0xdbff && i < text.size() &&
            text[i] >= 0xdc00 && text[i] <= 0xdfff) ++i;
    }
    return (LONG)i;
}

// Read the caret under an edit cookie; hide the popup when the text is not laid out.
static void PlacePopup(TfEditCookie ec, ITfContext* ctx, ITfRange* caret, TipPopup& popup,
                       bool log_candidates = false) {
    if (!popup.HasRows()) return;
    ComPtr<ITfContextView> view;
    bool positioned = false;
    if (SUCCEEDED(ctx->GetActiveView(&view))) {
        RECT rect{};
        BOOL clipped = FALSE;
        // S_OK with no height means the text is not visible. A collapsed caret
        // in Notepad can have zero width even when it is visible.
        if (SUCCEEDED(view->GetTextExt(ec, caret, &rect, &clipped)) && rect.bottom > rect.top) {
            bool first_show = log_candidates && !IsWindowVisible(popup.Window());
            positioned = popup.Place(rect, g_hinst);
            if (positioned && first_show)
                Log(L"candidate shown window=%p t=%llu", static_cast<void*>(popup.Window()), NowMs());
        }
    }
    if (!positioned) popup.Hide();
}

using RetiredStates = std::vector<std::shared_ptr<CompositionState>>;
static constexpr UINT kKeysMessage = WM_APP + 2;

class EditSession final : public ComObject<EditSession, ITfEditSession> {
public:
    void* InterfaceFor(REFIID riid) {
        if (riid != IID_IUnknown && riid != IID_ITfEditSession) return nullptr;
        return static_cast<ITfEditSession*>(this);
    }
    enum Kind { Apply, Finalize, Position };
    EditSession(Kind kind, std::shared_ptr<CompositionState> state, ITfCompositionSink* sink,
                const TfGuidAtom* atoms, TipPopup& candidate, RetiredStates* retired, HWND keys)
        : kind_(kind), state_(std::move(state)), sink_(sink), candidate_(candidate), retired_(retired),
          keys_(keys) {
        for (int i = 0; i < kAttributeCount; ++i) atoms_[i] = atoms[i];
    }
    ~EditSession() {
        if (kind_ == Position) state_->position_pending = false;
    }
    HRESULT STDMETHODCALLTYPE DoEditSession(TfEditCookie ec) override {
        if (state_->suspended && kind_ != Finalize) return S_OK;
        if (kind_ == Position) {
            state_->position_pending = false;
            if (!state_->active || !state_->composition || !state_->show_candidates ||
                !candidate_.HasRows()) return S_OK;
            ComPtr<ITfRange> caret;
            if (SUCCEEDED(state_->composition->GetRange(&caret))) {
                caret->Collapse(ec, TF_ANCHOR_END);
                PlacePopup(ec, state_->ctx.Get(), caret.Get(), candidate_, g_log);
            }
            return S_OK;
        }
        if (kind_ == Finalize) return FinalizeState(ec, state_);
        if (!state_->active) return S_OK;
        // Synchronous edits can overtake queued asynchronous cleanup: finish
        // the retired compositions of this context first (keeping their text).
        for (const auto& old : *retired_) {
            if (old->ctx.Get() == state_->ctx.Get() && old->composition) {
                HRESULT hr = FinalizeState(ec, old);
                if (FAILED(hr)) {
                    // The replies waiting here are not written; they count as applied, as when the
                    // application refuses the session, so the keys behind them still go out.
                    if (!state_->pending.empty()) state_->applied_seq = state_->pending.back().seq;
                    state_->pending.clear();
                    state_->BreakContinuity();
                    PostMessageW(keys_, kKeysMessage, 0, 0);
                    return hr;
                }
            }
        }
        retired_->erase(std::remove_if(retired_->begin(), retired_->end(),
            [](const std::shared_ptr<CompositionState>& old) { return !old->composition; }),
            retired_->end());
        std::vector<Message> pending;
        pending.swap(state_->pending);
        for (auto it = pending.begin(); it != pending.end(); ++it) {
            if (!state_->active) break;
            if (state_->suspended) {
                state_->pending.insert(state_->pending.begin(), it, pending.end());
                break;
            }
            const auto& r = *it;
            // A converted phrase can commit and start the next composition in
            // the same reply. Apply both in order under the same edit cookie.
            HRESULT hr = S_OK;
            state_->writing = true;
            if (!r.commit.empty()) hr = Write(ec, Utf8ToWide(r.commit), true, r);
            if (SUCCEEDED(hr) && state_->active) {
                if (state_->suspended) defer_preedit_ = true;
                else hr = Write(ec, Utf8ToWide(r.composition), false, r);
            }
            state_->writing = false;
            if (defer_preedit_) {
                // A commit in this reply already ran. Retry only the preedit
                // with an edit cookie from the confirmed destination.
                it->commit.clear();
                state_->pending.insert(state_->pending.begin(), it, pending.end());
                break;
            }
            // A failure leaves the rest of the batch unwritten. It counts as applied, as
            // when the application refuses the session, so the keys waiting on those
            // replies still go out (KEYBIND §7.6: no silent way out).
            state_->applied_seq = FAILED(hr) ? pending.back().seq : r.seq;
            PostMessageW(keys_, kKeysMessage, 0, 0);
            if (FAILED(hr)) {
                state_->BreakContinuity();
                return hr;
            }
        }
        return S_OK;
    }

private:
    HRESULT End(TfEditCookie ec, const std::shared_ptr<CompositionState>& state) {
        if (!state->composition) return S_OK;
        state->ending = true;
        ComPtr<ITfComposition> comp;
        comp.Swap(state->composition);
        state->shown.reset();
        HRESULT hr = comp->EndComposition(ec);
        state->ending = false;
        return hr;
    }
    // DESIGN「見えている文字の確定」: the text stays as shown; only the conversion ends.
    HRESULT FinalizeState(TfEditCookie ec, const std::shared_ptr<CompositionState>& state) {
        if (!state->composition) return S_OK;
        ComPtr<ITfRange> range;
        HRESULT hr = state->composition->GetRange(&range);
        if (SUCCEEDED(hr)) {
            ComPtr<ITfProperty> prop;
            if (SUCCEEDED(state->ctx->GetProperty(GUID_PROP_ATTRIBUTE, &prop)))
                prop->Clear(ec, range.Get());
        }
        return End(ec, state);
    }
    void Attribute(TfEditCookie ec, ITfProperty* prop, ITfRange* range, TfGuidAtom atom) {
        if (atom == TF_INVALID_GUIDATOM) return;
        VARIANT v; VariantInit(&v); v.vt = VT_I4; v.lVal = (LONG)atom;
        prop->SetValue(ec, range, &v);
    }
    HRESULT Write(TfEditCookie ec, const std::wstring& text, bool commit, const Message& reply) {
        if (commit) state_->BreakContinuity();
        const bool editing = !commit && reply.phase == tip_logic::Phase::Editing &&
                             reply.focus >= 0 && (size_t)reply.focus < reply.segments.size();
        int caret_position = commit ? reply.commit_caret : reply.caret;
        if (caret_position < 0 && editing) caret_position = reply.segments[reply.focus].display_end;
        CompositionState::Shown shown{text, reply.segments, reply.ambiguous_ranges, reply.focus,
                                      caret_position, reply.converted, editing};
        // The same preedit again: no text, attribute or selection change reaches the application.
        const bool unchanged = !commit && state_->composition && state_->shown == shown;
        ITfContext* ctx = state_->ctx.Get();
        ComPtr<ITfRange> range;
        HRESULT hr = S_OK;
        if (state_->composition) {
            hr = state_->composition->GetRange(&range);
            if (SUCCEEDED(hr) && !unchanged)
                hr = range->SetText(ec, 0, text.data(), (LONG)text.size());
        } else if (!text.empty()) {
            ComPtr<ITfInsertAtSelection> ins;
            hr = ctx->QueryInterface(IID_ITfInsertAtSelection, &ins);
            if (SUCCEEDED(hr)) {
                // Acquire ownership before inserting preedit. StartComposition
                // can return S_OK with a null composition when the app rejects it.
                hr = commit ? ins->InsertTextAtSelection(ec, 0, text.data(), (LONG)text.size(), &range) :
                              ins->InsertTextAtSelection(ec, TF_IAS_QUERYONLY, L"", 0, &range);
            }
            if (SUCCEEDED(hr) && range && !commit) {
                ComPtr<ITfContextComposition> cc;
                hr = ctx->QueryInterface(IID_ITfContextComposition, &cc);
                if (SUCCEEDED(hr)) {
                    hr = cc->StartComposition(ec, range.Get(), sink_.Get(), &state_->composition);
                    if (SUCCEEDED(hr)) {
                        if (!state_->composition) hr = E_FAIL;
                        else if (state_->suspended) defer_preedit_ = true;
                        else hr = range->SetText(ec, 0, text.data(), (LONG)text.size());
                    }
                }
            }
        }
        if (FAILED(hr) || !range) return commit && SUCCEEDED(hr) ? E_FAIL : hr;
        // SetText can also reenter the focus sink. Do not move the selection
        // in the old field after the host has handed off the range.
        if (!commit && !text.empty() && (state_->suspended || !state_->active)) return hr;
        ComPtr<ITfProperty> prop;
        if (!unchanged && SUCCEEDED(ctx->GetProperty(GUID_PROP_ATTRIBUTE, &prop))) {
            prop->Clear(ec, range.Get());
            if (!commit && !text.empty()) {
                // Ask once for the original foreground before applying our own color.
                auto ambiguous = reply.ambiguous_ranges.empty() ? tip_logic::RawInput :
                                 tip_logic::AmbiguousInput(TextForeground(ctx, ec, range.Get()));
                Attribute(ec, prop.Get(), range.Get(),
                          atoms_[reply.converted ? tip_logic::Converted : tip_logic::RawInput]);
                // Raw input already has the default attribute across the whole range.
                const auto& ranges = reply.converted ? reply.segments : reply.ambiguous_ranges;
                const size_t count = reply.converted || ambiguous != tip_logic::RawInput ? ranges.size() : 0;
                for (size_t i = 0; i < count; ++i) {
                    const auto& seg = ranges[i];
                    LONG start = Utf16Offset(text, seg.display_start);
                    LONG end = Utf16Offset(text, seg.display_end);
                    ComPtr<ITfRange> part;
                    if (SUCCEEDED(range->Clone(&part))) {
                        LONG moved = 0;
                        part->Collapse(ec, TF_ANCHOR_START);
                        part->ShiftEnd(ec, end, &moved, nullptr);
                        part->ShiftStart(ec, start, &moved, nullptr);
                        const bool focused = (int)i == reply.focus;
                        auto attribute = !reply.converted ? ambiguous :
                                         !focused ? tip_logic::Converted :
                                         editing ? tip_logic::RawInput : tip_logic::FocusedSegment;
                        Attribute(ec, prop.Get(), part.Get(), atoms_[attribute]);
                    }
                }
            }
        }
        ComPtr<ITfRange> caret;
        HRESULT caret_hr = range->Clone(&caret);
        if (SUCCEEDED(caret_hr)) {
            caret_hr = caret->Collapse(ec, caret_position >= 0 ? TF_ANCHOR_START : TF_ANCHOR_END);
            if (SUCCEEDED(caret_hr) && caret_position > 0) {
                LONG moved = 0;
                LONG offset = Utf16Offset(text, caret_position);
                caret_hr = caret->ShiftEnd(ec, offset, &moved, nullptr);
                if (SUCCEEDED(caret_hr)) caret_hr = caret->Collapse(ec, TF_ANCHOR_END);
            }
        }
        if (SUCCEEDED(caret_hr)) {
            if (!unchanged) {
                TF_SELECTION selection{};
                selection.range = caret.Get(); selection.style.ase = TF_AE_NONE;
                caret_hr = ctx->SetSelection(ec, 1, &selection);
            }
            if (!commit && reply.ShowsCandidates())
                PlacePopup(ec, ctx, caret.Get(), candidate_, g_log);
        }
        if (commit || text.empty()) hr = End(ec, state_);
        else if (SUCCEEDED(caret_hr)) state_->shown = std::move(shown);
        else state_->shown.reset();
        if (FAILED(caret_hr)) {
            state_->BreakContinuity();
        } else if (commit && caret_position < 0 && SUCCEEDED(hr) && state_->active) {
            // A commit in the middle keeps the document context disconnected:
            // its caret is not the end of the text we committed.
            state_->disconnected = false;
            if (state_->track_commit) {
                // The next preedit can be inserted at this position in this same edit.
                if (SUCCEEDED(caret->SetGravity(ec, TF_GRAVITY_BACKWARD, TF_GRAVITY_BACKWARD))) {
                    state_->commit_end = caret;
                    state_->commit_seq = reply.seq;
                    caret.Reset();
                } else {
                    state_->BreakContinuity();
                }
            }
        }
        return hr;
    }

    Kind kind_;
    bool defer_preedit_ = false;
    std::shared_ptr<CompositionState> state_;
    ComPtr<ITfCompositionSink> sink_;
    TfGuidAtom atoms_[kAttributeCount];
    TipPopup& candidate_;
    RetiredStates* retired_;
    HWND keys_;
};

// -- the one-line notice (DESIGN「小さな表示」) ------------------------------------------------------

static constexpr const wchar_t kStoppedNotice[] =
    L"日本語変換が止まっています。タスクバーの「!」を右クリックしてください";

class ReadSession;

// One AdviseSink registration on a TSF source: holds the source and cookie; Remove unadvises once.
class SinkRegistration {
public:
    ~SinkRegistration() { Remove(); }
    bool Add(IUnknown* target, REFIID sink_iid, IUnknown* sink) {
        Remove();
        if (!target) return false;
        ComPtr<ITfSource> source;
        if (FAILED(target->QueryInterface(IID_ITfSource, &source))) return false;
        DWORD cookie = TF_INVALID_COOKIE;
        if (FAILED(source->AdviseSink(sink_iid, sink, &cookie))) return false;
        source_.Swap(source);
        cookie_ = cookie;
        return true;
    }
    void Remove() {
        if (cookie_ != TF_INVALID_COOKIE && source_) source_->UnadviseSink(cookie_);
        source_.Reset();
        cookie_ = TF_INVALID_COOKIE;
    }
    bool Active() const { return cookie_ != TF_INVALID_COOKIE && source_; }

private:
    ComPtr<ITfSource> source_;
    DWORD cookie_ = TF_INVALID_COOKIE;
};

class Tip final : public ComObject<Tip, ITfTextInputProcessorEx, ITfKeyEventSink, ITfThreadMgrEventSink,
                                   ITfCompositionSink, ITfDisplayAttributeProvider, ITfLangBarItemButton,
                                   ITfSource, ITfTextLayoutSink, ITfTextEditSink, ITfCompartmentEventSink> {
    enum class Action { Pass, Send, ObserveAlt, Global, Buffer };
    enum class SendResult { Sent, Unavailable, FocusMoved };
    enum class ReplayResult { Sent, Retry, FocusMoved, Foreground, Failed };
    struct Decision {
        Action action = Action::Pass;
        tip_logic::GlobalCommand command = tip_logic::GlobalCommand::None;
        bool Eats() const { return action == Action::Send || action == Action::Global || action == Action::Buffer; }
    };
    struct Stroke {
        UINT raw;
        LPARAM flags;
        LONG message_time;
        ULONGLONG time;
        tip_logic::Chord chord;
        bool down;
        bool windows_only = false;
        bool preserved = false;
        bool caps_lock = false;
    };
    struct TestedKey { Stroke key; Decision decision; uint64_t generation; };
    // A request sent to the engine whose reply is awaited (KEYBIND §7.6): a key, or a timeout.
    struct SentKey {
        long long seq;
        std::optional<Stroke> key;  // none for a timeout
        bool held = false;  // a down this TIP ate: it goes to the application if the engine passes it
        bool again = false;
        long long replay_after = 0;
        std::optional<tip_logic::GlobalCommand> run_after;
        std::string word, reading;
    };
    struct Registration { GUID guid; TF_PRESERVEDKEY key; unsigned code; };
    static constexpr LPARAM kReplayMarker = 0x59555247; // YURG, in KEYBDINPUT.dwExtraInfo

public:
    Tip() {
        std::fill_n(atoms_, kAttributeCount, TF_INVALID_GUIDATOM);
        InterlockedIncrement(&g_locks);
    }
    ~Tip() { InterlockedDecrement(&g_locks); }
    void* InterfaceFor(REFIID riid) {
        if (riid == IID_IUnknown || riid == IID_ITfTextInputProcessor ||
            riid == IID_ITfTextInputProcessorEx)
            return static_cast<ITfTextInputProcessorEx*>(this);
        if (riid == IID_ITfKeyEventSink) return static_cast<ITfKeyEventSink*>(this);
        if (riid == IID_ITfThreadMgrEventSink) return static_cast<ITfThreadMgrEventSink*>(this);
        if (riid == IID_ITfCompositionSink) return static_cast<ITfCompositionSink*>(this);
        if (riid == IID_ITfDisplayAttributeProvider)
            return static_cast<ITfDisplayAttributeProvider*>(this);
        if (riid == IID_ITfLangBarItem || riid == IID_ITfLangBarItemButton)
            return static_cast<ITfLangBarItemButton*>(this);
        if (riid == IID_ITfSource) return static_cast<ITfSource*>(this);
        if (riid == IID_ITfTextLayoutSink) return static_cast<ITfTextLayoutSink*>(this);
        if (riid == IID_ITfTextEditSink) return static_cast<ITfTextEditSink*>(this);
        if (riid == IID_ITfCompartmentEventSink) return static_cast<ITfCompartmentEventSink*>(this);
        return nullptr;
    }

    // -- activation -----------------------------------------------------------------
    HRESULT STDMETHODCALLTYPE Activate(ITfThreadMgr* ptim, TfClientId tid) override {
        return ActivateEx(ptim, tid, 0);
    }
    HRESULT STDMETHODCALLTYPE ActivateEx(ITfThreadMgr* ptim, TfClientId tid, DWORD) override {
        foreground_ = true;
        tm_ = ptim;
        client_ = tid;
        settings_.Load();
        keymap_ = tip_logic::DefaultKeyTable();
        g_log = settings_.log;
        tm_sink_.Add(tm_.Get(), IID_ITfThreadMgrEventSink,
                     static_cast<ITfThreadMgrEventSink*>(this));
        ComPtr<ITfKeystrokeMgr> km;
        if (SUCCEEDED(tm_->QueryInterface(IID_ITfKeystrokeMgr, &km))) {
            km->AdviseKeyEventSink(client_, this, TRUE);
        }
        ComPtr<ITfCategoryMgr> cat;
        if (SUCCEEDED(CoCreateInstance(CLSID_TF_CategoryMgr, nullptr, CLSCTX_INPROC_SERVER,
                                       IID_ITfCategoryMgr, &cat))) {
            for (int i = 0; i < kAttributeCount; ++i) cat->RegisterGUID(kAttributeGuids[i], &atoms_[i]);
        }
        EnsureWindow();
        // DESIGN「オンとオフ」: this window's own on/off comes back (off the first time).
        WatchOpenClose();
        SetOpen(!direct_);
        phase_ = direct_ ? tip_logic::Phase::Direct : tip_logic::Phase::Empty;
        PreserveKeys();
        ComPtr<ITfLangBarItemMgr> lbm;
        if (SUCCEEDED(tm_->QueryInterface(IID_ITfLangBarItemMgr, &lbm))) {
            if (SUCCEEDED(lbm->AddItem(this))) langbar_ = true;
        }
        link_state_ = Link::Connecting;  // activated again: the last activation's link is gone
        broker_state_.clear();
        link_.Start(hwnd_, kLinkMessage);
        connect_gate_ = {};  // the interval is between the keystrokes of one activation
        TryConnect();  // DESIGN「接続」: one of the four moments a connection is tried
        CheckScope();
        Log(L"ActivateEx client=%u", (unsigned)tid);
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE Deactivate() override {
        DropHeld(L"deactivate");
        tested_.reset();
        menu_generation_.reset();
        word_register_open_ = false;
        FinishLocal();
        link_.Stop();
        UnadviseLayout();
        text_edit_sink_.Remove();
        ++focus_generation_;
        KillTimer(hwnd_, kTimerNotice);
        candidate_.Destroy();
        notice_popup_.Destroy();
        if (hwnd_) DestroyWindow(hwnd_);
        hwnd_ = nullptr;
        scope_ctx_.Reset();
        UnwatchOpenClose();
        if (tm_) {
            if (langbar_) {
                ComPtr<ITfLangBarItemMgr> lbm;
                if (SUCCEEDED(tm_->QueryInterface(IID_ITfLangBarItemMgr, &lbm))) {
                    lbm->RemoveItem(this);
                }
                langbar_ = false;
            }
            ComPtr<ITfKeystrokeMgr> km;
            if (SUCCEEDED(tm_->QueryInterface(IID_ITfKeystrokeMgr, &km))) {
                UnpreserveKeys(km.Get());
                km->UnadviseKeyEventSink(client_);
            }
            tm_sink_.Remove();
            tm_.Reset();
        }
        client_ = TF_CLIENTID_NULL;
        return S_OK;
    }

    // -- focus ------------------------------------------------------------------------
    HRESULT STDMETHODCALLTYPE OnSetFocus(ITfDocumentMgr* next, ITfDocumentMgr*) override {
        Budget budget(this);
        FocusNotice(next ? L"document" : L"none");
        return S_OK;
    }
    // The application or Windows opened or closed the keyboard (DESIGN「オンとオフ」). A switch
    // already on its way to the engine sets the open/close itself when its reply comes.
    HRESULT STDMETHODCALLTYPE OnChange(REFGUID guid) override {
        if (guid != GUID_COMPARTMENT_KEYBOARD_OPENCLOSE || setting_open_ || !tm_) return S_OK;
        Budget budget(this);
        const bool direct = KeyboardClosed(tm_.Get());
        if (direct != direct_ && !pending_mode_seq_) SwitchDirect(direct);
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE OnInitDocumentMgr(ITfDocumentMgr*) override { return S_OK; }
    HRESULT STDMETHODCALLTYPE OnUninitDocumentMgr(ITfDocumentMgr*) override { return S_OK; }
    HRESULT STDMETHODCALLTYPE OnPushContext(ITfContext* ctx) override {
        Budget budget(this);
        if (ctx == scope_ctx_.Get() || FocusChanged()) FocusNotice(L"push");
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE OnPopContext(ITfContext* ctx) override {
        Budget budget(this);
        if (ctx == scope_ctx_.Get() || FocusChanged()) FocusNotice(L"pop");
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE OnSetFocus(BOOL foreground) override {
        Budget budget(this);
        foreground_ = foreground != FALSE;
        FocusNotice(foreground ? L"foreground" : L"background");
        return S_OK;
    }

    // The application ended the composition (focus moved, etc.): its text is the app's now.
    HRESULT STDMETHODCALLTYPE OnCompositionTerminated(TfEditCookie, ITfComposition* c) override {
        if (state_ && !state_->ending && SameObject(state_->composition.Get(), c)) {
            Budget budget(this);
            Log(L"composition terminated by host");
            state_->composition.Reset();
            if (focus_timer_) FocusMoved();
            else {
                FinishLocal();
                SendRequest("reset");
            }
        }
        return S_OK;
    }

    // ITfTextLayoutSink (DESIGN「タイマー」): the candidate list follows the text.
    HRESULT STDMETHODCALLTYPE OnLayoutChange(ITfContext*, TfLayoutCode, ITfContextView*) override {
        RequestCandidatePosition();
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE OnEndEdit(ITfContext* ctx, TfEditCookie,
                                        ITfEditRecord* record) override {
        auto state = state_;
        if (!state || !state->commit_end || ctx != state->ctx.Get()) return S_OK;
        BOOL ours = FALSE;
        if (SUCCEEDED(ctx->InWriteSession(client_, &ours)) && ours) return S_OK;
        BOOL selection_changed = FALSE;
        if (FAILED(record->GetSelectionStatus(&selection_changed)) || selection_changed) {
            state->BreakContinuity();
            return S_OK;
        }
        ComPtr<IEnumTfRanges> changes;
        HRESULT hr = record->GetTextAndPropertyUpdates(TF_GTP_INCL_TEXT, nullptr, 0, &changes);
        if (SUCCEEDED(hr)) {
            ComPtr<ITfRange> changed;
            ULONG fetched = 0;
            hr = changes->Next(1, &changed, &fetched);
        }
        if (hr != S_FALSE) state->BreakContinuity();
        return S_OK;
    }

    // -- keys (DESIGN「打鍵の処理」) ----------------------------------------------------------------------
    HRESULT STDMETHODCALLTYPE OnTestKeyDown(ITfContext*, WPARAM w, LPARAM l, BOOL* e) override {
        if (!e) return E_INVALIDARG;
        auto key = ReadStroke(w, l);
        if (IsReplay(key)) { *e = FALSE; return S_OK; }
        bool tested = SameTest(key);
        auto decision = tested ? tested_->decision : Decide(key);
        if (!tested) {
            if (decision.action == Action::ObserveAlt) Buffer(key); // no pipe I/O in OnTestKeyDown
            tested_ = TestedKey{key, decision, focus_generation_};
            // IMM applications call OnKeyDown only for a key eaten here (keybind/windows.md §1.1).
            if (!decision.Eats() && Eligible() && ScopeAllowsInput()) Typed(key);
        }
        *e = decision.Eats() ? TRUE : FALSE;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE OnTestKeyUp(ITfContext*, WPARAM w, LPARAM l, BOOL* e) override {
        if (!e) return E_INVALIDARG;
        *e = FALSE;
        auto key = ReadStroke(w, l, false);
        if (GetMessageExtraInfo() != kReplayMarker && !SameEvent(tested_up_, key))
            QueueRelease(key);
        tested_up_ = key;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE OnKeyDown(ITfContext* ctx, WPARAM w, LPARAM l, BOOL* e) override {
        if (!e) return E_INVALIDARG;
        *e = FALSE;
        Budget budget(this);
        auto key = ReadStroke(w, l);
        if (IsReplay(key)) return S_OK;
        auto tested = SameTest(key) ? tested_ : std::nullopt;
        tested_.reset();
        if (tested) key = tested->key; // the modifier snapshot of this event
        if (AwaitFocus(FocusEvent::Key)) {
            *e = (tested ? tested->decision : Decide(key)).Eats();
            if (*e) Buffer(key);
            return S_OK;
        }
        const bool moved = FocusChanged();
        if (moved) FocusMoved();
        Decision decision = tested ? tested->decision : Decide(key);
        *e = decision.Eats() ? TRUE : FALSE;
        if (tested && decision.Eats() && (moved || tested->generation != focus_generation_)) {
            Buffer(key);
            AdoptHeld();
            return S_OK;
        }
        const bool eligible = ScopeAllowsInput() && !KeyboardDisabled(tm_.Get()) &&
                              (!KeyboardClosed(tm_.Get()) || (decision.action == Action::Global &&
                                                       tip_logic::WorksClosed(decision.command)));
        if (decision.Eats() && (decision.action == Action::Buffer || carry_.Active() ||
                               !buffered_.empty() || KeysWaiting() || !eligible)) {
            Buffer(key);
            return S_OK;
        }
        if (!eligible) return S_OK;
        Typed(key);
        switch (decision.action) {
            case Action::Buffer: break; // queued above, even if the field is unresolved
            case Action::Global:
                if (!RunGlobal(decision.command)) ReplayHeld(key);
                break;
            case Action::Send: SendOrReplay(key, ctx, true); break;
            case Action::ObserveAlt:
                if (tested && !buffered_.empty() && SameEvent(buffered_.front(), key) && !KeysWaiting()) {
                    buffered_.pop_front();
                    SendKey(key, false, ctx, true);
                } else if (!tested) {
                    if (KeysWaiting() || !buffered_.empty()) Buffer(key);
                    else SendKey(key, false, ctx, true);
                }
                break;
            case Action::Pass:
                down_sent_[key.raw].reset();
                break;
        }
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE OnKeyUp(ITfContext*, WPARAM w, LPARAM l, BOOL* e) override {
        if (!e) return E_INVALIDARG;
        *e = FALSE;
        auto key = ReadStroke(w, l, false);
        if (GetMessageExtraInfo() == kReplayMarker) return S_OK;
        if (tested_ && tested_->key.raw == key.raw) tested_.reset();
        if (!SameEvent(tested_up_, key)) QueueRelease(key);
        tested_up_.reset();
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE OnPreservedKey(ITfContext*, REFGUID guid, BOOL* e) override {
        if (!e) return E_INVALIDARG;
        *e = FALSE;
        if (!tm_ || HeldMods().win) return S_OK;
        Budget budget(this);
        for (const auto& key : preserved_) {
            if (key.guid != guid) continue;
            auto event = ReadStroke(key.key.uVKey, 0);
            event.preserved = true;
            const unsigned mods = key.code >> 8;
            event.chord = {key.code & 0xFF, {bool(mods & 1), bool(mods & 2), bool(mods & 4), false}};
            if (IsReplay(event)) return S_OK;
            if (!AwaitFocus(FocusEvent::Key) && FocusChanged()) FocusMoved();
            auto decision = Decide(event);
            if (decision.action == Action::Buffer) {
                Buffer(event);
                *e = TRUE;
            } else if (decision.action == Action::Global) {
                *e = RunGlobal(decision.command) ? TRUE : FALSE;
            }
            break;
        }
        return S_OK;
    }

    // -- display attributes ---------------------------------------------------------------
    HRESULT STDMETHODCALLTYPE EnumDisplayAttributeInfo(IEnumTfDisplayAttributeInfo** pp) override {
        if (!pp) return E_POINTER; *pp = new AttributeEnum(); return S_OK;
    }
    HRESULT STDMETHODCALLTYPE GetDisplayAttributeInfo(REFGUID guid, ITfDisplayAttributeInfo** pp) override {
        if (!pp) return E_POINTER;
        *pp = nullptr;
        for (int i = 0; i < kAttributeCount; ++i) if (guid == kAttributeGuids[i]) {
            *pp = new AttributeInfo(i); return S_OK;
        }
        return E_INVALIDARG;
    }

    // -- the taskbar item (DESIGN「状態」, DESIGN「メニュー」) ----------------------------------------------------
    HRESULT STDMETHODCALLTYPE GetInfo(TF_LANGBARITEMINFO* info) override {
        if (!info) return E_INVALIDARG;
        info->clsidService = CLSID_YuragiTip;
        info->guidItem = GUID_LBI_INPUTMODE;
        info->dwStyle = TF_LBI_STYLE_BTN_BUTTON | TF_LBI_STYLE_SHOWNINTRAY;
        info->ulSort = 0;
        wcsncpy_s(info->szDescription, ARRAYSIZE(info->szDescription),
                  L"ゆらぎ 入力モード", _TRUNCATE);
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE GetStatus(DWORD* status) override {
        if (!status) return E_INVALIDARG;
        *status = 0;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE Show(BOOL) override { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE GetTooltipString(BSTR* tip) override {
        if (!tip) return E_INVALIDARG;
        const wchar_t* text = L"";
        switch (CurrentMode()) {
            case Mode::Normal:
                text = direct_ ? L"ゆらぎ: 直接入力（クリックでかな入力）"
                               : L"ゆらぎ: かな入力（クリックで直接入力）";
                break;
            case Mode::Preparing: text = L"ゆらぎ: 変換の準備をしています"; break;
            case Mode::Stopped: text = L"ゆらぎ: 日本語変換が止まっています（右クリックで操作）"; break;
            case Mode::Excluded: text = L"ゆらぎ: このアプリでは日本語変換を使えません"; break;
        }
        *tip = SysAllocString(text);
        return *tip ? S_OK : E_OUTOFMEMORY;
    }
    // The menu's items (DESIGN「メニュー」); grayed: shown but not selectable.
    const wchar_t* MenuText(int item, bool* grayed) const {
        *grayed = false;
        switch (item) {
            case tip_logic::MENU_TOGGLE: return direct_ ? L"かな入力に切り替え" : L"直接入力に切り替え";
            case tip_logic::MENU_ADMIN: return L"設定を開く";
            case tip_logic::MENU_RETRY: return L"もう一度試す";
            case tip_logic::MENU_PREPARING:
                *grayed = true;
                return L"（変換の準備をしています）";
        }
        return L"";
    }
    HRESULT STDMETHODCALLTYPE OnClick(TfLBIClick click, POINT pt, const RECT*) override {
        if (click == TF_LBI_CLK_LEFT && tip_logic::Toggles(CurrentMode()) && Eligible()) {
            Budget budget(this);
            Toggle();
        }
        // The taskbar input indicator hands a right click over as OnClick and never
        // calls InitMenu, so the menu is shown here (owned by this thread's focus window).
        if (click == TF_LBI_CLK_RIGHT) ShowMenu(GetFocus(), pt, TPM_BOTTOMALIGN);
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE InitMenu(ITfMenu* menu) override {
        if (!menu) return E_INVALIDARG;
        for (int item : tip_logic::MenuFor(CurrentMode())) {
            bool grayed;
            const wchar_t* text = MenuText(item, &grayed);
            menu->AddMenuItem(item, grayed ? TF_LBMENUF_GRAYED : 0, nullptr, nullptr, text,
                              (ULONG)wcslen(text), nullptr);
        }
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE OnMenuSelect(UINT id) override {
        Budget budget(this);
        switch (id) {
            case tip_logic::MENU_TOGGLE:
                if (Eligible()) Toggle();
                break;
            case tip_logic::MENU_ADMIN:
                // DESIGN「メニュー」: the broker opens it (the TIP starts no Python).
                OpenAdmin(R"({"op":"open_admin"})");
                break;
            case tip_logic::MENU_RETRY:
                if (link_.Connected()) link_.Write(R"({"op":"retry"})", Remaining());
                else TryConnect(true);
                break;
        }
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE GetIcon(HICON* icon) override {
        if (!icon) return E_INVALIDARG;
        Mode mode = CurrentMode();
        *icon = MakeModeIcon(Utf8ToWide(tip_logic::Glyph(mode, direct_)).c_str(),
                             tip_logic::Faint(mode));  // the caller destroys it
        return *icon ? S_OK : E_FAIL;
    }
    HRESULT STDMETHODCALLTYPE GetText(BSTR* text) override {
        if (!text) return E_INVALIDARG;
        *text = SysAllocString(Utf8ToWide(tip_logic::Glyph(CurrentMode(), direct_)).c_str());
        return *text ? S_OK : E_OUTOFMEMORY;
    }
    // ITfSource: the language bar advises its item sink here.
    HRESULT STDMETHODCALLTYPE AdviseSink(REFIID riid, IUnknown* unk, DWORD* cookie) override {
        if (!unk || !cookie) return E_INVALIDARG;
        if (riid != IID_ITfLangBarItemSink) return CONNECT_E_CANNOTCONNECT;
        if (lb_sink_) return CONNECT_E_ADVISELIMIT;
        ComPtr<ITfLangBarItemSink> sink;
        if (FAILED(unk->QueryInterface(IID_ITfLangBarItemSink, &sink))) {
            lb_sink_.Reset();
            return E_NOINTERFACE;
        }
        lb_sink_.Swap(sink);
        *cookie = kLangBarCookie;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE UnadviseSink(DWORD cookie) override {
        if (cookie != kLangBarCookie || !lb_sink_) return CONNECT_E_NOCONNECTION;
        lb_sink_.Reset();
        return S_OK;
    }

    // Called by the scope and caret edit sessions.
    void ScopeChecked(ITfContext* ctx, uint64_t generation, tip_logic::Scope scope) {
        if (ctx != scope_ctx_.Get() || generation != focus_generation_) return;
        scope_ = scope;
        if (carry_.Active() || focus_timer_) PostMessageW(hwnd_, kKeysMessage, 0, 0);
    }
    void PlaceNotice(TfEditCookie ec, ITfContext* ctx, ITfRange* caret) {
        if (notice_) PlacePopup(ec, ctx, caret, notice_popup_);
    }
    std::shared_ptr<CompositionState> State() { return state_; }

private:
    friend class ReadSession;
    friend struct TipFocusTest;
    using Scope = tip_logic::Scope;
    static const UINT kLinkMessage = WM_APP + 1;
    static const UINT kMenuMessage = WM_APP + 3;
    static const UINT_PTR kTimerNotice = 3, kTimerReplay = 4, kTimerCarry = 5;
    static const DWORD kLangBarCookie = 0x6f79;

    // -- the TIP's window: link messages and its one-shot timers ---------------------------
    static LRESULT CALLBACK WindowProc(HWND h, UINT m, WPARAM w, LPARAM l) {
        auto* self = (Tip*)GetWindowLongPtrW(h, GWLP_USERDATA);
        if (self && m == kLinkMessage) {
            Budget budget(self);
            self->Drain(false, 0);
            return 0;
        }
        if (self && m == kKeysMessage) {
            Budget budget(self);
            self->PumpKeys();
            return 0;
        }
        if (self && m == kMenuMessage) {  // no budget around the menu's own message loop
            ComPtr<Tip> keep(self);
            keep->ShowKeyboardMenu();
            return 0;
        }
        if (self && m == WM_TIMER) {
            KillTimer(h, w);  // every timer here rings once
            Budget budget(self);
            self->OnTimer((UINT_PTR)w);
            return 0;
        }
        return DefWindowProcW(h, m, w, l);
    }

    void EnsureWindow() {
        if (hwnd_) return;
        WNDCLASSW wc{};
        wc.lpfnWndProc = WindowProc;
        wc.hInstance = g_hinst;
        wc.lpszClassName = L"YuragiTip";
        RegisterClassW(&wc);
        hwnd_ = CreateWindowExW(0, wc.lpszClassName, L"", 0, 0, 0, 0, 0, HWND_MESSAGE, nullptr,
                                g_hinst, nullptr);
        SetWindowLongPtrW(hwnd_, GWLP_USERDATA, (LONG_PTR)this);
    }

    void OnTimer(UINT_PTR id) {
        if (id && id == focus_timer_) {
            AwaitFocus(FocusEvent::Timer);
        } else if (id != 0 && id == reply_timer_) {
            reply_timer_ = 0;
            if (AwaitFocus()) {
                timeout_due_ = timer_pending_;
                return;
            }
            if (FocusChanged()) {
                if (!word_register_open_) FocusMoved();
                return;
            }
            if (direct_) return;
            std::string at = "\"t\":" + std::to_string(NowMs());
            if (timer_pending_) {
                // After the keys before it, so that it does not overtake them.
                if (KeysWaiting() || !buffered_.empty()) timeout_due_ = true;
                else SendTimeout();
            } else if (!in_flight_.Waiting() && buffered_.empty() && !KeysWaiting())
                SendRequest("suggest", at, false);
        } else if (id == kTimerNotice) {
            HideNotice();
        } else if (id == kTimerReplay) {
            if (retry_replay_) {
                auto key = *retry_replay_;
                retry_replay_.reset();
                if (!ReplayHeld(key)) return;
            } else replay_.reset();
            PumpKeys();
        } else if (id == kTimerCarry) {
            PumpKeys();
        }
    }

    void ArmTimer(UINT_PTR id, ULONGLONG at) {
        ULONGLONG now = NowMs();
        SetTimer(hwnd_, id, at > now ? (UINT)(std::min<ULONGLONG>)(at - now, 0x7fffffff) : 0, nullptr);
    }

    void CancelReplyTimer() {
        if (hwnd_ && reply_timer_) KillTimer(hwnd_, reply_timer_);
        reply_timer_ = 0;
    }

    void ArmReplyTimer(ULONGLONG at) {
        // A queued WM_TIMER survives KillTimer. Give each deadline its own ID.
        reply_timer_ = ++next_reply_timer_;
        ArmTimer(reply_timer_, at);
    }

    // -- the time budget ---------------------------------------------------------------------
    // Pipe writes and reply waits use the same deadline, set from KEY_BUDGET_MS.
    // Nested callbacks use the outer callback's deadline.
    class Budget {
    public:
        explicit Budget(Tip* tip) : tip_(tip), outer_(!tip->deadline_) {
            if (outer_) tip_->deadline_ = NowMs() + tip_logic::KEY_BUDGET_MS;
        }
        ~Budget() {
            if (outer_) tip_->deadline_.reset();
        }
        Budget(const Budget&) = delete;
        Budget& operator=(const Budget&) = delete;

    private:
        Tip* tip_;
        bool outer_;
    };
    DWORD Remaining() const {
        if (!deadline_) return tip_logic::KEY_BUDGET_MS;
        const ULONGLONG now = NowMs();
        return now < *deadline_ ? (DWORD)(*deadline_ - now) : 0;
    }

    // -- connection -------------------------------------------------------------------------
    void TryConnect(bool user = false) {
        if (!link_.Idle()) return;
        if (!user && !connect_gate_.Allow(NowMs())) return;
        if (user) connect_gate_.Allow(NowMs());
        link_.RequestConnect();
    }

    Mode CurrentMode() const { return tip_logic::ModeFor(link_state_, broker_state_); }

    // A kana keystroke (DESIGN「接続」): tries the connection, and when stopped, says so once
    // per focus (DESIGN「小さな表示」).
    void Typed(const Stroke& key) {
        if (direct_ || !tip_logic::Typing(key.chord, keymap_)) return;
        TryConnect();
        if (CurrentMode() == Mode::Stopped && !stopped_told_) {
            stopped_told_ = true;
            ShowNotice();
        }
    }

    // The settings window, also when there is no connection yet: the request waits for the
    // connection the user's action starts, and goes when it is made (DESIGN「接続」).
    void SendAdminRequest(std::string request, bool register_window) {
        if (link_.Connected()) {
            link_.AllowForeground();
            if (link_.Write(request, Remaining()) && register_window) BeginWordRegister();
            return;
        }
        admin_request_ = std::move(request);
        admin_register_ = register_window;
        TryConnect(true);
    }
    void OpenAdmin(const char* request) { SendAdminRequest(request, false); }
    void OpenWordRegister(std::string request) { SendAdminRequest(std::move(request), true); }
    void BeginWordRegister() {
        word_register_open_ = true;
        CancelFocusCheck();
        if (state_) state_->suspended = false;
    }

    // The registration window closed (or could not open): the field's composition can end as usual.
    void WordRegisterClosed() {
        if (!word_register_open_) return;
        word_register_open_ = false;
        if (!foreground_ || FocusChanged()) FocusNotice(L"word_register_closed");
    }

    // Apply link changes and replies in order, synchronously when TSF allows it.
    bool Drain(bool sync, long long wanted) {
        bool found = false;
        BrokerLink::Item item;
        Mode before = CurrentMode();
        // Keep replies in their original order until the destination is known.
        while (!AwaitFocus() && link_.Pop(item)) {
            switch (item.kind) {
                case BrokerLink::Item::Connected:
                    link_state_ = Link::Connected;
                    broker_state_.clear();
                    in_flight_.Clear();
                    if (!admin_request_.empty()) {
                        link_.AllowForeground();
                        if (link_.Write(admin_request_, Remaining()) && admin_register_)
                            BeginWordRegister();
                    }
                    admin_request_.clear();
                    admin_register_ = false;
                    break;
                case BrokerLink::Item::Connecting:
                    link_state_ = Link::Connecting;
                    break;
                case BrokerLink::Item::Unreachable:
                case BrokerLink::Item::NotAllowed:
                    link_state_ = item.kind == BrokerLink::Item::NotAllowed ? Link::NotAllowed : Link::Unreachable;
                    admin_request_.clear();
                    admin_register_ = false;
                    break;
                case BrokerLink::Item::Lost:
                    // DESIGN「見えている文字の確定」: the broker is gone; what is shown stays.
                    Log(L"broker connection lost");
                    link_state_ = Link::Connecting;
                    broker_state_.clear();
                    in_flight_.Clear();
                    word_register_open_ = false;
                    FinishLocal();
                    if (!admin_request_.empty()) TryConnect(true);  // asked for as the link went
                    break;
                case BrokerLink::Item::Line: {
                    Message m;
                    if (!tip_logic::ParseMessage(item.line, m)) break;
                    if (Handle(m, sync, wanted)) {
                        found = true;
                    }
                    break;
                }
            }
            if (found) break;
        }
        if (CurrentMode() != before) UpdateLangBar();
        return found;
    }

    // One message from the broker. Returns true when it is the reply `wanted`.
    bool Handle(const Message& m, bool sync, long long wanted) {
        // The hello reply, a state event, or {"seq","state"}: a request the
        // engine did not get (it is starting, or down).
        bool was_ready = broker_state_ == "ready";
        if (m.keymap && m.keymap->rev != keymap_.rev) {
            keymap_ = *m.keymap;
            PreserveKeys();
        }
        if (m.hello || m.event == "state" || (m.has_seq && !m.engine)) broker_state_ = m.state;
        // DESIGN「使えない間の打鍵」: a ready engine has opened a new session, in kana input.
        if (!was_ready && broker_state_ == "ready") {
            if (input_mode_ != "hiragana")
                pending_mode_seq_ = SendRequest("set_mode", "\"mode\":" + tip_json::Quote(input_mode_));
            if (direct_) pending_mode_seq_ = SendRequest("set_direct", "\"direct\":true");
        }
        if (!m.has_seq) {
            // DESIGN「LM の結果」: the conversion that waited for the LM can be asked for. Asked at
            // once, even with keys waiting: "resolve" is neither a key nor a deadline, so it
            // overtakes nothing, and the keys that wait behind the conversion are decided by it.
            if (m.event == "lm_done") SendRequest("resolve", "\"t\":" + std::to_string(NowMs()));
            if (m.event == "word_register_closed") WordRegisterClosed();
            if (tip_logic::CommitsVisibleText(m)) FinishLocal();
            return false;
        }
        if (!in_flight_.Answer(m.seq) || m.seq <= stale_upto_) {
            if (state_ && !m.commit.empty()) state_->BreakContinuity();
            return false;
        }
        if (m.engine && FocusChanged()) {
            if (!word_register_open_) FocusMoved();
            return false;
        }
        if (!m.engine) {
            if (sent_key_ && sent_key_->seq == m.seq) {
                if (sent_key_->held) {
                    auto key = *sent_key_->key;
                    key.windows_only = true; // the broker explicitly did not process it
                    buffered_.push_front(key);
                }
                sent_key_.reset();
            }
            if (tip_logic::CommitsVisibleText(m)) FinishLocal();
            if (!buffered_.empty()) PostMessageW(hwnd_, kKeysMessage, 0, 0);
            return m.seq == wanted;
        }
        if (m.suggestion_only) {
            if (state_ && m.seq == in_flight_.Last()) {
                NoteCandidates(m);
                state_->show_candidates = m.ShowsCandidates();
                RequestCandidatePosition();
                if (m.suggest_at) ArmReplyTimer(*m.suggest_at);
            }
            return m.seq == wanted;
        }
        if (tip_logic::CommitsVisibleText(m)) FinishLocal(false);
        if (m.error) {
            sent_key_.reset();
            pending_mode_seq_ = mode_edit_seq_ = 0;
            NoteReply(m);  // the engine started a clean session; the text stays (DESIGN「見えている文字の確定」)
            PostMessageW(hwnd_, kKeysMessage, 0, 0);
            return m.seq == wanted;
        }
        Log(L"reply client=%p seq=%lld t=%llu pending=%d",
            static_cast<void*>(this), m.seq, NowMs(), m.pending);
        if (settings_.log_text)  // the typed text only on request (tip.json "log_text")
            Log(L"reply text seq=%lld comp=%ls commit=%ls", m.seq,
                Utf8ToWide(m.composition).c_str(), Utf8ToWide(m.commit).c_str());
        if (!m.eat_pending) KeyResult(m.seq, m.eat.value_or(true), m.global, m.seq, m.again, m.word, m.reading);
        for (const auto& key : m.resolved_keys)
            KeyResult(key.seq, key.eat, key.global, m.seq, false, key.word, key.reading);
        if (pending_mode_seq_ && m.seq >= pending_mode_seq_ && !m.pending) {
            pending_mode_seq_ = 0;
            mode_edit_seq_ = m.seq;
        }
        NoteReply(m);
        ApplyReply(m, sync);
        return m.seq == wanted;
    }

    // -- sending ---------------------------------------------------------------------------
    // A numbered request whose reply is applied when it comes (timer polls,
    // resets). Only while keys go to the broker at all.
    long long SendRequest(const std::string& op, const std::string& extra = "", bool blocking = true) {
        if (!link_.Connected() || !tip_logic::SendsKeys(CurrentMode())) return 0;
        long long seq = in_flight_.Next(blocking);
        if (!link_.Write(tip_logic::OpRequest(seq, op, extra), blocking ? Remaining() : 0)) {
            in_flight_.Cancel(seq);
            return 0;
        }
        return seq;
    }

    // held: a down this TIP ate (Action::Send). Every key sent is awaited (sent_key_).
    SendResult SendKey(const Stroke& key, bool held, ITfContext* ctx, bool sync) {
        if (!link_.Connected() || !tip_logic::SendsKeys(CurrentMode())) return SendResult::Unavailable;
        std::optional<tip_logic::KeyContext> context;
        bool awaiting = in_flight_.Waiting() || pending_ || (state_ && !state_->pending.empty());
        if (settings_.document_context && key.down && tip_logic::Typing(key.chord, keymap_)
                && ((!composing_ && fsm_idle_) || awaiting)) {
            context.emplace();
            context->disconnected = !awaiting && state_ && state_->disconnected;
            if (CanReadContext(ctx)) {
                uint64_t generation = focus_generation_;
                *context = ReadContext(ctx);
                if (generation != focus_generation_) return SendResult::FocusMoved;
                if (FocusChanged()) {
                    FocusMoved();
                    return SendResult::FocusMoved;
                }
            }
        }
        if (FocusChanged()) {
            FocusMoved();
            return SendResult::FocusMoved;
        }
        if (!ScopeAllowsInput()) return SendResult::Unavailable;
        long long seq = in_flight_.Next();
        auto request = tip_logic::KeyRequest(seq, key.down, key.chord.vk, key.time, key.chord.mods,
                                            context ? &*context : nullptr, key.caps_lock);
        if (!link_.Write(request, Remaining())) {
            in_flight_.Cancel(seq);
            return SendResult::Unavailable;
        }
        sent_key_ = SentKey{seq, key, held};
        if (key.down && held) down_sent_[key.raw] = key.chord;
        if (sync) {
            while (in_flight_.Waiting(seq) && !Drain(true, seq) && !focus_timer_) {
                const DWORD left = Remaining();
                if (!left || !in_flight_.Waiting(seq)) break;
                WaitForSingleObject(link_.Arrived(), left);
            }
        }
        return SendResult::Sent;
    }

    void SendKeyUp(Stroke key) {
        auto& sent = down_sent_[key.raw];
        if (!sent) return;
        key.chord = *sent;
        sent.reset();
        SendKey(key, false, nullptr, false);
    }

    void SendTimeout() {
        timeout_due_ = false;
        if (long long seq = SendRequest("timeout", "\"t\":" + std::to_string(NowMs())))
            sent_key_ = SentKey{seq};
    }

    bool Toggle() { return RunGlobal(tip_logic::GlobalCommand::Toggle); }

    // -- replies --------------------------------------------------------------------------
    tip_logic::Local LocalState() const {
        return {phase_, timer_pending_ || pending_ || in_flight_.Waiting()};
    }

    void NoteReply(const Message& r) {
        bool mode_changed = direct_ != r.direct;
        direct_ = r.direct;
        if (!r.input_mode.empty()) input_mode_ = r.input_mode;
        phase_ = r.phase.value_or(r.direct ? tip_logic::Phase::Direct :
                 r.predicting ? tip_logic::Phase::Predicting :
                 r.converted ? tip_logic::Phase::Selecting :
                 r.n_tokens > 0 || !r.composition.empty() ? tip_logic::Phase::Composing :
                 tip_logic::Phase::Empty);
        if (mode_changed) {
            if (state_) state_->BreakContinuity();
            SetOpen(!direct_);
            UpdateLangBar();
        }
        pending_ = r.pending;
        fsm_idle_ = r.fsm_idle;
        composing_ = phase_ != tip_logic::Phase::Empty && phase_ != tip_logic::Phase::Direct;
        // While a conversion waits for the LM, the engine says when it is done (lm_done).
        timer_pending_ = r.has_timer && !r.direct && !r.pending;
        NoteCandidates(r);
        timeout_due_ = false;  // the reply arms its own deadline
        CancelReplyTimer();
        if (timer_pending_)
            ArmReplyTimer(r.timer);
        else if (!r.direct && r.suggest_at)
            ArmReplyTimer(*r.suggest_at);
    }

    void NoteCandidates(const Message& r) {
        if (r.ShowsCandidates()) {
            std::vector<TipPopup::Row> rows;
            rows.reserve(r.candidates.size());
            for (size_t i = 0; i < r.candidates.size(); ++i) {
                rows.push_back({Utf8ToWide(r.candidates[i]), i < r.candidate_notes.size()
                                ? Utf8ToWide(r.candidate_notes[i]) : std::wstring()});
            }
            std::wstring footer;
            if (r.suggesting) {
                footer = Utf8ToWide(r.suggestion_hint);
            } else if (r.page > 0 || r.has_next_page) {
                footer = std::to_wstring((long long)std::max(0, r.page) + 1) + L" ページ";
                if (r.has_next_page) footer += L"  ▾";
            }
            candidate_.SetRows(std::move(rows), r.cand_index, std::move(footer), !r.suggesting);
            Log(L"candidate reply client=%p seq=%lld", static_cast<void*>(this), r.seq);
        } else {
            HideCands();
        }
    }

    void ApplyReply(const Message& r, bool sync) {
        if (r.seq <= stale_upto_) {
            if (state_ && !r.commit.empty()) state_->BreakContinuity();
            return;
        }
        ComPtr<ITfContext> ctx = FocusContext();
        if (!ctx) {
            if (state_) state_->BreakContinuity();
            return;
        }
        if (!SameObject(ctx.Get(), scope_ctx_.Get()) ||
            (state_ && !SameObject(state_->ctx.Get(), ctx.Get()))) {
            if (word_register_open_) {
                if (state_) state_->BreakContinuity();
                return;
            }
            FocusMoved();
            return;
        }
        if (!state_)
            state_ = std::make_shared<CompositionState>(ctx.Get(), text_edit_sink_.Active());
        state_->show_candidates = r.ShowsCandidates();
        if (r.commit.empty() && r.composition.empty() && !state_->composition && state_->pending.empty()) {
            // Nothing to write and nothing on screen (the reply to a reset, a key in an empty
            // field): no edit session. The reply is applied as it is.
            state_->applied_seq = r.seq;
            PostMessageW(hwnd_, kKeysMessage, 0, 0);
            return;
        }
        if (!layout_ctx_) AdviseLayout(ctx.Get());
        state_->pending.push_back(r);
        RequestEdit(EditSession::Apply, state_, sync);
    }

    void RequestEdit(EditSession::Kind kind, std::shared_ptr<CompositionState> state, bool sync) {
        ComPtr<EditSession> es;
        es.Attach(new EditSession(kind, state, this, atoms_, candidate_, &retired_, hwnd_));
        HRESULT result = S_OK;
        DWORD flags = (kind == EditSession::Position ? TF_ES_READ : TF_ES_READWRITE) |
                      (sync ? TF_ES_SYNC : TF_ES_ASYNCDONTCARE);
        HRESULT hr = state->ctx->RequestEditSession(client_, es.Get(), flags, &result);
        if (sync && (hr == TF_E_SYNCHRONOUS || result == TF_E_SYNCHRONOUS))
            hr = state->ctx->RequestEditSession(client_, es.Get(),
                                                (flags & ~TF_ES_SYNC) | TF_ES_ASYNCDONTCARE, &result);
        // The application may refuse an edit (a read-only field): nothing more
        // is done about it; the connection is the broker's business, not the app's.
        if (FAILED(hr) || FAILED(result)) {
            if (kind == EditSession::Apply) {
                if (!state->pending.empty()) state->applied_seq = state->pending.back().seq;
                state->pending.clear();
                state->BreakContinuity();
                PostMessageW(hwnd_, kKeysMessage, 0, 0);
            } else if (kind == EditSession::Position) state->position_pending = false;
            Log(L"edit refused hr=%08lx result=%08lx", hr, result);
        }
    }

    void RequestCandidatePosition() {
        if (!state_ || !state_->active || !state_->show_candidates || state_->position_pending) return;
        state_->position_pending = true;
        RequestEdit(EditSession::Position, state_, false);
    }

    // DESIGN「見えている文字の確定」: the conversion ends with its text on screen; local state starts over.
    void FinishLocal(bool invalidate_replies = true) {
        CancelFocusCheck();
        // The FIFO and any Windows replay belong to the input, which can
        // continue even when the engine's session is reset.
        if (invalidate_replies) {
            stale_upto_ = in_flight_.Last();
            in_flight_.Clear();
            sent_key_.reset();
            timeout_due_ = false;
            tested_up_.reset();
            pending_mode_seq_ = mode_edit_seq_ = 0;
        }
        CancelReplyTimer();
        auto old = state_;
        state_.reset();
        if (old) {
            old->active = false;
            old->pending.clear();
            old->BreakContinuity();
        }
        UnadviseLayout();
        if (old) {
            ComPtr<ITfContext> owner = CompositionOwner(old->composition.Get());
            if (owner && !SameObject(owner.Get(), old->ctx.Get())) {
                old = old->Transfer(owner.Get(), false);
                old->active = false;
            }
            retired_.push_back(old);
            if (old->composition && client_ != TF_CLIENTID_NULL) RequestEdit(EditSession::Finalize, old, true);
        }
        retired_.erase(std::remove_if(retired_.begin(), retired_.end(),
            [](const std::shared_ptr<CompositionState>& o) { return !o->composition; }), retired_.end());
        composing_ = pending_ = timer_pending_ = false;
        fsm_idle_ = true;
        phase_ = direct_ ? tip_logic::Phase::Direct : tip_logic::Phase::Empty;
        for (auto& sent : down_sent_) sent.reset();
        HideCands();
        if (!buffered_.empty()) PostMessageW(hwnd_, kKeysMessage, 0, 0);
    }

    bool HasInput() const {
        return (state_ && (state_->composition || state_->writing)) || !fsm_idle_ || sent_key_;
    }

    // A cell editor can be created during StartComposition/SetText. Wait until
    // the host finishes its focus notifications before inspecting the range.
    void FocusNotice(const wchar_t* reason) {
        Log(L"focus %ls composition=%d writing=%d judging=%d", reason,
            state_ && state_->composition, state_ && state_->writing, !fsm_idle_);
        if (word_register_open_) {
            // The conversion stays; its candidate list is shown only in front.
            if (foreground_) RequestCandidatePosition();
            else candidate_.Hide();
            return;
        }
        if (focus_timer_) return;
        if (!hwnd_ || direct_ || replay_ || retry_replay_ || carry_.Active() || !HasInput()) {
            FocusMoved();
            return;
        }
        if (state_) state_->suspended = true;
        focus_phase_ = FocusPhase::Moving;
        focus_deadline_ = NowMs() + tip_logic::KEY_BUDGET_MS;
        focus_timer_ = ++next_reply_timer_;
        if (!SetTimer(hwnd_, focus_timer_, 0, nullptr)) FocusMoved();
    }

    void CancelFocusCheck() {
        if (!focus_timer_) return;
        KillTimer(hwnd_, focus_timer_);
        focus_timer_ = 0;
        PostMessageW(hwnd_, kLinkMessage, 0, 0);
    }

    enum class FocusEvent { Work, Key, Timer };
    enum class FocusPhase { Moving, Checking, AwaitingScope };

    // A key can arrive during the NULL gap. Only the focus timer can decide
    // that no document came back. Until then leave replies and keys queued.
    bool AwaitFocus(FocusEvent event = FocusEvent::Work) {
        if (!focus_timer_ && HasInput() && FocusChanged()) FocusNotice(L"observed");
        const auto id = focus_timer_;
        if (!id) return false;
        if (event == FocusEvent::Work && focus_phase_ == FocusPhase::Moving) return true;
        auto old = state_;
        if (focus_phase_ == FocusPhase::Checking || (old && old->writing)) {
            if (event == FocusEvent::Timer) ArmTimer(id, NowMs());
            return true;
        }
        const auto phase = focus_phase_;
        focus_phase_ = FocusPhase::Checking;
        ComPtr<ITfContext> top = FocusContext();
        if (!top && event != FocusEvent::Timer && NowMs() < focus_deadline_) {
            focus_phase_ = phase;
            return true;
        }

        // GetTop is taken from the focused document. Before a range exists
        // the original context is the only place we can continue a chord.
        const bool same = SameObject(top.Get(), scope_ctx_.Get());
        const bool live = old && old->composition;
        const bool owns = live ? SameObject(top.Get(), CompositionOwner(old->composition.Get()).Get()) : same;
        if (id != focus_timer_) return focus_timer_ != 0;
        if (!foreground_ || !owns) {
            FocusMoved();
            return false;
        }
        if (phase == FocusPhase::Moving || !same) {
            CheckScope();
            if (id != focus_timer_) return focus_timer_ != 0;
            if (!SameObject(top.Get(), scope_ctx_.Get())) {
                FocusMoved();
                return false;
            }
            if (!same) {
                state_ = old->Transfer(scope_ctx_.Get(), text_edit_sink_.Active());
                state_->suspended = true;
                AdviseLayout(scope_ctx_.Get());
            }
        }
        if (scope_ == Scope::Unknown && NowMs() < focus_deadline_) {
            focus_phase_ = FocusPhase::AwaitingScope;
            if (event == FocusEvent::Timer) ArmTimer(id, focus_deadline_);
            return true;
        }
        if (scope_ != Scope::Allowed || FocusChanged() || !Eligible()) {
            FocusMoved();
            return false;
        }
        Log(L"focus resumed transferred=%d composition=%d", !same, live);
        CancelFocusCheck();
        if (state_) {
            state_->suspended = false;
            if (!state_->pending.empty()) RequestEdit(EditSession::Apply, state_, false);
            else if (state_->show_candidates) RequestCandidatePosition();
        }
        PostMessageW(hwnd_, kKeysMessage, 0, 0);
        return focus_timer_ != 0;
    }

    // A new field: what was being converted is kept as typed, the engine
    // forgets it, and the field's kind is looked up once (DESIGN「パスワード欄」).
    void FocusMoved() {
        const bool was_carrying = carry_.Active();
        if (!carry_.OnFocusMoved(RootOwner(), buffered_.empty() && !retry_replay_, NowMs())) {
            DropHeld(L"focus");
        } else if (!was_carrying) {
            StartCarryTimer();
        }
        FinishLocal();
        SendRequest("reset");
        stopped_told_ = false;
        HideNotice();
        CheckScope();
    }

    ComPtr<ITfContext> FocusContext() {
        if (!tm_) return {};
        ComPtr<ITfDocumentMgr> dm;
        if (FAILED(tm_->GetFocus(&dm)) || !dm) return {};
        ComPtr<ITfContext> ctx;
        dm->GetTop(&ctx);
        return ctx;
    }
    bool FocusChanged() {
        ComPtr<ITfContext> ctx = FocusContext();
        return ctx.Get() != scope_ctx_.Get() && !SameObject(ctx.Get(), scope_ctx_.Get());
    }

    void CheckScope();
    tip_logic::KeyContext ReadContext(ITfContext* ctx);
    std::string ReadSelectedWord();
    bool CanReadContext(ITfContext* ctx) {
        return ctx && ctx == scope_ctx_.Get() && scope_ == Scope::Allowed && Eligible() && !direct_
            && !composing_ && fsm_idle_ && !pending_ && !timer_pending_ && !in_flight_.Waiting()
            && (!state_ || (!state_->composition && state_->pending.empty()))
            && std::none_of(retired_.begin(), retired_.end(), [ctx](const auto& old) {
                return old->ctx.Get() == ctx && old->composition;
            });
    }

    // -- keys and replay -------------------------------------------------------------------
    bool Eligible() { return tm_ && !KeyboardDisabled(tm_.Get()) && !KeyboardClosed(tm_.Get()); }
    bool ScopeAllowsInput() const { return tip_logic::AllowsInput(scope_, carry_.Active()); }
    // The window with the keyboard focus, when it is this thread's: keys typed now come here.
    // Not the foreground window: a UWP app's frame belongs to ApplicationFrameHost, while the
    // focus is in the app's own window (KEYBIND §7.6).
    static HWND FocusHere() {
        GUITHREADINFO gui{sizeof(gui)};
        if (!GetGUIThreadInfo(0, &gui)) return nullptr;
        HWND focus = gui.hwndFocus ? gui.hwndFocus : gui.hwndActive;
        return focus && GetWindowThreadProcessId(focus, nullptr) == GetCurrentThreadId() ? focus : nullptr;
    }
    static uintptr_t RootOwner() {
        HWND focus = FocusHere();
        return focus ? reinterpret_cast<uintptr_t>(GetAncestor(focus, GA_ROOTOWNER)) : 0;
    }
    size_t HeldCount() const {
        return (retry_replay_ ? 1 : 0) +
            std::count_if(buffered_.begin(), buffered_.end(), [](const Stroke& key) {
                return key.down && !tip_logic::AltVk(key.raw);
            });
    }
    void StartCarryTimer() {
        Log(L"carry start n=%zu", HeldCount());
        ArmTimer(kTimerCarry, carry_.Started() + tip_logic::KEY_BUDGET_MS);
    }
    void AdoptHeld() {
        const auto root = RootOwner();
        const bool continuing = carry_.Active() && carry_.SameRoot(root);
        carry_.Adopt(root, NowMs());
        if (!continuing) StartCarryTimer();
        PostMessageW(hwnd_, kKeysMessage, 0, 0);
    }
    void DropHeld(const wchar_t* reason, size_t extra = 0) {
        const size_t count = HeldCount() + extra;
        if (count) Log(L"held keys dropped n=%zu reason=%ls", count, reason);
        buffered_.clear();
        replay_.reset();
        retry_replay_.reset();
        carry_.Finished();
        KillTimer(hwnd_, kTimerReplay);
        KillTimer(hwnd_, kTimerCarry);
    }
    Stroke ReadStroke(WPARAM w, LPARAM l, bool down = true) {
        UINT vk = VkOf(w);
        Stroke key{vk, l, GetMessageTime(), NowMs(), tip_logic::NormalizeKey(vk, HeldMods()), down};
        key.caps_lock = (GetKeyState(VK_CAPITAL) & 1) != 0;
        return key;
    }
    bool SameTest(const Stroke& key) const {
        return tested_ && SameEvent(tested_->key, key);
    }
    static bool SameEvent(const std::optional<Stroke>& event, const Stroke& key) {
        constexpr LPARAM scan = 0x01FF0000;
        return event && key.raw == event->raw && (key.flags & scan) == (event->flags & scan) &&
               key.message_time == event->message_time;
    }
    bool KeysWaiting() const {
        return focus_timer_ || sent_key_ || pending_mode_seq_ || mode_edit_seq_ || replay_ || retry_replay_ ||
               menu_generation_;
    }
    tip_logic::GlobalCommand GlobalFor(unsigned code, bool closed = false) const {
        using tip_logic::GlobalCommand;
        auto command = keymap_.GlobalAt(closed ? tip_logic::Phase::Direct : phase_, code);
        if (closed && !tip_logic::WorksClosed(command)) return GlobalCommand::None;
        if (command == GlobalCommand::Settings || tip_logic::SentKeyOf(command)) return command;
        if (command == GlobalCommand::Words)
            return tip_logic::SendsKeys(CurrentMode()) ? command : GlobalCommand::None;
        return tip_logic::Toggles(CurrentMode()) ? command : GlobalCommand::None;
    }

    Decision Decide(const Stroke& key, bool buffer = true) {
        using namespace tip_logic;
        if (!tm_ || key.chord.mods.win || UntranslatedJisKey(key.raw, (uint32_t)key.flags)) return {};
        const bool closed = KeyboardClosed(tm_.Get());
        const bool can_hold = HoldDuringCarry(key.chord, key.raw, (uint32_t)key.flags,
                                              keymap_.global.count(key.chord.Code()) != 0);
        if (focus_timer_) return {can_hold ? Action::Buffer : Action::Pass};
        // The keys held go first, also once the keyboard is closed (KEYBIND §7.6).
        if (buffer && carry_.Active()) return {can_hold ? Action::Buffer : Action::Pass};
        if (buffer && (!buffered_.empty() || retry_replay_) && can_hold) return {Action::Buffer};
        auto reopen = closed ? GlobalFor(key.chord.Code(), true) : GlobalCommand::None;
        if (closed && reopen == GlobalCommand::None) {
            if (buffer && KeysWaiting() && can_hold) return {Action::Buffer};
            NotePass(L"keyboard-closed");
            return {};
        }
        if (const wchar_t* disabled = DisabledReason(tm_.Get())) {
            NotePass(disabled);
            return {};
        }
        if (!ScopeAllowsInput()) {
            NotePass(L"field-scope");
            return {};
        }
        if (closed)
            return buffer && KeysWaiting() ? Decision{Action::Buffer} : Decision{Action::Global, reopen};
        auto local = LocalState();
        bool ready = link_.Connected() && SendsKeys(CurrentMode());
        if (AltVk(key.raw)) {
            if (!direct_ && ready && (local.phase != Phase::Empty || local.unsettled))
                return {Action::ObserveAlt};
            return {};
        }
        if (ModifierVk(key.raw) || key.raw == VK_KANA) return {};
        if (buffer && KeysWaiting() && can_hold)
            return {Action::Buffer};
        if (!direct_ && WantKey(key.chord, local, keymap_) == Take::Send) {
            if (ready) return {Action::Send};
            NotePass(L"not-ready");
        }
        auto global = GlobalFor(key.chord.Code());
        if (global != GlobalCommand::None) return {Action::Global, global};
        return {};
    }

    // tip.json "log": why a key passed to the application untouched. One line when the reason
    // changes, so a field that never takes keys leaves a line, and a normal one leaves none.
    void NotePass(const wchar_t* reason) {
        if (!g_log || pass_reason_ == reason) return;
        pass_reason_ = reason;
        Log(L"keys pass reason=%ls scope=%d scope_hr=%08lx scope_result=%08lx link=%d mode=%d direct=%d",
            reason, (int)scope_, scope_hr_, scope_result_, (int)link_state_, (int)CurrentMode(),
            direct_ ? 1 : 0);
    }

    void Buffer(const Stroke& key) {
        buffered_.push_back(key);
        PostMessageW(hwnd_, kKeysMessage, 0, 0);
    }
    void QueueRelease(const Stroke& key) {
        auto stroke = std::find_if(buffered_.rbegin(), buffered_.rend(),
                                  [&](const Stroke& queued) { return queued.raw == key.raw; });
        // In the same queue as the downs, so that no event overtakes another (KEYBIND §7.6).
        if (stroke != buffered_.rend() && stroke->down) return Buffer(key);
        if (!down_sent_[key.raw]) return;
        // PumpKeys validates the destination before sending a queued release.
        if (focus_timer_ || (FocusChanged() ? HasInput() : Eligible() && ScopeAllowsInput()))
            Buffer(key);
    }
    void KeyResult(long long seq, bool eat, std::optional<tip_logic::GlobalCommand> global,
                   long long reply_seq, bool again, const std::string& word = "",
                   const std::string& reading = "") {
        if (!sent_key_ || sent_key_->seq != seq) return;
        if (!global && !again && (eat || !sent_key_->held)) {
            sent_key_.reset();
        } else {
            sent_key_->run_after = global;
            sent_key_->replay_after = reply_seq;
            sent_key_->again = again && sent_key_->held;
            sent_key_->word = word;
            sent_key_->reading = reading;
        }
    }
    void PumpKeys() {
        if (!tm_ || menu_generation_) return;
        if (word_register_open_ && (!foreground_ || FocusChanged())) return;
        if (AwaitFocus()) return;
        if (FocusChanged() || (carry_.Active() && !carry_.SameRoot(RootOwner()))) {
            FocusMoved();
            return;
        }
        carry_.Pumped();
        if (replay_ || retry_replay_ || pending_mode_seq_) return;
        if (mode_edit_seq_) {
            if (scope_ctx_ && (!state_ || state_->applied_seq < mode_edit_seq_)) return;
            mode_edit_seq_ = 0;
        }
        if (sent_key_) {
            const auto sent = *sent_key_;
            if (!sent.replay_after || !state_ || state_->applied_seq < sent.replay_after) return;
            sent_key_.reset();
            const bool ran = sent.run_after && RunGlobal(*sent.run_after, sent.word, sent.reading);
            if (sent.again) {
                // The engine left this down for after the command: decide it again, first.
                down_sent_[sent.key->raw].reset();
                buffered_.push_front(*sent.key);
            } else if (!ran && sent.held && !ReplayHeld(*sent.key)) {
                return;
            }
            if (replay_ || retry_replay_ || pending_mode_seq_ || menu_generation_) return;
        }
        if (state_ && !state_->pending.empty()) return;
        while (!buffered_.empty() && !KeysWaiting()) {
            auto started = CarryStarted();
            const auto now = NowMs();
            auto key = buffered_.front();
            const bool eligible = !KeyboardDisabled(tm_.Get()) &&
                (!KeyboardClosed(tm_.Get()) || (key.down &&
                 GlobalFor(key.chord.Code(), true) != tip_logic::GlobalCommand::None));
            const auto delivery =
                tip_logic::DeliverHeld({scope_ctx_.Get() != nullptr, eligible, scope_}, now, started);
            if (delivery == tip_logic::Deliver::Wait) {
                ArmTimer(kTimerCarry, *started + tip_logic::KEY_BUDGET_MS);
                return;
            }
            buffered_.pop_front();
            if (delivery == tip_logic::Deliver::Raw || key.windows_only) {
                if (key.down && !tip_logic::AltVk(key.raw)) {
                    if (key.preserved && scope_ == Scope::Password) {
                        Log(L"held command suppressed reason=password n=1");
                        continue;
                    }
                    if (!ReplayHeld(key)) return;
                }
                continue;
            }
            if (!key.down) { SendKeyUp(key); continue; }
            if (tip_logic::AltVk(key.raw)) { SendKey(key, false, nullptr, false); continue; }
            auto decision = Decide(key, false);
            if (decision.action == Action::Global && RunGlobal(decision.command)) continue;
            if (decision.action == Action::Send) {
                if (!SendOrReplay(key, scope_ctx_.Get(), false)) return;
            } else if (!ReplayHeld(key)) return;
        }
        if (carry_.Active() && buffered_.empty() && !KeysWaiting()) {
            if (scope_ == Scope::Unavailable) scope_ = Scope::Unknown;
            carry_.Finished();
            KillTimer(hwnd_, kTimerCarry);
        }
        if (timeout_due_ && buffered_.empty() && !KeysWaiting() && !direct_) SendTimeout();
    }

    bool IsReplay(const Stroke& key) {
        const bool marked = GetMessageExtraInfo() == kReplayMarker;
        // Some TSF hosts do not expose GetMessageExtraInfo to the key sink.
        // In that case the one outstanding replay matches the key once.
        bool same = replay_ && (key.raw == replay_->raw || key.chord.vk == replay_->chord.vk)
                    && key.chord.mods.Bits() == replay_->chord.mods.Bits();
        if (same) {
            replay_.reset();
            KillTimer(hwnd_, kTimerReplay);
            carry_.ReplayPassed(RootOwner());
            tested_ = TestedKey{key, {}, focus_generation_};
            PostMessageW(hwnd_, kKeysMessage, 0, 0);
        }
        return marked || same;
    }

    std::optional<uint64_t> CarryStarted() const {
        return carry_.Active() ? std::optional{carry_.Started()} : std::nullopt;
    }
    static void LogCarryDelivery(const wchar_t* kind, std::optional<uint64_t> started) {
        if (started) Log(L"carry deliver kind=%ls waited=%llu", kind, NowMs() - *started);
    }

    bool SendOrReplay(const Stroke& key, ITfContext* ctx, bool sync) {
        auto started = CarryStarted();
        switch (SendKey(key, true, ctx, sync)) {
            case SendResult::Sent:
                LogCarryDelivery(L"engine", started);
                return true;
            case SendResult::FocusMoved:
                buffered_.push_front(key);
                AdoptHeld();
                return false;
            case SendResult::Unavailable: return ReplayHeld(key);
        }
        return false;
    }

    bool ReplayHeld(Stroke key) {
        // Windows has already changed the lock (JIS.md §3): a resent key would change it back.
        if (tip_logic::LockVk(key.raw)) return true;
        key.windows_only = true;
        auto started = CarryStarted();
        switch (Replay(key)) {
            case ReplayResult::Sent:
                LogCarryDelivery(L"raw", started);
                return true;
            case ReplayResult::Retry: return true;
            case ReplayResult::FocusMoved:
                buffered_.push_front(key);
                FocusMoved();
                return false;
            case ReplayResult::Foreground:
                DropHeld(L"foreground", 1);
                return false;
            case ReplayResult::Failed:
                Log(L"held key replay failed reason=sendinput n=1");
                return true;
        }
        return false;
    }

    ReplayResult Replay(const Stroke& key) {
        // SendInput reaches the focus: send only while it is in this thread.
        if (!FocusHere()) return ReplayResult::Foreground;
        if (FocusChanged() || (carry_.Active() && !carry_.SameRoot(RootOwner())))
            return ReplayResult::FocusMoved;
        if ((GetAsyncKeyState(VK_LWIN) | GetAsyncKeyState(VK_RWIN)) & 0x8000) {
            retry_replay_ = key;
            SetTimer(hwnd_, kTimerReplay, 25, nullptr);
            return ReplayResult::Retry;
        }
        replay_ = key;
        // SendInput uses the keyboard state at injection time; restore any
        // modifiers the user changed while this key was waiting for its reply.
        std::vector<INPUT> input;
        // With the scan code: applications that read it (Chromium's KeyboardEvent.code)
        // see the key that was pressed.
        auto add = [&](UINT vk, bool up, bool extended = false, UINT scan = 0) {
            INPUT event{};
            event.type = INPUT_KEYBOARD;
            event.ki.wVk = (WORD)vk;
            event.ki.wScan = (WORD)(scan ? scan : MapVirtualKeyW(vk, MAPVK_VK_TO_VSC));
            event.ki.dwFlags = (up ? KEYEVENTF_KEYUP : 0) | (extended ? KEYEVENTF_EXTENDEDKEY : 0);
            event.ki.dwExtraInfo = (ULONG_PTR)kReplayMarker;
            input.push_back(event);
        };
        const auto mods = key.chord.mods;
        const std::pair<UINT, bool> wanted[] = {{VK_LSHIFT, mods.shift}, {VK_LCONTROL, mods.ctrl},
                                               {VK_LMENU, mods.alt}};
        std::vector<std::pair<UINT, bool>> restore;
        for (auto [left, need] : wanted) {
            bool left_held = (GetAsyncKeyState(left) & 0x8000) != 0;
            bool right_held = (GetAsyncKeyState(left + 1) & 0x8000) != 0;
            if (need && !left_held && !right_held) {
                add(left, false);
                restore.emplace_back(left, true);
            } else if (!need) {
                if (left_held) {
                    add(left, true);
                    restore.emplace_back(left, false);
                }
                if (right_held) {
                    add(left + 1, true, left != VK_LSHIFT);
                    restore.emplace_back(left + 1, false);
                }
            }
        }
        const bool extended = (key.flags & (1L << 24)) != 0;
        const UINT scan = (UINT)((key.flags >> 16) & 0xFF);
        const bool released = !(GetAsyncKeyState(key.raw) & 0x8000);
        add(key.raw, false, extended, scan);
        if (released) add(key.raw, true, extended, scan);
        for (auto it = restore.rbegin(); it != restore.rend(); ++it)
            add(it->first, it->second, it->first == VK_RCONTROL || it->first == VK_RMENU);
        if (SendInput((UINT)input.size(), input.data(), sizeof(INPUT)) != input.size()) {
            replay_.reset();
            return ReplayResult::Failed;
        }
        SetTimer(hwnd_, kTimerReplay, tip_logic::KEY_BUDGET_MS, nullptr);
        return ReplayResult::Sent;
    }

    bool RunGlobal(tip_logic::GlobalCommand command, const std::string& word = {},
                   const std::string& reading = {}) {
        using tip_logic::GlobalCommand;
        if (auto sent = tip_logic::SentKeyOf(command)) {
            // The pressed key stays eaten. Replay lifts the held modifiers around the sent
            // key and marks it, so it reaches the application and not this TIP again.
            Log(L"send in place vk=0x%02X", sent->vk);
            Stroke key{sent->vk, sent->extended ? (LPARAM)(1L << 24) : 0, GetMessageTime(), NowMs(),
                       tip_logic::Chord{sent->vk, {}}, true};
            ReplayHeld(key);
            return true;
        }
        if (KeyboardClosed(tm_.Get())) {
            if (!tip_logic::OpensKeyboard(command) || !tip_logic::Toggles(CurrentMode()) ||
                KeyboardDisabled(tm_.Get()) || !ScopeAllowsInput() || !SetOpen(true))
                return false;
            // Windows was off even if our last reported mode was kana.
            if (command == GlobalCommand::Toggle || command == GlobalCommand::On)
                command = GlobalCommand::Hiragana;
        }
        if (command == GlobalCommand::Menu) {
            if (!PostMessageW(hwnd_, kMenuMessage, 0, 0))
                return false;
            menu_generation_ = focus_generation_;
            return true;
        }
        if (command == GlobalCommand::Settings) {
            OpenAdmin(R"({"op":"open_admin"})");
            return true;
        }
        if (command == GlobalCommand::Words) {
            const std::string selected = phase_ == tip_logic::Phase::Empty ? ReadSelectedWord() : word;
            OpenWordRegister("{\"op\":\"open_word_register\",\"word\":" + tip_json::Quote(selected) +
                             ",\"reading\":" + tip_json::Quote(phase_ == tip_logic::Phase::Empty ? "" : reading) +
                             "}");
            return true;
        }
        if (!tip_logic::Toggles(CurrentMode())) return false;
        const char* mode = command == GlobalCommand::Hiragana ? "hiragana" :
                           command == GlobalCommand::Katakana ? "katakana" :
                           command == GlobalCommand::FullAlnum ? "full_alnum" : nullptr;
        bool direct = command == GlobalCommand::Toggle ? !direct_ : command == GlobalCommand::Off;
        if (mode) {
            pending_mode_seq_ = SendRequest("set_mode", "\"mode\":" + tip_json::Quote(mode));
            if (!pending_mode_seq_) {
                input_mode_ = mode;
                DirectNow(false);
            }
        } else {
            SwitchDirect(direct);
        }
        return true;
    }

    // Direct input on or off. The engine hears of it first, so that what it commits lands before
    // the keys after it; its reply sets direct_ and the open/close (NoteReply).
    void SwitchDirect(bool direct) {
        pending_mode_seq_ = SendRequest("set_direct", direct ? "\"direct\":true,\"commit\":true" :
                                                              "\"direct\":false");
        if (!pending_mode_seq_) DirectNow(direct);
    }
    // Without the engine: here and now.
    void DirectNow(bool direct) {
        direct_ = direct;
        FinishLocal();
        SetOpen(!direct);
        UpdateLangBar();
    }

    // DESIGN「オンとオフ」: kana input is the keyboard open, direct input closed. Our own change
    // is not news to OnChange.
    bool SetOpen(bool open) {
        if (KeyboardOpen(tm_.Get()) == open) return true;
        setting_open_ = true;
        const bool done = SetKeyboardOpen(tm_.Get(), client_, open);
        setting_open_ = false;
        return done;
    }
    void WatchOpenClose() {
        ComPtr<ITfCompartmentMgr> cm;
        if (FAILED(tm_->QueryInterface(IID_ITfCompartmentMgr, &cm)) || !cm) return;
        if (SUCCEEDED(cm->GetCompartment(GUID_COMPARTMENT_KEYBOARD_OPENCLOSE, &openclose_)) && openclose_)
            openclose_sink_.Add(openclose_.Get(), IID_ITfCompartmentEventSink,
                                static_cast<ITfCompartmentEventSink*>(this));
    }
    void UnwatchOpenClose() {
        if (!openclose_) return;
        openclose_sink_.Remove();
        openclose_.Reset();
    }

    void PreserveKeys() {
        ComPtr<ITfKeystrokeMgr> km;
        if (FAILED(tm_->QueryInterface(IID_ITfKeystrokeMgr, &km))) return;
        UnpreserveKeys(km.Get());
        for (const auto& [code, command] : keymap_.global) {
            unsigned mods = code >> 8;
            UINT vk = code & 0xFF;
            const tip_logic::Chord chord{vk, {bool(mods & 1), bool(mods & 2), bool(mods & 4), false}};
            if (!tip_logic::AltOnly(chord) || preserved_.size() == 40) continue;
            GUID guid = GUID_YuragiToggle;
            guid.Data1 += (ULONG)preserved_.size();
            // A made key (漢字, カタカナ) is caught whatever modifier made it (windows.md §3.6).
            UINT flags = mods ? TF_MOD_ALT | ((mods & 1) ? TF_MOD_SHIFT : 0) : TF_MOD_IGNORE_ALL_MODIFIER;
            TF_PRESERVEDKEY preserved{vk, flags};
            if (SUCCEEDED(km->PreserveKey(client_, guid, &preserved, nullptr, 0)))
                preserved_.push_back({guid, preserved, code});
        }
    }
    void UnpreserveKeys(ITfKeystrokeMgr* km) {
        for (const auto& key : preserved_) km->UnpreserveKey(key.guid, &key.key);
        preserved_.clear();
    }

    // -- the candidate list and the notice --------------------------------------------------------
    void HideCands() { candidate_.Clear(); }
    void ShowNotice();
    void HideNotice() {
        notice_ = false;
        notice_popup_.Clear();
        if (hwnd_) KillTimer(hwnd_, kTimerNotice);
    }

    // -- layout sink ----------------------------------------------------------------------------
    void AdviseLayout(ITfContext* ctx) {
        UnadviseLayout();
        if (layout_sink_.Add(ctx, IID_ITfTextLayoutSink, static_cast<ITfTextLayoutSink*>(this)))
            layout_ctx_ = ctx;
    }
    void UnadviseLayout() {
        if (!layout_ctx_) return;
        layout_sink_.Remove();
        layout_ctx_.Reset();
    }

    void UpdateLangBar() {
        if (lb_sink_) lb_sink_->OnUpdate(TF_LBI_ICON | TF_LBI_TEXT | TF_LBI_TOOLTIP);
    }

    void ShowMenu(HWND owner, POINT pt, UINT vertical_align) {
        if (!owner || GetWindowThreadProcessId(owner, nullptr) != GetCurrentThreadId()) return;
        HMENU popup = CreatePopupMenu();
        if (!popup) return;
        for (int item : tip_logic::MenuFor(CurrentMode())) {
            bool grayed;
            const wchar_t* text = MenuText(item, &grayed);
            AppendMenuW(popup, MF_STRING | (grayed ? MF_GRAYED : 0), item, text);
        }
        UINT align = GetSystemMetrics(SM_MENUDROPALIGNMENT) ? TPM_RIGHTALIGN : TPM_LEFTALIGN;
        UINT id = (UINT)TrackPopupMenuEx(popup, align | vertical_align | TPM_RETURNCMD |
                                         TPM_NONOTIFY | TPM_RIGHTBUTTON, pt.x, pt.y, owner, nullptr);
        DestroyMenu(popup);
        if (id && tm_) OnMenuSelect(id);
    }
    void ShowKeyboardMenu() {
        if (!menu_generation_) return;
        // TrackPopupMenuEx runs a nested message loop. Start it outside the TSF
        // key callback, and wait until it closes before handling buffered keys.
        if (*menu_generation_ == focus_generation_ && RootOwner() && !FocusChanged() &&
            Eligible() && ScopeAllowsInput()) {
            HWND owner = GetFocus();
            POINT pt{};
            GUITHREADINFO gui{sizeof(gui)};
            if (GetGUIThreadInfo(GetCurrentThreadId(), &gui) && gui.hwndCaret == owner)
                pt = {gui.rcCaret.left, gui.rcCaret.bottom};
            if (owner && ClientToScreen(owner, &pt)) ShowMenu(owner, pt, TPM_TOPALIGN);
        }
        menu_generation_.reset();
        if (hwnd_) PostMessageW(hwnd_, kKeysMessage, 0, 0);
    }

    ComPtr<ITfThreadMgr> tm_;
    TfClientId client_ = TF_CLIENTID_NULL;
    TfGuidAtom atoms_[kAttributeCount];
    TipConfig settings_;
    std::shared_ptr<CompositionState> state_;
    RetiredStates retired_;
    BrokerLink link_;
    Link link_state_ = Link::Connecting;
    std::string broker_state_;
    tip_logic::InFlight in_flight_;
    long long stale_upto_ = 0;  // last sequence issued before local composition was retired
    UINT_PTR reply_timer_ = 0, next_reply_timer_ = kTimerCarry;
    UINT_PTR focus_timer_ = 0;
    ULONGLONG focus_deadline_ = 0;
    bool foreground_ = true;
    FocusPhase focus_phase_ = FocusPhase::Moving;
    tip_logic::ConnectGate connect_gate_;
    HWND hwnd_ = nullptr;
    TipPopup candidate_, notice_popup_{true};
    Scope scope_ = Scope::Unknown;
    HRESULT scope_hr_ = S_OK, scope_result_ = S_OK;  // the scope check's request (NotePass)
    const wchar_t* pass_reason_ = nullptr;  // the last reason NotePass wrote, for this focus
    ComPtr<ITfContext> scope_ctx_;
    uint64_t focus_generation_ = 0;
    ComPtr<ITfContext> layout_ctx_;
    bool notice_ = false;
    bool stopped_told_ = false;
    std::string admin_request_;  // waiting for the connection (OpenAdmin, OpenWordRegister)
    bool admin_register_ = false;  // that request opens the word registration window
    bool word_register_open_ = false;  // keep the field's composition until it closes
    bool direct_ = true;  // kept across Deactivate and ActivateEx: the on/off of this window
    std::string input_mode_ = "hiragana";
    bool composing_ = false, pending_ = false, timer_pending_ = false;
    bool fsm_idle_ = true;
    tip_logic::KeyTable keymap_ = tip_logic::DefaultKeyTable();
    tip_logic::Phase phase_ = tip_logic::Phase::Empty;
    std::optional<TestedKey> tested_;
    std::optional<Stroke> tested_up_, replay_, retry_replay_;
    std::array<std::optional<tip_logic::Chord>, 256> down_sent_{};
    // The one key sent to the engine whose answer is awaited: KeysWaiting() holds the next
    // key back until it is resolved.
    std::optional<SentKey> sent_key_;
    std::deque<Stroke> buffered_;
    bool timeout_due_ = false;  // the chord deadline came while keys waited: sent after them
    tip_logic::Carry carry_;
    std::vector<Registration> preserved_;
    long long pending_mode_seq_ = 0, mode_edit_seq_ = 0;
    std::optional<uint64_t> menu_generation_;
    std::optional<ULONGLONG> deadline_;  // of the call from Windows being handled (Budget)
    bool langbar_ = false;
    ComPtr<ITfLangBarItemSink> lb_sink_;
    ComPtr<ITfCompartment> openclose_;
    SinkRegistration tm_sink_, text_edit_sink_, layout_sink_, openclose_sink_;
    bool setting_open_ = false;
};

// Read-only sessions for the input scope, notices, and the input's left context.
class ReadSession final : public ComObject<ReadSession, ITfEditSession> {
public:
    enum Kind { Scope, Caret, Document, Selection };
    void* InterfaceFor(REFIID id) {
        if (id != IID_IUnknown && id != IID_ITfEditSession) return nullptr;
        return static_cast<ITfEditSession*>(this);
    }
    ReadSession(Kind kind, Tip* tip, ITfContext* ctx)
        : kind_(kind), tip_(tip), ctx_(ctx), generation_(tip->focus_generation_) {}
    HRESULT STDMETHODCALLTYPE DoEditSession(TfEditCookie ec) override {
        if (kind_ == Scope) {
            tip_->ScopeChecked(ctx_.Get(), generation_, SelectionScope(ctx_.Get(), ec));
            return S_OK;
        }
        if (kind_ == Document) {
            ReadDocument(ec);
            return S_OK;
        }
        if (kind_ == Selection) {
            ReadSelection(ec);
            return S_OK;
        }
        ComPtr<ITfRange> caret;
        auto state = tip_->State();
        if (state && state->composition && state->ctx.Get() == ctx_.Get()) {
            if (SUCCEEDED(state->composition->GetRange(&caret))) caret->Collapse(ec, TF_ANCHOR_END);
        } else {
            TF_SELECTION selection{};
            ULONG fetched = 0;
            if (SUCCEEDED(ctx_->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &selection, &fetched)) &&
                fetched)
                caret.Attach(selection.range);
        }
        if (caret) tip_->PlaceNotice(ec, ctx_.Get(), caret.Get());
        return S_OK;
    }

    tip_logic::KeyContext context;
    std::string word;  // Selection: the selected text as the word to register
    bool called_get_text = false;

private:
    static constexpr size_t kWordLimit = 256;

    void ReadSelection(TfEditCookie ec) {
        if (generation_ != tip_->focus_generation_ || tip_->FocusChanged()) return;
        TF_SELECTION selection{};
        ULONG fetched = 0;
        if (FAILED(ctx_->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &selection, &fetched)) || !fetched)
            return;
        ComPtr<ITfRange> range;
        range.Attach(selection.range);
        wchar_t buffer[kWordLimit + 1];
        ULONG count = 0;
        if (range->GetText(ec, 0, buffer, (ULONG)kWordLimit + 1, &count) != S_OK ||
            count > kWordLimit || std::wstring_view(buffer, count).find_first_of(L"\r\n") !=
                                      std::wstring_view::npos)
            return;
        char utf8[3 * kWordLimit];
        int size = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, buffer, (int)count, utf8,
                                       sizeof(utf8), nullptr, nullptr);
        if (size != 0) word.assign(utf8, size);
    }

    void ReadDocument(TfEditCookie ec) {
        if (generation_ != tip_->focus_generation_ || !tip_->CanReadContext(ctx_.Get()) ||
            tip_->FocusChanged()) return;

        TF_SELECTION selection{};
        ULONG fetched = 0;
        if (FAILED(ctx_->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &selection, &fetched)) ||
            !fetched) return;
        ComPtr<ITfRange> selected;
        selected.Attach(selection.range);
        ComPtr<ITfRange> left;
        if (FAILED(selected->Clone(&left))) return;
        if (FAILED(left->Collapse(ec, TF_ANCHOR_START)) ||
            FieldScope(ctx_.Get(), ec, left.Get()) != tip_logic::Scope::Allowed ||
            generation_ != tip_->focus_generation_ || !tip_->CanReadContext(ctx_.Get())) return;

        auto state = tip_->State();
        BOOL empty = FALSE;
        if (SUCCEEDED(selected->IsEmpty(ec, &empty))) {
            if (!empty) {
                if (state) state->BreakContinuity();
                context.disconnected = true;
            } else if (state && state->commit_end) {
                LONG order;
                if (SUCCEEDED(left->CompareStart(ec, state->commit_end.Get(), TF_ANCHOR_START, &order))) {
                    if (order == 0) context.after_commit_seq = state->commit_seq;
                    else state->BreakContinuity();
                }
            }
        }
        constexpr LONG limit = (LONG)tip_logic::CONTEXT_UNITS;
        LONG shifted;
        if (FAILED(left->ShiftStart(ec, -limit, &shifted, nullptr)) ||
            generation_ != tip_->focus_generation_ || tip_->FocusChanged()) return;
        wchar_t buffer[limit + 1];
        ULONG count = 0;
        called_get_text = true;
        // ShiftStart measured the length of this range in UTF-16 units.
        if (FAILED(left->GetText(ec, 0, buffer, limit, &count)) || count != (ULONG)-shifted)
            return;
        buffer[count] = L'\0';
        bool clipped = shifted == -limit;
        if (clipped && buffer[0] >= 0xdc00 && buffer[0] <= 0xdfff) {
            // A lone low surrogate at the very start is malformed text.
            ComPtr<ITfRange> start;
            if (FAILED(ctx_->GetStart(ec, &start))) return;
            LONG order;
            HRESULT hr = left->CompareStart(ec, start.Get(), TF_ANCHOR_START, &order);
            if (FAILED(hr)) return;
            clipped = order > 0;
        }
        auto tail = tip_logic::ContextTail(std::wstring_view(buffer, count), clipped);
        if (!tail) return;
        if (tail->empty()) {
            context.text = "";
            return;
        }
        char utf8[3 * limit];  // At most three UTF-8 bytes per UTF-16 unit.
        int size = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, tail->data(), (int)tail->size(),
                                       utf8, sizeof(utf8), nullptr, nullptr);
        if (size != 0) context.text.emplace(utf8, size);
    }

    Kind kind_;
    ComPtr<Tip> tip_;
    ComPtr<ITfContext> ctx_;
    uint64_t generation_;
};

// DESIGN「パスワード欄」: once per focus. Until the answer is known the field is "being looked
// at" and keys pass through.
void Tip::CheckScope() {
    ++focus_generation_;
    text_edit_sink_.Remove();
    scope_ctx_.Reset();
    scope_ctx_ = FocusContext();
    scope_ = Scope::Unknown;
    pass_reason_ = nullptr;
    scope_hr_ = scope_result_ = S_OK;
    if (!scope_ctx_ || client_ == TF_CLIENTID_NULL) return;
    if (settings_.document_context)
        text_edit_sink_.Add(scope_ctx_.Get(), IID_ITfTextEditSink,
                            static_cast<ITfTextEditSink*>(this));
    ComPtr<ReadSession> es;
    es.Attach(new ReadSession(ReadSession::Scope, this, scope_ctx_.Get()));
    HRESULT result = S_OK;
    HRESULT hr = scope_ctx_->RequestEditSession(client_, es.Get(), TF_ES_SYNC | TF_ES_READ, &result);
    if (hr == TF_E_SYNCHRONOUS || result == TF_E_SYNCHRONOUS)
        hr = scope_ctx_->RequestEditSession(client_, es.Get(), TF_ES_ASYNC | TF_ES_READ, &result);
    scope_hr_ = hr;
    scope_result_ = result;
}

tip_logic::KeyContext Tip::ReadContext(ITfContext* ctx) {
    ComPtr<ReadSession> es;
    es.Attach(new ReadSession(ReadSession::Document, this, ctx));
    ULONGLONG start = NowMs();
    HRESULT result = E_FAIL;
    HRESULT hr = ctx->RequestEditSession(client_, es.Get(), TF_ES_SYNC | TF_ES_READ, &result);
    tip_logic::KeyContext data;
    if (hr == S_OK && result == S_OK) data = std::move(es->context);
    if (state_ ? state_->disconnected : text_edit_sink_.Active())
        data.disconnected = true;
    Log(L"document context t=%llu elapsed=%llu get_text=%d acquired=%d hr=%08lx result=%08lx",
        start, NowMs() - start, es->called_get_text, data.text.has_value(), hr, result);
    return data;
}

std::string Tip::ReadSelectedWord() {
    if (!scope_ctx_ || client_ == TF_CLIENTID_NULL) return {};
    ComPtr<ReadSession> es;
    es.Attach(new ReadSession(ReadSession::Selection, this, scope_ctx_.Get()));
    HRESULT result = E_FAIL;
    HRESULT hr = scope_ctx_->RequestEditSession(client_, es.Get(), TF_ES_SYNC | TF_ES_READ, &result);
    return hr == S_OK && result == S_OK ? es->word : std::string();
}

void Tip::ShowNotice() {
    if (!hwnd_) return;
    notice_ = true;
    notice_popup_.SetRows({{kStoppedNotice, {}}});
    KillTimer(hwnd_, kTimerNotice);
    ArmTimer(kTimerNotice, NowMs() + tip_logic::NOTICE_SHOW_MS);
    // Placed under the caret by a read-only session.
    ComPtr<ITfContext> ctx = FocusContext();
    if (!ctx) return;
    ComPtr<ReadSession> es;
    es.Attach(new ReadSession(ReadSession::Caret, this, ctx.Get()));
    HRESULT result = S_OK;
    ctx->RequestEditSession(client_, es.Get(), TF_ES_ASYNCDONTCARE | TF_ES_READ, &result);
}

HRESULT CreateTip(REFIID riid, void** pp) {
    ComPtr<Tip> t;
    t.Attach(new Tip());
    return t->QueryInterface(riid, pp);
}
