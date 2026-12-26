/*
 * SKYTV HD RED - Native Windows 11 x64 BDA Tuner & Raw MPEG-2 TS Capture Engine
 * Hardware target: Conexant CX23885 (PCI\VEN_14F1&DEV_8852&SUBSYS_052B19B8) + any BDA ATSC/QAM tuner
 *
 * Modes:
 *   skytv_bda.exe --enum
 *   skytv_bda.exe --daemon [--device-substr SKYTV]
 *
 * Stdin line commands (daemon mode):
 *   TUNE <cable|air> <phys_channel> [8vsb|qam256|qam64]
 *   SIGNAL
 *   STOP
 *   QUIT
 */
#define WIN32_LEAN_AND_MEAN
#define UNICODE
#define _UNICODE
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <dshow.h>
#include <bdaiface.h>
#include <bdatypes.h>
#include <tuner.h>
#include <initguid.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <atomic>
#include <mutex>
#include <vector>
#include <string>

#pragma comment(lib, "ws2_32.lib")
#pragma comment(lib, "strmiids.lib")
#pragma comment(lib, "ole32.lib")
#pragma comment(lib, "oleaut32.lib")

DEFINE_GUID(CLSID_KSCATEGORY_BDA_NETWORK_TUNER,
    0x71985f48, 0x1ca1, 0x11d3, 0x9c, 0xc8, 0x00, 0xc0, 0x4f, 0x79, 0x71, 0xe0);
DEFINE_GUID(CLSID_KSCATEGORY_BDA_RECEIVER_COMPONENT,
    0xfd0a5af4, 0xb41d, 0x11d2, 0x9c, 0x95, 0x00, 0xc0, 0x4f, 0x79, 0x71, 0xe0);
DEFINE_GUID(CLSID_KSCATEGORY_BDA_TRANSPORT_INFORMATION,
    0xa2e3074f, 0x6c3d, 0x11d3, 0xb6, 0x53, 0x00, 0xc0, 0x4f, 0x79, 0x49, 0x8e);
DEFINE_GUID(CLSID_SampleGrabber,
    0xc1f400a0, 0x3f08, 0x11d3, 0x9f, 0x0b, 0x00, 0x60, 0x08, 0x03, 0x9e, 0x37);
DEFINE_GUID(IID_ISampleGrabber,
    0x6b652fff, 0x11fe, 0x4fce, 0x92, 0xad, 0x02, 0x66, 0xb5, 0xd7, 0xc7, 0x8f);
DEFINE_GUID(IID_ISampleGrabberCB,
    0x0579154a, 0x2b53, 0x4994, 0xb0, 0xd0, 0xe7, 0x73, 0x14, 0x8e, 0xff, 0x85);

MIDL_INTERFACE("0579154A-2B53-4994-B0D0-E773148EFF85")
ISampleGrabberCB : public IUnknown {
public:
    virtual HRESULT STDMETHODCALLTYPE SampleCB(double SampleTime, IMediaSample *pSample) = 0;
    virtual HRESULT STDMETHODCALLTYPE BufferCB(double SampleTime, BYTE *pBuffer, long BufferLen) = 0;
};

MIDL_INTERFACE("6B652FFF-11FE-4fce-92AD-0266B5D7C78F")
ISampleGrabber : public IUnknown {
public:
    virtual HRESULT STDMETHODCALLTYPE SetOneShot(BOOL OneShot) = 0;
    virtual HRESULT STDMETHODCALLTYPE SetMediaType(const AM_MEDIA_TYPE *pType) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetConnectedMediaType(AM_MEDIA_TYPE *pType) = 0;
    virtual HRESULT STDMETHODCALLTYPE SetBufferSamples(BOOL BufferThem) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetCurrentBuffer(long *pBufferSize, long *pBuffer) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetCurrentSample(IMediaSample **ppSample) = 0;
    virtual HRESULT STDMETHODCALLTYPE SetCallback(ISampleGrabberCB *pCallback, long WhichMethodToCallback) = 0;
};

