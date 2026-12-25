#pragma once

#include <audiopolicy.h>
#include <mmdeviceapi.h>
#include <wrl/client.h>
#include <atomic>
#include <cstdlib>
#include <future>
#include <thread>
#include <vector>

#pragma comment(lib, "ole32.lib")

namespace ark {

// Give the independent process its own muted default session before starting
// Unity. Other sessions are touched only after matching the owning PID.
class QuietSession {
    template<class T> using Ptr = Microsoft::WRL::ComPtr<T>;
    std::jthread worker;

    static bool Enabled(const wchar_t* key) {
        wchar_t value[2]{};
        return GetEnvironmentVariableW(key, value, 2) == 1 && value[0] == L'1';
    }

    // Only the independent Player is stopped. Never touch the system mixer.
    [[noreturn]] static void Fail(HANDLE log) {
        PlayerLog(log, "quiet_session_verification_failed");
        TerminateProcess(GetCurrentProcess(), ERROR_DEVICE_NOT_AVAILABLE);
        std::_Exit(1);
    }

    // The callbacks must not block or call back into the endpoint enumerator.
    // Latch changes even if the endpoint is gone by the next periodic sample.
    class DeviceChange final : public IMMNotificationClient {
        std::atomic<ULONG> references{1};
        ~DeviceChange() { if (event) CloseHandle(event); }
    public:
        const HANDLE event = CreateEventW(nullptr, TRUE, FALSE, nullptr);
        HRESULT STDMETHODCALLTYPE QueryInterface(REFIID id, void** result) override {
            if (!result) return E_POINTER;
            *result = nullptr;
            if (id != __uuidof(IUnknown) && id != __uuidof(IMMNotificationClient))
                return E_NOINTERFACE;
            *result = static_cast<IMMNotificationClient*>(this);
            AddRef();
            return S_OK;
        }
        ULONG STDMETHODCALLTYPE AddRef() override { return ++references; }
        ULONG STDMETHODCALLTYPE Release() override {
            const ULONG left = --references;
            if (left == 0) delete this;
            return left;
        }
        HRESULT STDMETHODCALLTYPE OnDeviceAdded(LPCWSTR) override {
            SetEvent(event);
            return S_OK;
        }
        HRESULT STDMETHODCALLTYPE OnDeviceStateChanged(LPCWSTR, DWORD state) override {
            if (state & DEVICE_STATE_ACTIVE) SetEvent(event);
            return S_OK;
        }
        HRESULT STDMETHODCALLTYPE OnDefaultDeviceChanged(EDataFlow flow, ERole, LPCWSTR id) override {
            if (flow == eRender && id) SetEvent(event);
            return S_OK;
        }
        HRESULT STDMETHODCALLTYPE OnDeviceRemoved(LPCWSTR) override { return S_OK; }
        HRESULT STDMETHODCALLTYPE OnPropertyValueChanged(LPCWSTR, const PROPERTYKEY) override {
            return S_OK;
        }
    };

    static bool StillEmpty(IMMDeviceEnumerator* devices, HANDLE changed) {
        Ptr<IMMDeviceCollection> outputs;
        UINT count = 1;
        return devices->EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE, &outputs) == S_OK &&
               outputs.Get() && outputs->GetCount(&count) == S_OK && count == 0 &&
               WaitForSingleObject(changed, 0) == WAIT_TIMEOUT;
    }

    static void Heartbeat(HANDLE log, const std::string& pid, ULONGLONG tick) {
        const auto line = "\r\nquiet_no_outputs_check pid=" + pid + " tick=" +
                          std::to_string(tick) + "\r\n";
        DWORD written = 0;
        const auto length = static_cast<DWORD>(line.size());
        if (!WriteFile(log, line.data(), length, &written, nullptr) || written != length)
            Fail(log);
    }

