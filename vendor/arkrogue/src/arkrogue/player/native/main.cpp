#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

#include <bit>
#include <cstdint>
#include <cstdlib>
#include <memory>
#include <filesystem>
#include <stdexcept>
#include <string>

#include "bootstrap.h"
#include "configuration.h"
#include "quiet_session.h"

namespace {

struct DataLease {
    HANDLE handle = INVALID_HANDLE_VALUE;

    explicit DataLease(const std::filesystem::path& runtime) {
        wchar_t buffer[32768];
        const DWORD root_length = GetEnvironmentVariableW(L"ARKROGUE_STATE_ROOT", buffer, 32768);
        const auto root = root_length > 0 && root_length < 32768
            ? std::filesystem::canonical(buffer)
            : std::filesystem::canonical(runtime.parent_path().parent_path());
        const auto path = root / L".ark-player.lock";
        const DWORD inherited = GetEnvironmentVariableW(L"ARKROGUE_STATE_LEASE_HANDLE", buffer, 32768);
        if (inherited > 0 && inherited < 32768) {
            wchar_t* end = nullptr;
            const auto value = wcstoull(buffer, &end, 10);
            if (end == buffer || *end != L'\0') throw std::runtime_error("Invalid inherited data lease");
            handle = reinterpret_cast<HANDLE>(static_cast<std::uintptr_t>(value));
            const HANDLE probe = CreateFileW(path.c_str(), GENERIC_READ, 7, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
            BY_HANDLE_FILE_INFORMATION actual{}, expected{};
            const bool valid = probe != INVALID_HANDLE_VALUE &&
                GetFileInformationByHandle(probe, &expected) &&
                GetFileInformationByHandle(handle, &actual) &&
                actual.dwVolumeSerialNumber == expected.dwVolumeSerialNumber &&
                actual.nFileIndexHigh == expected.nFileIndexHigh &&
                actual.nFileIndexLow == expected.nFileIndexLow;
            if (probe != INVALID_HANDLE_VALUE) CloseHandle(probe);
            if (!valid) throw std::runtime_error("Inherited data lease belongs to another directory");
        } else {
            handle = CreateFileW(path.c_str(), GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ,
                                 nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
            if (handle == INVALID_HANDLE_VALUE) throw std::runtime_error("Data directory is already in use");
        }
    }
    ~DataLease() { if (handle != INVALID_HANDLE_VALUE) CloseHandle(handle); }
};

void WriteStage(HANDLE log, const char* stage, DWORD error = ERROR_SUCCESS) {
    char line[256];
    const int length = wsprintfA(line, "stage=%s error=%lu\r\n", stage, error);
    DWORD written = 0;
    WriteFile(log, line, static_cast<DWORD>(length), &written, nullptr);
    FlushFileBuffers(log);
}

struct Library {
    HMODULE handle;

    ~Library() {
        if (handle != nullptr) {
            FreeLibrary(handle);
        }
    }
};

int StartEngine(HINSTANCE instance, PWSTR arguments, HANDLE log,
                const std::filesystem::path& launch_directory) {
    const auto configuration = ark::ConfigurationPathFromCommandLine(launch_directory);
    const auto records = ark::RecordsPathFromCommandLine(launch_directory);
    const auto dev_options = ark::DevChannelOptionsFromCommandLine();
    WriteStage(log, "runtime_verification");
    const auto verification_started = GetTickCount64();
    ark::VerifyRuntimeFiles(std::filesystem::current_path());
    ark::StartupTiming(log, "runtime_verification_done", verification_started);
    WriteStage(log, "standard_engine_loading");
    Library engine{LoadLibraryExW(L"UnityPlayer.dll", nullptr,
                                LOAD_LIBRARY_SEARCH_APPLICATION_DIR |
                                    LOAD_LIBRARY_SEARCH_SYSTEM32)};
    if (engine.handle == nullptr) {
        const DWORD error = GetLastError();
        WriteStage(log, "engine_load_failed", error);
        return static_cast<int>(error);
    }

    WriteStage(log, "game_assembly_loading");
    Library game{LoadLibraryExW(L"GameAssembly.dll", nullptr,
                               LOAD_LIBRARY_SEARCH_APPLICATION_DIR |
                                   LOAD_LIBRARY_SEARCH_SYSTEM32)};
    if (game.handle == nullptr) {
        const DWORD error = GetLastError();
        WriteStage(log, "game_assembly_load_failed", error);
        return static_cast<int>(error);
    }

    ark::PlayerSession session(game.handle, engine.handle, log,
                               std::filesystem::current_path() / L"ArkRoguePlayer_Data",
                               configuration, records, dev_options);
    session.Install();

    // Windows x64 UnityMain 的四参数契约已由同版本启动调用核对。
    using UnityMain = int(WINAPI*)(HINSTANCE, HINSTANCE, PWSTR, int);
    const auto address = GetProcAddress(engine.handle, "UnityMain");
    if (address == nullptr) {
        const DWORD error = GetLastError();
        WriteStage(log, "engine_entry_missing", error);
        return static_cast<int>(error);
    }

    const auto entry = std::bit_cast<UnityMain>(address);
    WriteStage(log, "engine_entering");
    // 初始化只在内部空场景完成，由主线程在战斗就绪后显示窗口。
    const int result = entry(instance, nullptr, arguments, SW_HIDE);
    WriteStage(log, "engine_returned", static_cast<DWORD>(result));
    return result;
}

}  // namespace

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE, PWSTR arguments, int) {
    ark::SetStartupClock(GetTickCount64());
    std::error_code directory_error;
    const auto launch_directory = std::filesystem::current_path(directory_error);
    if (directory_error) return directory_error.value();
    wchar_t directory[32768];
    const DWORD length = GetModuleFileNameW(nullptr, directory, 32768);
    if (length == 0) {
        return static_cast<int>(GetLastError());
    }
    if (length == 32768) {
        return ERROR_FILENAME_EXCED_RANGE;
    }
    DWORD end = length;
    while (end > 0 && directory[end - 1] != L'\\') {
        --end;
    }
    if (end == 0) {
        return ERROR_BAD_PATHNAME;
    }
    directory[end] = L'\0';
    if (!SetCurrentDirectoryW(directory)) {
        return static_cast<int>(GetLastError());
    }

    std::unique_ptr<DataLease> lease;
    try {
        lease = std::make_unique<DataLease>(std::filesystem::current_path());
    } catch (const std::exception&) {
        return ERROR_SHARING_VIOLATION;
    }

    const HANDLE log = CreateFileW(L"arkrogue-startup.log", GENERIC_WRITE,
                                   FILE_SHARE_READ, nullptr, CREATE_ALWAYS,
                                   FILE_ATTRIBUTE_NORMAL, nullptr);
    if (log == INVALID_HANDLE_VALUE) {
        return static_cast<int>(GetLastError());
    }

    WriteStage(log, "host_started");
    char launch_id[64]{};
    const auto launch_id_size = GetEnvironmentVariableA("ARKROGUE_PLAYER_LAUNCH_ID", launch_id, 64);
    if (launch_id_size > 0 && launch_id_size < 64) {
        ark::PlayerLog(log, "player_launch_id=" + std::string(launch_id, launch_id_size));
    }
    int result = 1;
    try {
        ark::QuietSession quiet(log);
        result = StartEngine(instance, arguments, log, launch_directory);
    } catch (const std::exception& error) {
        ark::PlayerLog(log, "host_error=" + std::string(error.what()));
    }
    CloseHandle(log);
    return result;
}