static std::string WideToUtf8(const wchar_t* w) {
    if (!w) return "";
    int n = WideCharToMultiByte(CP_UTF8, 0, w, -1, nullptr, 0, nullptr, nullptr);
    if (n <= 1) return "";
    std::string s(n - 1, '\0');
    WideCharToMultiByte(CP_UTF8, 0, w, -1, &s[0], n, nullptr, nullptr);
    return s;
}

static std::string JsonEscape(const std::string& in) {
    std::string out;
    out.reserve(in.size() + 8);
    for (unsigned char c : in) {
        if (c == '"') out += "\\\"";
        else if (c == '\\') out += "\\\\";
        else if (c == '\n') out += "\\n";
        else if (c == '\r') out += "\\r";
        else if (c >= 0x20) out += (char)c;
    }
    return out;
}

static std::mutex g_stdoutMtx;
static void EmitJson(const char* fmt, ...) {
    std::lock_guard<std::mutex> lk(g_stdoutMtx);
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stdout, fmt, ap);
    va_end(ap);
    fputc('\n', stdout);
    fflush(stdout);
}

struct DeviceInfo {
    std::wstring friendlyName;
    std::wstring devicePath;
};

static std::vector<DeviceInfo> ListCategory(REFGUID cat) {
    std::vector<DeviceInfo> out;
    ICreateDevEnum* pDevEnum = nullptr;
    if (FAILED(CoCreateInstance(CLSID_SystemDeviceEnum, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&pDevEnum))))
        return out;
    IEnumMoniker* pEnum = nullptr;
    if (pDevEnum->CreateClassEnumerator(cat, &pEnum, 0) == S_OK && pEnum) {
        IMoniker* pMoniker = nullptr;
        while (pEnum->Next(1, &pMoniker, nullptr) == S_OK) {
            IPropertyBag* pBag = nullptr;
            if (SUCCEEDED(pMoniker->BindToStorage(0, 0, IID_PPV_ARGS(&pBag)))) {
                DeviceInfo info;
                VARIANT var; VariantInit(&var);
                if (SUCCEEDED(pBag->Read(L"FriendlyName", &var, 0))) {
                    if (var.bstrVal) info.friendlyName = var.bstrVal;
                    VariantClear(&var);
                }
                if (SUCCEEDED(pBag->Read(L"DevicePath", &var, 0))) {
                    if (var.bstrVal) info.devicePath = var.bstrVal;
                    VariantClear(&var);
                }
                out.push_back(info);
                pBag->Release();
            }
            pMoniker->Release();
        }
        pEnum->Release();
    }
    pDevEnum->Release();
    return out;
}

static IBaseFilter* BindDevice(REFGUID cat, const wchar_t* preferSubstr, std::wstring* outName = nullptr) {
    ICreateDevEnum* pDevEnum = nullptr;
    if (FAILED(CoCreateInstance(CLSID_SystemDeviceEnum, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&pDevEnum))))
        return nullptr;
    IEnumMoniker* pEnum = nullptr;
    IBaseFilter* pFound = nullptr;
    IBaseFilter* pFallback = nullptr;
    std::wstring fallbackName;
    if (pDevEnum->CreateClassEnumerator(cat, &pEnum, 0) == S_OK && pEnum) {
        IMoniker* pMoniker = nullptr;
        while (!pFound && pEnum->Next(1, &pMoniker, nullptr) == S_OK) {
            IPropertyBag* pBag = nullptr;
            if (SUCCEEDED(pMoniker->BindToStorage(0, 0, IID_PPV_ARGS(&pBag)))) {
                VARIANT var; VariantInit(&var);
                std::wstring fname;
                if (SUCCEEDED(pBag->Read(L"FriendlyName", &var, 0))) {
                    if (var.bstrVal) fname = var.bstrVal;
                    VariantClear(&var);
                }
                if (preferSubstr && *preferSubstr && wcsstr(fname.c_str(), preferSubstr)) {
                    if (SUCCEEDED(pMoniker->BindToObject(0, 0, IID_PPV_ARGS(&pFound)))) {
                        if (outName) *outName = fname;
                    }
                } else if (!pFallback) {
                    if (SUCCEEDED(pMoniker->BindToObject(0, 0, IID_PPV_ARGS(&pFallback)))) {
                        fallbackName = fname;
                    }
                }
                pBag->Release();
            }
            pMoniker->Release();
        }
        pEnum->Release();
    }
    pDevEnum->Release();
    if (pFound) {
        if (pFallback) pFallback->Release();
        return pFound;
    }
    if (pFallback && outName) *outName = fallbackName;
    return pFallback;
}