    static void WatchEmpty(std::stop_token stop, std::promise<bool>& ready, HANDLE log,
                           IMMDeviceEnumerator* devices) {
        if (!Enabled(L"ARKROGUE_QUIET") || !Enabled(L"ARKROGUE_HEADLESS")) Fail(log);
        Ptr<DeviceChange> changes;
        changes.Attach(new DeviceChange());
        if (!changes->event ||
            devices->RegisterEndpointNotificationCallback(changes.Get()) != S_OK ||
            !StillEmpty(devices, changes->event)) Fail(log);
        const auto pid = std::to_string(GetCurrentProcessId());
        PlayerLog(log, "quiet_session_verified outputs=0");
        PlayerLog(log, "quiet_no_outputs_verified pid=" + pid);
        auto last = GetTickCount64();
        Heartbeat(log, pid, last);
        ready.set_value(true);
        while (!stop.stop_requested()) {
            if (WaitForSingleObject(changes->event, 100) != WAIT_TIMEOUT ||
                !StillEmpty(devices, changes->event)) Fail(log);
            const auto now = GetTickCount64();
            if (now - last > 3000) Fail(log);
            if (now - last >= 500) {
                Heartbeat(log, pid, now);
                last = now;
            }
        }
        if (!StillEmpty(devices, changes->event) ||
            devices->UnregisterEndpointNotificationCallback(changes.Get()) != S_OK ||
            WaitForSingleObject(changes->event, 0) != WAIT_TIMEOUT) Fail(log);
    }

    static bool Mute(ISimpleAudioVolume* volume) {
        BOOL muted = FALSE;
        if (FAILED(volume->GetMute(&muted))) return false;
        if (!muted && FAILED(volume->SetMute(TRUE, nullptr))) return false;
        return SUCCEEDED(volume->GetMute(&muted)) && muted;
    }

    static void Watch(std::stop_token stop, std::promise<bool> ready, HANDLE log) {
        if (FAILED(CoInitializeEx(nullptr, COINIT_MULTITHREADED))) {
            ready.set_value(false);
            return;
        }
        struct Apartment { ~Apartment() { CoUninitialize(); } } apartment;
        Ptr<IMMDeviceEnumerator> devices;
        Ptr<IMMDeviceCollection> outputs;
        UINT count = 1;
        if (CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL,
                             IID_PPV_ARGS(&devices)) != S_OK || !devices.Get() ||
            devices->EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE, &outputs) != S_OK ||
            !outputs.Get() || outputs->GetCount(&count) != S_OK) Fail(log);
        if (count == 0) {
            WatchEmpty(stop, ready, log, devices.Get());
            return;
        }
        std::vector<Ptr<IAudioSessionManager2>> managers;
        std::vector<Ptr<ISimpleAudioVolume>> volumes;
        for (UINT i = 0; i < count; ++i) {
            Ptr<IMMDevice> device;
            Ptr<IAudioSessionManager2> manager;
            Ptr<ISimpleAudioVolume> volume;
            if (FAILED(outputs->Item(i, &device)) ||
                FAILED(device->Activate(__uuidof(IAudioSessionManager2), CLSCTX_ALL,
                       nullptr, reinterpret_cast<void**>(manager.GetAddressOf()))) ||
                FAILED(manager->GetSimpleAudioVolume(nullptr, 0, &volume)) ||
                !Mute(volume.Get())) {
                ready.set_value(false);
                return;
            }
            managers.push_back(manager);
            volumes.push_back(volume);
        }
        PlayerLog(log, "quiet_session_verified outputs=" + std::to_string(count));
        ready.set_value(true);
        bool confirmed = false;
        while (!stop.stop_requested()) {
            for (auto& manager : managers) {
                Ptr<IAudioSessionEnumerator> sessions;
                int size = 0;
                if (FAILED(manager->GetSessionEnumerator(&sessions)) ||
                    FAILED(sessions->GetCount(&size))) continue;
                for (int i = 0; i < size; ++i) {
                    Ptr<IAudioSessionControl> control;
                    Ptr<IAudioSessionControl2> identity;
                    Ptr<ISimpleAudioVolume> volume;
                    DWORD pid = 0;
                    if (FAILED(sessions->GetSession(i, &control)) || FAILED(control.As(&identity)) ||
                        identity->GetProcessId(&pid) != S_OK || pid != GetCurrentProcessId()) continue;
                    if (FAILED(control.As(&volume)) || !Mute(volume.Get())) {
                        Fail(log);
                    }
                    AudioSessionState state{};
                    if (!confirmed && SUCCEEDED(control->GetState(&state)) &&
                        state == AudioSessionStateActive) {
                        PlayerLog(log, "quiet_active_verified pid=" + std::to_string(pid));
                        confirmed = true;
                    }
                }
            }
            Sleep(100);
        }
    }
public:
    explicit QuietSession(HANDLE log) {
        if (GetEnvironmentVariableW(L"ARKROGUE_QUIET", nullptr, 0) == 0) return;
        std::promise<bool> ready;
        auto result = ready.get_future();
        worker = std::jthread(Watch, std::move(ready), log);
        if (!result.get()) throw std::runtime_error("Cannot confirm muted Player session");
    }
};
}  // namespace ark
