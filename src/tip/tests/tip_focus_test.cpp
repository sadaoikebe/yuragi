// Exercise the actual TIP edit sessions against two in-memory TSF documents.
// No registration, input service activation, broker or application is needed.
#include "../yuragi_tip.cpp"
#include <cassert>
#include <functional>
#include <sstream>

namespace {
// The fixture owns these COM objects for the duration of each test.
#define OBJECT(Interface) \
    STDMETHODIMP QueryInterface(REFIID iid, void** out) override { \
        *out = iid == IID_IUnknown ? static_cast<Interface*>(this) : nullptr; \
        return *out ? S_OK : E_NOINTERFACE; \
    } \
    STDMETHODIMP_(ULONG) AddRef() override { return 1; } \
    STDMETHODIMP_(ULONG) Release() override { return 1; }
#define UNUSED_METHOD(name, ...) STDMETHODIMP name(__VA_ARGS__) override { return E_NOTIMPL; }

struct Thread : ITfThreadMgr {
    ITfDocumentMgr* focus = nullptr;
    OBJECT(ITfThreadMgr)
    STDMETHODIMP GetFocus(ITfDocumentMgr** out) override { *out = focus; return S_OK; }
    UNUSED_METHOD(Activate, TfClientId*)
    UNUSED_METHOD(Deactivate)
    UNUSED_METHOD(CreateDocumentMgr, ITfDocumentMgr**)
    UNUSED_METHOD(EnumDocumentMgrs, IEnumTfDocumentMgrs**)
    UNUSED_METHOD(SetFocus, ITfDocumentMgr*)
    UNUSED_METHOD(AssociateFocus, HWND, ITfDocumentMgr*, ITfDocumentMgr**)
    UNUSED_METHOD(IsThreadFocus, BOOL*)
    UNUSED_METHOD(GetFunctionProvider, REFCLSID, ITfFunctionProvider**)
    UNUSED_METHOD(EnumFunctionProviders, IEnumTfFunctionProviders**)
    UNUSED_METHOD(GetGlobalCompartment, ITfCompartmentMgr**)
};

struct View : ITfContextView {
    OBJECT(ITfContextView)
    STDMETHODIMP GetTextExt(TfEditCookie, ITfRange*, RECT* rect, BOOL*) override {
        *rect = {100, 100, 101, 120};
        return S_OK;
    }
    UNUSED_METHOD(GetRangeFromPoint, TfEditCookie, const POINT*, DWORD, ITfRange**)
    UNUSED_METHOD(GetScreenExt, RECT*)
    UNUSED_METHOD(GetWnd, HWND*)
};

struct Field : ITfDocumentMgr, ITfContext, ITfRange, ITfInsertAtSelection, ITfContextComposition,
               ITfReadOnlyProperty, ITfInputScope {
    explicit Field(TfEditCookie cookie) : cookie(cookie) {}
    TfEditCookie cookie;
    View view;
    std::wstring text;
    bool readable = true, password = false;
    bool deferRead = false, deferWrite = false;
    ITfEditSession* deferred = nullptr;
    std::function<ITfComposition*()> start;
    STDMETHODIMP QueryInterface(REFIID iid, void** out) override {
        *out = nullptr;
        if (iid == IID_IUnknown || iid == IID_ITfContext) *out = static_cast<ITfContext*>(this);
        if (iid == IID_ITfInsertAtSelection) *out = static_cast<ITfInsertAtSelection*>(this);
        if (iid == IID_ITfContextComposition) *out = static_cast<ITfContextComposition*>(this);
        if (iid == IID_ITfInputScope) *out = static_cast<ITfInputScope*>(this);
        return *out ? S_OK : E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return 1; }
    STDMETHODIMP_(ULONG) Release() override { return 1; }
    STDMETHODIMP InsertTextAtSelection(TfEditCookie, DWORD, const WCHAR*, LONG, ITfRange** out) override {
        *out = this;
        return S_OK;
    }
    STDMETHODIMP StartComposition(TfEditCookie, ITfRange*, ITfCompositionSink*, ITfComposition** out) override {
        *out = start();
        return S_OK;
    }
    UNUSED_METHOD(InsertEmbeddedAtSelection, TfEditCookie, DWORD, IDataObject*, ITfRange**)
    UNUSED_METHOD(EnumCompositions, IEnumITfCompositionView**)
    UNUSED_METHOD(FindComposition, TfEditCookie, ITfRange*, IEnumITfCompositionView**)
    UNUSED_METHOD(TakeOwnership, TfEditCookie, ITfCompositionView*, ITfCompositionSink*, ITfComposition**)
    STDMETHODIMP GetTop(ITfContext** out) override { *out = this; return S_OK; }
    STDMETHODIMP GetDocumentMgr(ITfDocumentMgr** out) override { *out = this; return S_OK; }
    STDMETHODIMP GetContext(ITfContext** out) override { *out = this; return S_OK; }
    STDMETHODIMP GetSelection(TfEditCookie, ULONG, ULONG, TF_SELECTION* sel, ULONG* n) override {
        sel->range = this;
        *n = 1;
        return S_OK;
    }
    STDMETHODIMP GetAppProperty(REFGUID id, ITfReadOnlyProperty** property) override {
        if (password && id == GUID_PROP_INPUTSCOPE) {
            *property = this;
            return S_OK;
        }
        return readable ? S_FALSE : E_FAIL;
    }
    STDMETHODIMP GetValue(TfEditCookie, ITfRange*, VARIANT* value) override {
        value->vt = VT_UNKNOWN;
        value->punkVal = static_cast<ITfInputScope*>(this);
        return S_OK;
    }
    STDMETHODIMP GetInputScopes(InputScope** scopes, UINT* count) override {
        *scopes = static_cast<InputScope*>(CoTaskMemAlloc(sizeof(InputScope)));
        if (!*scopes) return E_OUTOFMEMORY;
        **scopes = IS_PASSWORD;
        *count = 1;
        return S_OK;
    }
    UNUSED_METHOD(GetType, GUID*)
    UNUSED_METHOD(EnumRanges, TfEditCookie, IEnumTfRanges**, ITfRange*)
    UNUSED_METHOD(GetPhrase, BSTR**, UINT*)
    UNUSED_METHOD(GetRegularExpression, BSTR*)
    UNUSED_METHOD(GetSRGS, BSTR*)
    UNUSED_METHOD(GetXML, BSTR*)
    STDMETHODIMP RequestEditSession(TfClientId, ITfEditSession* edit, DWORD flags, HRESULT* result) override {
        const bool reading = (flags & TF_ES_READWRITE) == TF_ES_READ;
        if (reading ? deferRead : deferWrite) {
            if (flags & TF_ES_SYNC) return TF_E_SYNCHRONOUS;
            assert(!deferred);
            deferred = edit;
            deferred->AddRef();
            *result = TF_S_ASYNC;
            return S_OK;
        }
        *result = edit->DoEditSession(cookie);
        return S_OK;
    }
    void finishEdit() {
        assert(deferred);
        deferRead = deferWrite = false;
        deferred->DoEditSession(cookie);
        deferred->Release();
        deferred = nullptr;
    }
    STDMETHODIMP SetText(TfEditCookie ec, DWORD, const WCHAR* value, LONG length) override {
        assert(ec == cookie);
        text.assign(value, length);
        return S_OK;
    }
    STDMETHODIMP Clone(ITfRange** out) override { *out = this; return S_OK; }
    STDMETHODIMP Collapse(TfEditCookie, TfAnchor) override { return S_OK; }
    STDMETHODIMP SetSelection(TfEditCookie, ULONG, const TF_SELECTION*) override { return S_OK; }
    UNUSED_METHOD(CreateContext, TfClientId, DWORD, IUnknown*, ITfContext**, TfEditCookie*)
    UNUSED_METHOD(Push, ITfContext*)
    UNUSED_METHOD(Pop, DWORD)
    UNUSED_METHOD(GetBase, ITfContext**)
    UNUSED_METHOD(EnumContexts, IEnumTfContexts**)
    UNUSED_METHOD(InWriteSession, TfClientId, BOOL*)
    UNUSED_METHOD(GetStart, TfEditCookie, ITfRange**)
    UNUSED_METHOD(GetEnd, TfEditCookie, ITfRange**)
    STDMETHODIMP GetActiveView(ITfContextView** out) override { *out = &view; return S_OK; }
    UNUSED_METHOD(EnumViews, IEnumTfContextViews**)
    UNUSED_METHOD(GetStatus, TF_STATUS*)
    UNUSED_METHOD(GetProperty, REFGUID, ITfProperty**)
    UNUSED_METHOD(TrackProperties, const GUID**, ULONG, const GUID**, ULONG, ITfReadOnlyProperty**)
    UNUSED_METHOD(EnumProperties, IEnumTfProperties**)
    UNUSED_METHOD(CreateRangeBackup, TfEditCookie, ITfRange*, ITfRangeBackup**)
    UNUSED_METHOD(GetText, TfEditCookie, DWORD, WCHAR*, ULONG, ULONG*)
    UNUSED_METHOD(GetFormattedText, TfEditCookie, IDataObject**)
    UNUSED_METHOD(GetEmbedded, TfEditCookie, REFGUID, REFIID, IUnknown**)
    UNUSED_METHOD(InsertEmbedded, TfEditCookie, DWORD, IDataObject*)
    UNUSED_METHOD(ShiftStart, TfEditCookie, LONG, LONG*, const TF_HALTCOND*)
    UNUSED_METHOD(ShiftEnd, TfEditCookie, LONG, LONG*, const TF_HALTCOND*)
    UNUSED_METHOD(ShiftStartToRange, TfEditCookie, ITfRange*, TfAnchor)
    UNUSED_METHOD(ShiftEndToRange, TfEditCookie, ITfRange*, TfAnchor)
    UNUSED_METHOD(ShiftStartRegion, TfEditCookie, TfShiftDir, BOOL*)
    UNUSED_METHOD(ShiftEndRegion, TfEditCookie, TfShiftDir, BOOL*)
    UNUSED_METHOD(IsEmpty, TfEditCookie, BOOL*)
    UNUSED_METHOD(IsEqualStart, TfEditCookie, ITfRange*, TfAnchor, BOOL*)
    UNUSED_METHOD(IsEqualEnd, TfEditCookie, ITfRange*, TfAnchor, BOOL*)
    UNUSED_METHOD(CompareStart, TfEditCookie, ITfRange*, TfAnchor, LONG*)
    UNUSED_METHOD(CompareEnd, TfEditCookie, ITfRange*, TfAnchor, LONG*)
    UNUSED_METHOD(AdjustForInsert, TfEditCookie, ULONG, BOOL*)
    UNUSED_METHOD(GetGravity, TfGravity*, TfGravity*)
    UNUSED_METHOD(SetGravity, TfEditCookie, TfGravity, TfGravity)
};

struct Composition : ITfComposition {
    Field* owner = nullptr;
    bool ended = false;
    OBJECT(ITfComposition)
    STDMETHODIMP GetRange(ITfRange** out) override {
        *out = ended ? nullptr : owner;
        return *out ? S_OK : E_FAIL;
    }
    STDMETHODIMP EndComposition(TfEditCookie ec) override {
        assert(ec == owner->cookie && !ended);
        ended = true;
        return S_OK;
    }
    UNUSED_METHOD(ShiftStart, TfEditCookie, ITfRange*)
    UNUSED_METHOD(ShiftEnd, TfEditCookie, ITfRange*)
};
#undef UNUSED_METHOD
#undef OBJECT
} // namespace