static HRESULT ConnectFilters(IGraphBuilder* pGraph, IBaseFilter* pSrc, IBaseFilter* pDst) {
    if (!pGraph || !pSrc || !pDst) return E_POINTER;
    IEnumPins* pEnumSrc = nullptr;
    pSrc->EnumPins(&pEnumSrc);
    IPin* pPinSrc = nullptr;
    while (pEnumSrc && pEnumSrc->Next(1, &pPinSrc, nullptr) == S_OK) {
        PIN_DIRECTION dir;
        pPinSrc->QueryDirection(&dir);
        IPin* pConn = nullptr;
        if (dir == PINDIR_OUTPUT && FAILED(pPinSrc->ConnectedTo(&pConn))) {
            IEnumPins* pEnumDst = nullptr;
            pDst->EnumPins(&pEnumDst);
            IPin* pPinDst = nullptr;
            while (pEnumDst && pEnumDst->Next(1, &pPinDst, nullptr) == S_OK) {
                PIN_DIRECTION dir2;
                pPinDst->QueryDirection(&dir2);
                IPin* pConn2 = nullptr;
                if (dir2 == PINDIR_INPUT && FAILED(pPinDst->ConnectedTo(&pConn2))) {
                    HRESULT hr = pGraph->ConnectDirect(pPinSrc, pPinDst, nullptr);
                    if (FAILED(hr)) hr = pGraph->Connect(pPinSrc, pPinDst);
                    if (SUCCEEDED(hr)) {
                        pPinDst->Release();
                        pEnumDst->Release();
                        pPinSrc->Release();
                        pEnumSrc->Release();
                        return S_OK;
                    }
                } else if (pConn2) pConn2->Release();
                pPinDst->Release();
            }
            if (pEnumDst) pEnumDst->Release();
        } else if (pConn) pConn->Release();
        pPinSrc->Release();
    }
    if (pEnumSrc) pEnumSrc->Release();
    return E_FAIL;
}

class TsTcpStreamer : public ISampleGrabberCB {
public:
    std::atomic<long long> tsBytes{0};
    std::atomic<long long> tsPackets{0};
    std::atomic<bool> active{false};

    TsTcpStreamer() {
        residual_.reserve(4096);
        sendBuf_.reserve(65536);
    }

    bool StartServer(int* outPort) {
        listenSock_ = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        if (listenSock_ == INVALID_SOCKET) return false;
        sockaddr_in addr{};
        addr.sin_family = AF_INET;
        addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        addr.sin_port = 0;
        if (bind(listenSock_, (sockaddr*)&addr, sizeof(addr)) == SOCKET_ERROR) return false;
        if (listen(listenSock_, 4) == SOCKET_ERROR) return false;
        int len = sizeof(addr);
        getsockname(listenSock_, (sockaddr*)&addr, &len);
        *outPort = ntohs(addr.sin_port);
        running_ = true;
        acceptThread_ = CreateThread(nullptr, 0, AcceptThreadProc, this, 0, nullptr);
        return true;
    }

