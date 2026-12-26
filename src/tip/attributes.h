// Published display attributes for the TIP's preedit.
#pragma once

#include <windows.h>
#include <msctf.h>

#include "com_object.h"

// In tip_logic::InputAttribute order.
extern const GUID kAttributeGuids[];
inline constexpr int kAttributeCount = 5;

class AttributeInfo final : public ComObject<AttributeInfo, ITfDisplayAttributeInfo> {
    int index_;
    TF_DISPLAYATTRIBUTE attribute_;

public:
    explicit AttributeInfo(int i);
    ~AttributeInfo();
    void* InterfaceFor(REFIID id);
    HRESULT STDMETHODCALLTYPE GetGUID(GUID* g) override;
    HRESULT STDMETHODCALLTYPE GetDescription(BSTR* b) override;
    HRESULT STDMETHODCALLTYPE GetAttributeInfo(TF_DISPLAYATTRIBUTE* a) override;
    HRESULT STDMETHODCALLTYPE SetAttributeInfo(const TF_DISPLAYATTRIBUTE* a) override;
    HRESULT STDMETHODCALLTYPE Reset() override;
};

class AttributeEnum final : public ComObject<AttributeEnum, IEnumTfDisplayAttributeInfo> {
    ULONG index_ = 0;

public:
    AttributeEnum();
    ~AttributeEnum();
    void* InterfaceFor(REFIID id);
    HRESULT STDMETHODCALLTYPE Clone(IEnumTfDisplayAttributeInfo** pp) override;
    HRESULT STDMETHODCALLTYPE Next(ULONG count, ITfDisplayAttributeInfo** infos, ULONG* fetched) override;
    HRESULT STDMETHODCALLTYPE Reset() override;
    HRESULT STDMETHODCALLTYPE Skip(ULONG count) override;
};
