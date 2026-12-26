// Published display attributes for the TIP's preedit.
#include "attributes.h"

#include <oleauto.h>

#include <algorithm>

#include "tip_common.h"
#include "tip_logic.h"

// Published display attributes in tip_logic::InputAttribute order.
const GUID kAttributeGuids[] = {
    {0xa7c4e203, 0x0b3a, 0x4f11, {0x9e,0x61,0x0c,0x1a,0x0b,0x7e,0x0a,0x01}},
    {0xa7c4e204, 0x0b3a, 0x4f11, {0x9e,0x61,0x0c,0x1a,0x0b,0x7e,0x0a,0x01}},
    {0xa7c4e205, 0x0b3a, 0x4f11, {0x9e,0x61,0x0c,0x1a,0x0b,0x7e,0x0a,0x01}},
    {0x321fb88f, 0x14f4, 0x4ae2, {0x97,0xc6,0x6b,0xe8,0xc3,0x08,0x39,0x47}},
    {0xab6ca933, 0xa20a, 0x481c, {0xac,0x9b,0xa1,0x3a,0xaa,0xf7,0x08,0x47}},
};

static TF_DISPLAYATTRIBUTE DefaultAttribute(int index) {
    TF_DISPLAYATTRIBUTE a{};
    a.crText.type = TF_CT_NONE; a.crBk.type = TF_CT_NONE;
    if (index == tip_logic::LightGrayInput || index == tip_logic::DarkGrayInput) {
        a.crText.type = TF_CT_COLORREF;
        a.crText.cr = index == tip_logic::LightGrayInput ? 0xa0a0a0 : 0x6d6d6d;
        index = tip_logic::RawInput;
    }
    a.crLine.type = TF_CT_NONE;
    a.lsStyle = index == tip_logic::RawInput ? TF_LS_DOT : TF_LS_SOLID;
    a.fBoldLine = index == tip_logic::FocusedSegment;
    a.bAttr = index == tip_logic::RawInput ? TF_ATTR_INPUT :
              (index == tip_logic::Converted ? TF_ATTR_CONVERTED : TF_ATTR_TARGET_CONVERTED);
    return a;
}

AttributeInfo::AttributeInfo(int i) : index_(i), attribute_(DefaultAttribute(i)) {
    InterlockedIncrement(&g_locks);
}
AttributeInfo::~AttributeInfo() { InterlockedDecrement(&g_locks); }

void* AttributeInfo::InterfaceFor(REFIID id) {
    if (id != IID_IUnknown && id != IID_ITfDisplayAttributeInfo) return nullptr;
    return static_cast<ITfDisplayAttributeInfo*>(this);
}
HRESULT STDMETHODCALLTYPE AttributeInfo::GetGUID(GUID* g) {
    if (!g) return E_POINTER; *g = kAttributeGuids[index_]; return S_OK;
}
HRESULT STDMETHODCALLTYPE AttributeInfo::GetDescription(BSTR* b) {
    if (!b) return E_POINTER;
    const wchar_t* names[] = {L"yuragi input", L"yuragi converted", L"yuragi focused segment",
                              L"yuragi ambiguous input (light gray)", L"yuragi ambiguous input (dark gray)"};
    *b = SysAllocString(names[index_]); return *b ? S_OK : E_OUTOFMEMORY;
}
HRESULT STDMETHODCALLTYPE AttributeInfo::GetAttributeInfo(TF_DISPLAYATTRIBUTE* a) {
    if (!a) return E_POINTER; *a = attribute_; return S_OK;
}
HRESULT STDMETHODCALLTYPE AttributeInfo::SetAttributeInfo(const TF_DISPLAYATTRIBUTE* a) {
    if (!a) return E_POINTER; attribute_ = *a; return S_OK;
}
HRESULT STDMETHODCALLTYPE AttributeInfo::Reset() {
    attribute_ = DefaultAttribute(index_); return S_OK;
}

AttributeEnum::AttributeEnum() { InterlockedIncrement(&g_locks); }
AttributeEnum::~AttributeEnum() { InterlockedDecrement(&g_locks); }
void* AttributeEnum::InterfaceFor(REFIID id) {
    if (id != IID_IUnknown && id != IID_IEnumTfDisplayAttributeInfo) return nullptr;
    return static_cast<IEnumTfDisplayAttributeInfo*>(this);
}
HRESULT STDMETHODCALLTYPE AttributeEnum::Clone(IEnumTfDisplayAttributeInfo** pp) {
    if (!pp) return E_POINTER;
    auto* e = new AttributeEnum(); e->index_ = index_; *pp = e; return S_OK;
}
HRESULT STDMETHODCALLTYPE AttributeEnum::Next(ULONG count, ITfDisplayAttributeInfo** infos, ULONG* fetched) {
    if (!infos || (!fetched && count != 1)) return E_POINTER;
    ULONG n = 0;
    while (n < count && index_ < kAttributeCount) infos[n++] = new AttributeInfo((int)index_++);
    if (fetched) *fetched = n;
    return n == count ? S_OK : S_FALSE;
}
HRESULT STDMETHODCALLTYPE AttributeEnum::Reset() { index_ = 0; return S_OK; }
HRESULT STDMETHODCALLTYPE AttributeEnum::Skip(ULONG count) {
    ULONG n = (std::min)(count, static_cast<ULONG>(kAttributeCount) - index_); index_ += n;
    return n == count ? S_OK : S_FALSE;
}