    void StopServer() {
        running_ = false;
        if (listenSock_ != INVALID_SOCKET) {
            closesocket(listenSock_);
            listenSock_ = INVALID_SOCKET;
        }
        {
            std::lock_guard<std::mutex> lk(cliMtx_);
            for (SOCKET s : clients_) closesocket(s);
            clients_.clear();
        }
        if (acceptThread_) {
            WaitForSingleObject(acceptThread_, 1000);
            CloseHandle(acceptThread_);
            acceptThread_ = nullptr;
        }
    }

    void ResetAlignment() {
        std::lock_guard<std::mutex> lk(alignMtx_);
        residual_.clear();
        tsBytes = 0;
        tsPackets = 0;
    }

    ULONG STDMETHODCALLTYPE AddRef() override { return 2; }
    ULONG STDMETHODCALLTYPE Release() override { return 1; }
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** ppv) override {
        if (riid == IID_IUnknown || riid == IID_ISampleGrabberCB) { *ppv = this; return S_OK; }
        return E_NOINTERFACE;
    }

    HRESULT STDMETHODCALLTYPE SampleCB(double, IMediaSample* pSample) override {
        if (!active.load(std::memory_order_relaxed)) return S_OK;
        BYTE* ptr = nullptr;
        if (FAILED(pSample->GetPointer(&ptr)) || !ptr) return S_OK;
        long len = pSample->GetActualDataLength();
        if (len <= 0) return S_OK;

        std::lock_guard<std::mutex> lk(alignMtx_);
        sendBuf_.clear();

        const BYTE* data = ptr;
        size_t total = (size_t)len;
        if (!residual_.empty()) {
            residual_.insert(residual_.end(), ptr, ptr + len);
            data = residual_.data();
            total = residual_.size();
        }

        size_t pos = 0;
        while (pos + 188 <= total) {
            if (data[pos] == 0x47 && (pos + 188 == total || data[pos + 188] == 0x47)) {
                sendBuf_.insert(sendBuf_.end(), data + pos, data + pos + 188);
                pos += 188;
            } else {
                pos++;
            }
        }

        std::vector<BYTE> tail(data + pos, data + total);
        residual_.swap(tail);

        if (!sendBuf_.empty()) {
            long long nBytes = (long long)sendBuf_.size();
            tsBytes += nBytes;
            tsPackets += (nBytes / 188);
            Broadcast(sendBuf_.data(), (int)sendBuf_.size());
        }
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE BufferCB(double, BYTE*, long) override { return S_OK; }

private:
    static DWORD WINAPI AcceptThreadProc(LPVOID param) {
        auto* self = (TsTcpStreamer*)param;
        while (self->running_) {
            SOCKET c = accept(self->listenSock_, nullptr, nullptr);
            if (c == INVALID_SOCKET) break;
            int sndBuf = 2 * 1024 * 1024;
            setsockopt(c, SOL_SOCKET, SO_SNDBUF, (const char*)&sndBuf, sizeof(sndBuf));
            DWORD sndTimeout = 250;
            setsockopt(c, SOL_SOCKET, SO_SNDTIMEO, (const char*)&sndTimeout, sizeof(sndTimeout));
            BOOL nodelay = TRUE;
            setsockopt(c, IPPROTO_TCP, TCP_NODELAY, (const char*)&nodelay, sizeof(nodelay));
            std::lock_guard<std::mutex> lk(self->cliMtx_);
            self->clients_.push_back(c);
        }
        return 0;
    }

    void Broadcast(const BYTE* buf, int len) {
        std::lock_guard<std::mutex> lk(cliMtx_);
        for (auto it = clients_.begin(); it != clients_.end();) {
            int sent = 0;
            bool ok = true;
            while (sent < len) {
                int r = send(*it, (const char*)(buf + sent), len - sent, 0);
                if (r <= 0) { ok = false; break; }
                sent += r;
            }
            if (!ok) {
                closesocket(*it);
                it = clients_.erase(it);
            } else {
                ++it;
            }
        }
    }

    SOCKET listenSock_ = INVALID_SOCKET;
    HANDLE acceptThread_ = nullptr;
    std::atomic<bool> running_{false};
    std::mutex cliMtx_;
    std::vector<SOCKET> clients_;
    std::mutex alignMtx_;
    std::vector<BYTE> residual_;
    std::vector<BYTE> sendBuf_;
};