struct TipFocusTest {
    Thread thread;
    Field sheet{1}, editor{2}, other{3};
    Composition composition, next;
    Tip tip;
    HANDLE requests = nullptr;
    TipFocusTest() {
        tip.EnsureWindow();
        assert(tip.hwnd_);
        tip.tm_ = &thread;
        tip.client_ = 1;
        tip.direct_ = false;
        thread.focus = &sheet;
        tip.CheckScope();
        tip.state_ = std::make_shared<CompositionState>(&sheet, false);
        tip.state_->composition = &composition;
        composition.owner = &sheet;
        sheet.text = L"と";
    }
    ~TipFocusTest() {
        if (requests) {
            tip.link_.Close();
            CloseHandle(tip.link_.write_done_);
            CloseHandle(requests);
        }
        tip.Deactivate();
    }

    // Read the wire protocol instead of inspecting the TIP's event queue.
    void captureRequests() {
        assert(CreatePipe(&requests, &tip.link_.pipe_, nullptr, 0));
        tip.link_.write_done_ = CreateEventW(nullptr, TRUE, FALSE, nullptr);
        assert(tip.link_.write_done_);
        tip.link_state_ = Link::Connected;
        tip.broker_state_ = "ready";
    }
    void checkRequest(const char* op, unsigned vk = 0, std::optional<ULONGLONG> time = {}) {
        DWORD size = 0;
        assert(PeekNamedPipe(requests, nullptr, 0, nullptr, &size, nullptr));
        assert(size && "missing engine request");
        std::string data(size, '\0');
        DWORD read = 0;
        assert(ReadFile(requests, data.data(), size, &read, nullptr) && read == size);
        std::istringstream lines(data);
        bool found = false;
        for (std::string line; std::getline(lines, line);) {
            tip_json::Value msg;
            assert(tip_json::Parser(line).Parse(msg));
            const auto& name = msg.Get("op").text;
            if (name != "reset" && name != "up" && name != "down") continue;
            assert(name == op);
            if (vk) {
                assert(!found);
                assert(msg.Get("vk").text == std::to_string(vk));
                if (time) assert(msg.Get("t").text == std::to_string(*time));
            }
            found = true;
        }
        assert(found);
    }