class BdaController {
public:
    TsTcpStreamer streamer;
    std::wstring tunerName;
    std::wstring recvName;

    bool Init(const wchar_t* preferSubstr) {
        HRESULT hr = CoCreateInstance(CLSID_FilterGraph, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&pGraph_));
        if (FAILED(hr)) return false;

        hr = CoCreateInstance(__uuidof(ATSCTuningSpace), nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&pTS_));
        if (FAILED(hr)) return false;
        BSTR bName = SysAllocString(L"SKYTV_ATSC");
        BSTR bNet  = SysAllocString(L"{0DAD2FDD-5FD7-11D3-8F50-00C04F7971E2}");
        pTS_->put_UniqueName(bName);
        pTS_->put_FriendlyName(bName);
        pTS_->put_NetworkType(bNet);
        SysFreeString(bName);
        SysFreeString(bNet);
        pTS_->put_CountryCode(82);
        pTS_->put_InputType(TunerInputCable);
        pTS_->put_MinChannel(1);
        pTS_->put_MaxChannel(135);
        pTS_->put_MaxPhysicalChannel(135);

        CoCreateInstance(__uuidof(ATSCLocator), nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&pLoc_));
        pLoc_->put_PhysicalChannel(14);
        pLoc_->put_CarrierFrequency(-1);
        pTS_->put_DefaultLocator(pLoc_);

        ITuneRequest* pTRBase = nullptr;
        pTS_->CreateTuneRequest(&pTRBase);
        if (pTRBase) {
            pTRBase->QueryInterface(IID_PPV_ARGS(&pTR_));
            pTRBase->Release();
        }
        if (!pTR_) return false;
        pTR_->put_Channel(-1);
        pTR_->put_MinorChannel(-1);
        pTR_->put_Locator(pLoc_);

        CLSID clsidNP;
        CLSIDFromString(L"{0DAD2FDD-5FD7-11D3-8F50-00C04F7971E2}", &clsidNP);
        if (FAILED(CoCreateInstance(clsidNP, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&pNP_)))) return false;
        pGraph_->AddFilter(pNP_, L"ATSC Network Provider");
        pNP_->QueryInterface(IID_PPV_ARGS(&pTuner_));
        if (!pTuner_) return false;
        pTuner_->put_TuningSpace(pTS_);
        pTuner_->put_TuneRequest(pTR_);

        pBdaTuner_ = BindDevice(CLSID_KSCATEGORY_BDA_NETWORK_TUNER, preferSubstr, &tunerName);
        pBdaRecv_  = BindDevice(CLSID_KSCATEGORY_BDA_RECEIVER_COMPONENT, preferSubstr, &recvName);
        if (!pBdaTuner_ || !pBdaRecv_) return false;

        pGraph_->AddFilter(pBdaTuner_, L"BDA Tuner");
        pGraph_->AddFilter(pBdaRecv_, L"BDA Receiver");

        if (FAILED(ConnectFilters(pGraph_, pNP_, pBdaTuner_))) return false;
        if (FAILED(ConnectFilters(pGraph_, pBdaTuner_, pBdaRecv_))) return false;

        if (FAILED(CoCreateInstance(CLSID_SampleGrabber, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&pGrabFilter_))))
            return false;
        pGraph_->AddFilter(pGrabFilter_, L"TS SampleGrabber");
        pGrabFilter_->QueryInterface(IID_ISampleGrabber, (void**)&pGrab_);
        if (!pGrab_) return false;
        pGrab_->SetBufferSamples(FALSE);
        pGrab_->SetOneShot(FALSE);
        pGrab_->SetCallback(&streamer, 0);

        CoCreateInstance(CLSID_MPEG2Demultiplexer, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&pDemux_));
        pGraph_->AddFilter(pDemux_, L"MPEG-2 Demux");

        if (FAILED(ConnectFilters(pGraph_, pBdaRecv_, pGrabFilter_))) return false;
        if (FAILED(ConnectFilters(pGraph_, pGrabFilter_, pDemux_))) return false;

        pTif_ = BindDevice(CLSID_KSCATEGORY_BDA_TRANSPORT_INFORMATION, nullptr);
        if (pTif_) {
            pGraph_->AddFilter(pTif_, L"BDA TIF");
            ConnectFilters(pGraph_, pDemux_, pTif_);
        }

        pGraph_->QueryInterface(IID_PPV_ARGS(&pMC_));
        return pMC_ != nullptr;
    }

    HRESULT Tune(TunerInputType inputType, int physChannel, ModulationType modType) {
        if (!pMC_ || !pTuner_ || !pTS_ || !pLoc_ || !pTR_) return E_UNEXPECTED;
        streamer.active = false;
        streamer.ResetAlignment();

        pTS_->put_InputType(inputType);
        pLoc_->put_PhysicalChannel(physChannel);
        pLoc_->put_CarrierFrequency(-1);
        if (modType != BDA_MOD_NOT_SET) {
            pLoc_->put_Modulation(modType);
        }
        pTR_->put_Channel(-1);
        pTR_->put_MinorChannel(-1);
        pTR_->put_Locator(pLoc_);

        pTuner_->put_TuningSpace(pTS_);
        HRESULT hr = pTuner_->put_TuneRequest(pTR_);

        if (modType != BDA_MOD_NOT_SET) {
            SetDemodModulation(modType);
        }

        OAFilterState st = State_Stopped;
        pMC_->GetState(100, &st);
        if (st != State_Running) {
            HRESULT hrRun = pMC_->Run();
            if (FAILED(hrRun)) return hrRun;
            pTuner_->put_TuneRequest(pTR_);
        }
        streamer.active = true;
        return hr;
    }

    void QuerySignal(bool* locked, bool* present, long* strength, long* quality) {
        *locked = false; *present = false; *strength = 0; *quality = 0;
        if (!pBdaTuner_) return;
        IBDA_Topology* pTopo = nullptr;
        if (SUCCEEDED(pBdaTuner_->QueryInterface(IID_PPV_ARGS(&pTopo)))) {
            ULONG nTypes = 0, types[16];
            if (SUCCEEDED(pTopo->GetNodeTypes(&nTypes, 16, types))) {
                for (ULONG i = 0; i < nTypes; i++) {
                    IUnknown* pNode = nullptr;
                    if (SUCCEEDED(pTopo->GetControlNode(0, 1, types[i], &pNode))) {
                        IBDA_SignalStatistics* pSig = nullptr;
                        if (SUCCEEDED(pNode->QueryInterface(IID_PPV_ARGS(&pSig)))) {
                            BOOLEAN bLock = 0, bPres = 0;
                            LONG lStr = 0, lQual = 0;
                            if (SUCCEEDED(pSig->get_SignalLocked(&bLock)) && bLock) *locked = true;
                            if (SUCCEEDED(pSig->get_SignalPresent(&bPres)) && bPres) *present = true;
                            if (SUCCEEDED(pSig->get_SignalStrength(&lStr)) && lStr != 0) *strength = lStr;
                            if (SUCCEEDED(pSig->get_SignalQuality(&lQual)) && lQual > *quality) *quality = lQual;
                            pSig->Release();
                        }
                        pNode->Release();
                    }
                }
            }
            pTopo->Release();
        }
    }

    void StopStream() {
        streamer.active = false;
        if (pMC_) pMC_->Stop();
        streamer.ResetAlignment();
    }

    void Shutdown() {
        StopStream();
        if (pGrab_) { pGrab_->SetCallback(nullptr, 0); pGrab_->Release(); pGrab_ = nullptr; }
        if (pMC_) { pMC_->Release(); pMC_ = nullptr; }
        if (pTif_) { pTif_->Release(); pTif_ = nullptr; }
        if (pDemux_) { pDemux_->Release(); pDemux_ = nullptr; }
        if (pGrabFilter_) { pGrabFilter_->Release(); pGrabFilter_ = nullptr; }
        if (pBdaRecv_) { pBdaRecv_->Release(); pBdaRecv_ = nullptr; }
        if (pBdaTuner_) { pBdaTuner_->Release(); pBdaTuner_ = nullptr; }
        if (pTuner_) { pTuner_->Release(); pTuner_ = nullptr; }
        if (pNP_) { pNP_->Release(); pNP_ = nullptr; }
        if (pTR_) { pTR_->Release(); pTR_ = nullptr; }
        if (pLoc_) { pLoc_->Release(); pLoc_ = nullptr; }
        if (pTS_) { pTS_->Release(); pTS_ = nullptr; }
        if (pGraph_) { pGraph_->Release(); pGraph_ = nullptr; }
    }