    void leave() {
        thread.focus = nullptr;
        tip.OnSetFocus(nullptr, &sheet);
    }
    void settle() {
        if (tip.focus_timer_) tip.OnTimer(tip.focus_timer_);
    }
    void handOff() {
        editor.text.swap(sheet.text);
        composition.owner = &editor;
        thread.focus = &editor;
        tip.OnSetFocus(&editor, nullptr);
    }
    void queueReading() {
        sheet.deferWrite = true;
        Message reading;
        reading.seq = 1;
        reading.composition = "とうきょう";
        tip.ApplyReply(reading, false);
    }
    void transfer() {
        queueReading();
        leave();
        assert(!composition.ended);
        handOff();
        // The sheet's callback runs while the new owner is still unverified.
        sheet.finishEdit();
        assert(editor.text == L"と" && sheet.text.empty());
        settle();
        assert(!composition.ended && sheet.text.empty() && editor.text == L"とうきょう");
        Message commit;
        commit.seq = 2;
        commit.commit = "東京";
        tip.ApplyReply(commit, true);
        assert(composition.ended && editor.text == L"東京" && sheet.text.empty());
    }
    void duringStart() {
        tip.state_->composition = nullptr;
        sheet.text.clear();
        sheet.start = [this]() {
            leave();
            composition.owner = &editor;
            thread.focus = &editor;
            tip.OnSetFocus(&editor, nullptr);
            return &composition;
        };
        Message first;
        first.seq = 1;
        first.composition = "と";
        tip.ApplyReply(first, true);
        settle();
        assert(!composition.ended && sheet.text.empty() && editor.text == L"と");
    }
    void releaseBeforeNotification(bool beforeKana) {
        captureRequests();
        if (beforeKana) {
            sheet.text.clear();
            tip.state_->composition = nullptr;
            tip.fsm_idle_ = false;
        }
        tip.down_sent_['J'] = tip_logic::Chord{'J', {}};
        tip.OnPushContext(&editor); // an unrelated document
        thread.focus = nullptr;
        auto release = tip.ReadStroke('J', 0, false);
        release.time = 12345;
        tip.QueueRelease(release);
        tip.PumpKeys();
        if (beforeKana) {
            thread.focus = &sheet;
            tip.OnSetFocus(&sheet, nullptr);
        } else handOff();
        settle();
        tip.PumpKeys();
        checkRequest("up", 'J', 12345);
    }
    void chordCannotFollowAnotherField() {
        captureRequests();
        sheet.text.clear();
        tip.state_->composition = nullptr;
        tip.fsm_idle_ = false;
        tip.down_sent_['J'] = tip_logic::Chord{'J', {}};
        leave();
        tip.QueueRelease(tip.ReadStroke('J', 0, false));
        thread.focus = &editor;
        tip.OnSetFocus(&editor, nullptr);
        settle();
        tip.PumpKeys();
        checkRequest("reset");
    }
    void keyDuringTransfer() {
        captureRequests();
        leave();
        BOOL eaten = FALSE;
        tip.OnTestKeyDown(&sheet, 'A', 0, &eaten);
        assert(eaten);
        tip.OnKeyDown(&sheet, 'A', 0, &eaten);
        assert(eaten && !composition.ended);
        handOff();
        settle();
        tip.PumpKeys();
        checkRequest("down", 'A');
    }
    void moveAgainBeforeSettling() {
        leave();
        handOff();
        thread.focus = &other;
        tip.OnSetFocus(&other, &editor);
        settle();
        assert(composition.ended && editor.text == L"と" && other.text.empty());
    }
    void blockedEditor(bool password) {
        queueReading();
        leave();
        editor.password = password;
        editor.readable = password; // otherwise the scope lookup itself fails
        handOff();
        settle();
        sheet.finishEdit();
        assert(composition.ended && editor.text == L"と" && sheet.text.empty());
    }
    void delayedScope(bool leaveAgain) {
        queueReading();
        leave();
        editor.deferRead = true;
        handOff();
        settle();
        sheet.finishEdit();
        assert(editor.text == L"と" && !composition.ended);
        if (leaveAgain) {
            thread.focus = &sheet;
            tip.OnSetFocus(&sheet, &editor);
        }
        editor.finishEdit();
        tip.PumpKeys();
        assert(sheet.text.empty());
        if (leaveAgain) assert(composition.ended && editor.text == L"と");
        else assert(!composition.ended && editor.text == L"とうきょう");
    }
    void noDestination() {
        leave();
        settle();
        assert(composition.ended && sheet.text == L"と");
    }
    void hostTerminationAllowsNewInput() {
        leave();
        tip.OnCompositionTerminated(1, &composition);
        thread.focus = &editor;
        tip.OnSetFocus(&editor, nullptr);
        next.owner = &editor;
        editor.start = [this]() { return &next; };
        Message reading;
        reading.seq = 1;
        reading.composition = "し";
        tip.ApplyReply(reading, true);
        // The host already ended the sheet composition. Don't end it twice.
        assert(!next.ended && editor.text == L"し" && !composition.ended);
    }