private:
    void SetDemodModulation(ModulationType mod) {
        if (!pBdaTuner_) return;
        IBDA_Topology* pTopo = nullptr;
        if (SUCCEEDED(pBdaTuner_->QueryInterface(IID_PPV_ARGS(&pTopo)))) {
            ULONG nTypes = 0, types[16];
            if (SUCCEEDED(pTopo->GetNodeTypes(&nTypes, 16, types))) {
                for (ULONG i = 0; i < nTypes; i++) {
                    IUnknown* pNode = nullptr;
                    if (SUCCEEDED(pTopo->GetControlNode(0, 1, types[i], &pNode))) {
                        IBDA_DigitalDemodulator* pDemod = nullptr;
                        if (SUCCEEDED(pNode->QueryInterface(IID_PPV_ARGS(&pDemod)))) {
                            ModulationType m = mod;
                            pDemod->put_ModulationType(&m);
                            pDemod->Release();
                        }
                        pNode->Release();
                    }
                }
            }
            pTopo->Release();
        }
    }

    IGraphBuilder* pGraph_ = nullptr;
    IATSCTuningSpace* pTS_ = nullptr;
    IATSCLocator* pLoc_ = nullptr;
    IATSCChannelTuneRequest* pTR_ = nullptr;
    IBaseFilter* pNP_ = nullptr;
    ITuner* pTuner_ = nullptr;
    IBaseFilter* pBdaTuner_ = nullptr;
    IBaseFilter* pBdaRecv_ = nullptr;
    IBaseFilter* pGrabFilter_ = nullptr;
    ISampleGrabber* pGrab_ = nullptr;
    IBaseFilter* pDemux_ = nullptr;
    IBaseFilter* pTif_ = nullptr;
    IMediaControl* pMC_ = nullptr;
};

int wmain(int argc, wchar_t* argv[]) {
    SetConsoleOutputCP(CP_UTF8);
    CoInitializeEx(nullptr, COINIT_MULTITHREADED);

    bool modeEnum = false;
    bool modeDaemon = false;
    std::wstring prefer = L"SKYTV";

    for (int i = 1; i < argc; i++) {
        if (wcscmp(argv[i], L"--enum") == 0) modeEnum = true;
        else if (wcscmp(argv[i], L"--daemon") == 0) modeDaemon = true;
        else if (wcscmp(argv[i], L"--device-substr") == 0 && i + 1 < argc) prefer = argv[++i];
    }

    if (modeEnum || !modeDaemon) {
        auto tuners = ListCategory(CLSID_KSCATEGORY_BDA_NETWORK_TUNER);
        auto recvs  = ListCategory(CLSID_KSCATEGORY_BDA_RECEIVER_COMPONENT);
        printf("{\"tuners\":[");
        for (size_t i = 0; i < tuners.size(); i++) {
            if (i) printf(",");
            printf("{\"name\":\"%s\",\"path\":\"%s\"}",
                   JsonEscape(WideToUtf8(tuners[i].friendlyName.c_str())).c_str(),
                   JsonEscape(WideToUtf8(tuners[i].devicePath.c_str())).c_str());
        }
        printf("],\"receivers\":[");
        for (size_t i = 0; i < recvs.size(); i++) {
            if (i) printf(",");
            printf("{\"name\":\"%s\",\"path\":\"%s\"}",
                   JsonEscape(WideToUtf8(recvs[i].friendlyName.c_str())).c_str(),
                   JsonEscape(WideToUtf8(recvs[i].devicePath.c_str())).c_str());
        }
        printf("]}\n");
        CoUninitialize();
        return 0;
    }

    WSADATA wsa{};
    WSAStartup(MAKEWORD(2, 2), &wsa);

    BdaController ctrl;
    int tcpPort = 0;
    if (!ctrl.streamer.StartServer(&tcpPort)) {
        EmitJson("{\"event\":\"error\",\"message\":\"Failed to bind local TS socket\"}");
        WSACleanup();
        CoUninitialize();
        return 1;
    }
    if (!ctrl.Init(prefer.c_str())) {
        EmitJson("{\"event\":\"error\",\"message\":\"BDA tuner device not available or busy\"}");
        ctrl.streamer.StopServer();
        ctrl.Shutdown();
        WSACleanup();
        CoUninitialize();
        return 2;
    }

    EmitJson("{\"event\":\"ready\",\"port\":%d,\"tuner\":\"%s\",\"receiver\":\"%s\"}",
             tcpPort,
             JsonEscape(WideToUtf8(ctrl.tunerName.c_str())).c_str(),
             JsonEscape(WideToUtf8(ctrl.recvName.c_str())).c_str());

    char line[512];
    while (fgets(line, sizeof(line), stdin)) {
        char cmd[64] = {};
        if (sscanf_s(line, "%63s", cmd, (unsigned)_countof(cmd)) != 1) continue;

        if (_stricmp(cmd, "TUNE") == 0) {
            char inp[32] = "cable";
            int ch = 14;
            char modStr[32] = "auto";
            sscanf_s(line + 4, "%31s %d %31s",
                     inp, (unsigned)_countof(inp),
                     &ch,
                     modStr, (unsigned)_countof(modStr));
            TunerInputType it = (_stricmp(inp, "air") == 0 || _stricmp(inp, "antenna") == 0)
                                ? TunerInputAntenna : TunerInputCable;
            ModulationType mt = BDA_MOD_NOT_SET;
            if (_stricmp(modStr, "8vsb") == 0) mt = BDA_MOD_8VSB;
            else if (_stricmp(modStr, "qam256") == 0) mt = BDA_MOD_256QAM;
            else if (_stricmp(modStr, "qam64") == 0) mt = BDA_MOD_64QAM;

            HRESULT hr = ctrl.Tune(it, ch, mt);
            EmitJson("{\"event\":\"tuned\",\"input\":\"%s\",\"phys_channel\":%d,\"hr\":%ld}",
                     it == TunerInputAntenna ? "air" : "cable", ch, (long)hr);
        } else if (_stricmp(cmd, "SIGNAL") == 0) {
            bool locked = false, present = false;
            long strength = 0, quality = 0;
            ctrl.QuerySignal(&locked, &present, &strength, &quality);
            EmitJson("{\"event\":\"signal\",\"locked\":%s,\"present\":%s,\"strength\":%ld,\"quality\":%ld,\"ts_bytes\":%lld,\"ts_packets\":%lld}",
                     locked ? "true" : "false",
                     present ? "true" : "false",
                     strength, quality,
                     ctrl.streamer.tsBytes.load(),
                     ctrl.streamer.tsPackets.load());
        } else if (_stricmp(cmd, "STOP") == 0) {
            ctrl.StopStream();
            EmitJson("{\"event\":\"stopped\"}");
        } else if (_stricmp(cmd, "QUIT") == 0) {
            break;
        }
    }

    ctrl.streamer.StopServer();
    ctrl.Shutdown();
    WSACleanup();
    CoUninitialize();
    return 0;
}