    void wordRegistrationKeepsTheInputAndHidesItsCandidates() {
        captureRequests();
        const auto seq = tip.SendRequest("resolve");
        Message reply;
        assert(tip_logic::ParseMessage("{\"seq\":" + std::to_string(seq) + R"(,"phase":"selecting",
            "composition":"戸","converted":true,"candidates":["戸","都"],"cand_index":0})", reply));
        tip.Handle(reply, true, seq);
        const auto shown = [this] { return IsWindowVisible(tip.candidate_.Window()) != FALSE; };
        assert(shown());

        tip.RunGlobal(tip_logic::GlobalCommand::Words, "戸");
        tip.OnSetFocus(FALSE);  // the registration window comes to the front
        settle();
        assert(!shown() && !composition.ended);

        tip.OnSetFocus(TRUE);
        settle();
        assert(shown() && !composition.ended && sheet.text == L"戸");
    }
};

int main() {
    TipFocusTest{}.transfer();
    TipFocusTest{}.duringStart();
    TipFocusTest{}.releaseBeforeNotification(false);
    TipFocusTest{}.releaseBeforeNotification(true);
    TipFocusTest{}.chordCannotFollowAnotherField();
    TipFocusTest{}.keyDuringTransfer();
    TipFocusTest{}.moveAgainBeforeSettling();
    TipFocusTest{}.blockedEditor(false);
    TipFocusTest{}.blockedEditor(true);
    TipFocusTest{}.delayedScope(false);
    TipFocusTest{}.delayedScope(true);
    TipFocusTest{}.noDestination();
    TipFocusTest{}.hostTerminationAllowsNewInput();
    TipFocusTest{}.wordRegistrationKeepsTheInputAndHidesItsCandidates();
    std::puts("tip_focus: ok");
}
